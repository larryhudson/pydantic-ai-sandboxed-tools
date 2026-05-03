from __future__ import annotations

import base64
import json
import shlex
import time
import uuid
from dataclasses import dataclass

from pydantic_ai_sandboxed_tools.sandbox.base import ExecResult, PathPolicy, SandboxBackend, SandboxError, SessionSpec
from pydantic_ai_sandboxed_tools.sandbox.process import check_host_command, run_host_command


REMOTE_HOST = "claudebox"
REMOTE_ROOT = "$HOME/.cache/pydantic-ai-sandboxed-tools"


class RemoteDockerBackend(SandboxBackend):
    def __init__(self, host: str = REMOTE_HOST) -> None:
        self.host = host

    async def create(self, spec: SessionSpec) -> "RemoteDockerSession":
        session_id = f"remote-docker-{uuid.uuid4().hex[:12]}"
        session = RemoteDockerSession(id=session_id, spec=spec, host=self.host)
        try:
            if spec.local_workspace_path:
                await session.upload_workspace()
            else:
                await session.prepare_remote_repo_dir()
            await session.launch()
            await session.mark_workspace_safe()
            return session
        except Exception:
            await session.destroy()
            raise

    def attach(self, session_id: str, spec: SessionSpec) -> "RemoteDockerSession":
        return RemoteDockerSession(id=session_id, spec=spec, host=self.host)


