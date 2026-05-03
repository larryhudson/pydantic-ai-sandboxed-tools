from __future__ import annotations

import base64
import json
import time
import uuid
from dataclasses import dataclass

from pydantic_ai_sandboxed_tools.sandbox.base import ExecResult, PathPolicy, SandboxBackend, SessionSpec
from pydantic_ai_sandboxed_tools.sandbox.process import check_host_command, run_host_command


@dataclass
class OciCliBackend(SandboxBackend):
    cli: str
    name_prefix: str
    remove_command: str
    force_flag: str
    run_args: list[str] | None = None
    default_timeout_seconds: int = 300

    async def create(self, spec: SessionSpec) -> "OciCliSession":
        session_id = f"{self.name_prefix}-{uuid.uuid4().hex[:12]}"
        run_args = list(self.run_args or [])
        if spec.local_workspace_path:
            run_args.extend(
                [
                    "--mount",
                    f"type=bind,source={spec.local_workspace_path},target={spec.workspace}",
                ]
            )
        elif spec.cache_mirror_path:
            run_args.extend(
                [
                    "--mount",
                    f"type=bind,source={spec.cache_mirror_path},target=/repo-cache/mirror.git,readonly",
                ]
            )
        session = OciCliSession(
            id=session_id,
            spec=spec,
            cli=self.cli,
            remove_command=self.remove_command,
            force_flag=self.force_flag,
            run_args=run_args,
            path_policy=PathPolicy(spec.workspace),
        )
        try:
            await session.launch()
            if not spec.local_workspace_path:
                await session.clone_repo()
            else:
                await session.mark_workspace_safe()
            return session
        except Exception:
            await session.destroy()
            raise

    def attach(self, session_id: str, spec: SessionSpec) -> "OciCliSession":
        return OciCliSession(
            id=session_id,
            spec=spec,
            cli=self.cli,
            remove_command=self.remove_command,
            force_flag=self.force_flag,
            run_args=[],
            path_policy=PathPolicy(spec.workspace),
        )


@dataclass
class OciCliSession:
    id: str
    spec: SessionSpec
    cli: str
    remove_command: str
    force_flag: str
    run_args: list[str]
    path_policy: PathPolicy

    async def launch(self) -> None:
        started = time.perf_counter()
        self._log("[timing] container run starting...")
        await check_host_command(
            [
                self.cli,
                "run",
                "--detach",
                "--name",
                self.id,
                "--cpus",
                str(self.spec.cpus),
                "--memory",
                self.spec.memory,
                "--workdir",
                "/workspace",
                "--entrypoint",
                "sleep",
                *self.run_args,
                self.spec.image,
                "infinity",
            ],
            timeout_seconds=300,
        )
        self._log(f"[timing] container run finished in {self._format_duration(time.perf_counter() - started)}")

    async def start_existing(self) -> None:
        started = time.perf_counter()
        self._log("[timing] container start starting...")
        await check_host_command(
            [
                self.cli,
                "start",
                self.id,
            ],
            timeout_seconds=120,
        )
        self._log(f"[timing] container start finished in {self._format_duration(time.perf_counter() - started)}")

    async def clone_repo(self) -> None:
        started = time.perf_counter()
        self._log(f"[timing] repo setup starting... clone_mode={self.spec.clone_mode}")

        script = """
set -eu
mkdir -p /workspace
repo_url="$1"
workspace="$2"
ref="$3"
clone_mode="$4"
cache_mirror="$5"

set -- git clone
case "$clone_mode" in
  shallow)
    set -- "$@" --depth 1 --single-branch
    ;;
  partial)
    set -- "$@" --filter=blob:none
    ;;
  partial-shallow)
    set -- "$@" --depth 1 --single-branch --filter=blob:none
    ;;
  full)
    ;;
  *)
    echo "unknown clone mode: $clone_mode" >&2
    exit 2
    ;;
esac

if [ -n "$ref" ] && [ "$clone_mode" != "partial" ]; then
  set -- "$@" --branch "$ref"
fi

if [ -n "$cache_mirror" ] && [ -d "$cache_mirror" ]; then
  "$@" "$cache_mirror" "$workspace"
  cd "$workspace"
  git remote set-url origin "$repo_url"
else
  "$@" "$repo_url" "$workspace"
fi

if [ -n "$ref" ] && [ "$clone_mode" = "partial" ]; then
  cd "$workspace"
  git checkout "$ref"
elif [ -n "$ref" ]; then
  cd "$2"
  git status --short >/dev/null
fi
"""

        result = await self.exec(
            [
                "sh",
                "-c",
                script,
                "setup-repo",
                self.spec.repo_url,
                self.spec.workspace,
                self.spec.ref or "",
                self.spec.clone_mode,
                "/repo-cache/mirror.git" if self.spec.cache_mirror_path else "",
            ]
        )
        if result.exit_code != 0:
            raise RuntimeError(result.format_for_model())

        self._log(f"[timing] repo setup finished in {self._format_duration(time.perf_counter() - started)}")

    async def mark_workspace_safe(self) -> None:
        result = await self.exec(
            ["git", "config", "--global", "--add", "safe.directory", self.spec.workspace],
            timeout_seconds=60,
        )
        if result.exit_code != 0:
            raise RuntimeError(result.format_for_model())

    async def exec(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
    ) -> ExecResult:
        command = [self.cli, "exec"]
        if cwd:
            command.extend(["--workdir", cwd])
        command.append(self.id)
        command.extend(argv)
        return await run_host_command(
            command,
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
            raise RuntimeError(result.format_for_model())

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
        return None

    async def inspect_state(self) -> str | None:
        result = await run_host_command([self.cli, "inspect", self.id], timeout_seconds=120)
        if result.exit_code != 0 or not result.stdout.strip():
            return None
        payload = json.loads(result.stdout)
        if not payload:
            return None
        container = payload[0]
        status = container.get("status")
        if not isinstance(status, str):
            state = container.get("State")
            if isinstance(state, dict):
                status = state.get("Status")
        return status if isinstance(status, str) else None

    async def destroy(self) -> None:
        await run_host_command(
            [self.cli, self.remove_command, self.force_flag, self.id],
            timeout_seconds=120,
        )

    async def stop(self) -> None:
        started = time.perf_counter()
        self._log("[timing] container stop starting...")
        await check_host_command([self.cli, "stop", "--time", "1", self.id], timeout_seconds=120)
        self._log(f"[timing] container stop finished in {self._format_duration(time.perf_counter() - started)}")

    def _log(self, message: str) -> None:
        if self.spec.logger:
            self.spec.logger(message)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        if seconds < 1:
            return f"{seconds * 1000:.0f}ms"
        return f"{seconds:.2f}s"