@dataclass
class RemoteDockerSession:
    id: str
    spec: SessionSpec
    host: str = REMOTE_HOST

    @property
    def path_policy(self) -> PathPolicy:
        return PathPolicy(self.spec.workspace)

    async def prepare_remote_repo_dir(self) -> None:
        await check_host_command(
            _ssh(self.host, f'mkdir -p "{REMOTE_ROOT}/remote-docker-sessions/{self.id}/repo"'),
            timeout_seconds=60,
        )

    async def upload_workspace(self) -> None:
        if not self.spec.local_workspace_path:
            raise SandboxError("local_workspace_path is required for remote Docker workspace upload")

        started = time.perf_counter()
        self._log("[timing] workspace upload starting...")
        await self.prepare_remote_repo_dir()
        await check_host_command(
            [
                "rsync",
                "-az",
                "--delete",
                f"{self.spec.local_workspace_path}/",
                f"{self.host}:.cache/pydantic-ai-sandboxed-tools/remote-docker-sessions/{self.id}/repo/",
            ],
            timeout_seconds=300,
        )
        self._log(f"[timing] workspace upload finished in {_format_duration(time.perf_counter() - started)}")

    async def launch(self) -> None:
        started = time.perf_counter()
        self._log("[timing] remote docker run starting...")
        workspace = shlex.quote(self.spec.workspace)
        image = shlex.quote(self.spec.image)
        script = f"""
set -euo pipefail

SESSION_DIR="{REMOTE_ROOT}/remote-docker-sessions/{self.id}"
REPO_DIR="${{SESSION_DIR}}/repo"
mkdir -p "${{REPO_DIR}}"

docker run \\
  --detach \\
  --name {shlex.quote(self.id)} \\
  --cpus {shlex.quote(str(self.spec.cpus))} \\
  --memory {shlex.quote(self.spec.memory)} \\
  --workdir /workspace \\
  --entrypoint sleep \\
  --mount "type=bind,source=${{REPO_DIR}},target={workspace}" \\
  {image} \\
  infinity
"""
        await check_host_command(_ssh(self.host, script), timeout_seconds=300)
        self._log(f"[timing] remote docker run finished in {_format_duration(time.perf_counter() - started)}")

    async def start_existing(self) -> None:
        started = time.perf_counter()
        self._log("[timing] remote docker start starting...")
        await check_host_command(
            _ssh(self.host, shlex.join(["docker", "start", self.id])),
            timeout_seconds=120,
        )
        self._log(f"[timing] remote docker start finished in {_format_duration(time.perf_counter() - started)}")

    async def mark_workspace_safe(self) -> None:
        result = await self.exec(
            ["git", "config", "--global", "--add", "safe.directory", self.spec.workspace],
            timeout_seconds=60,
        )
        if result.exit_code != 0:
            raise SandboxError(result.format_for_model())

    async def exec(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
    ) -> ExecResult:
        command = ["docker", "exec"]
        if cwd:
            command.extend(["--workdir", cwd])
        command.append(self.id)
        command.extend(argv)
        return await run_host_command(
            _ssh(self.host, shlex.join(command)),
            timeout_seconds=timeout_seconds or self.spec.command_timeout_seconds,
        )

    async def read_file(self, path: str) -> str:
        resolved = self.path_policy.resolve_repo_path(path)
        result = await self.exec(["cat", resolved])
        return result.format_for_model() if result.exit_code != 0 else result.stdout

    async def write_file(self, path: str, content: str) -> None:
        resolved = self.path_policy.resolve_repo_path(path)
        encoded = base64.b64encode(content.encode()).decode()
        result = await self.exec(
            [
                "sh",
                "-c",
                'mkdir -p "$(dirname "$1")" && printf %s "$2" | base64 -d > "$1"',
                "write-file",
                resolved,
                encoded,
            ]
        )
        if result.exit_code != 0:
            raise SandboxError(result.format_for_model())

    async def list_files(self, path: str = ".") -> str:
        resolved = self.path_policy.resolve_repo_path(path)
        result = await self.exec(["find", resolved, "-maxdepth", "2", "-type", "f"], cwd=self.spec.workspace)
        return result.format_for_model() if result.exit_code != 0 else result.stdout

    async def git_diff(self) -> str:
        result = await self.exec(
            ["git", "-c", f"safe.directory={self.spec.workspace}", "diff", "--", "."],
            cwd=self.spec.workspace,
        )
        return result.format_for_model() if result.exit_code != 0 else result.stdout

    async def sync_from_sandbox(self) -> None:
        if not self.spec.local_workspace_path:
            return

        started = time.perf_counter()
        self._log("[timing] workspace sync-back starting...")
        await check_host_command(
            [
                "rsync",
                "-az",
                "--delete",
                f"{self.host}:.cache/pydantic-ai-sandboxed-tools/remote-docker-sessions/{self.id}/repo/",
                f"{self.spec.local_workspace_path}/",
            ],
            timeout_seconds=300,
        )
        self._log(f"[timing] workspace sync-back finished in {_format_duration(time.perf_counter() - started)}")

    async def inspect_state(self) -> str | None:
        result = await run_host_command(
            _ssh(self.host, shlex.join(["docker", "inspect", self.id])),
            timeout_seconds=120,
        )
        if result.exit_code != 0 or not result.stdout.strip():
            return None
        payload = json.loads(result.stdout)
        if not payload:
            return None
        state = payload[0].get("State")
        status = state.get("Status") if isinstance(state, dict) else None
        return status if isinstance(status, str) else None

    async def stop(self) -> None:
        started = time.perf_counter()
        self._log("[timing] remote docker stop starting...")
        await check_host_command(
            _ssh(self.host, shlex.join(["docker", "stop", "--time", "1", self.id])),
            timeout_seconds=120,
        )
        self._log(f"[timing] remote docker stop finished in {_format_duration(time.perf_counter() - started)}")

    async def destroy(self) -> None:
        await run_host_command(
            _ssh(
                self.host,
                f"docker rm --force {shlex.quote(self.id)} >/dev/null 2>&1 || true; "
                f'rm -rf "{REMOTE_ROOT}/remote-docker-sessions/{self.id}"',
            ),
            timeout_seconds=120,
        )

    def _log(self, message: str) -> None:
        if self.spec.logger:
            self.spec.logger(message)


def _ssh(host: str, script: str) -> list[str]:
    return ["ssh", host, f"bash -lc {shlex.quote(script)}"]


def _format_duration(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.2f}s"
