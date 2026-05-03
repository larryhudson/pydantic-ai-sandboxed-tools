from __future__ import annotations

import asyncio
import base64
from pathlib import Path, PurePosixPath
import shlex
import time
import uuid

from dotenv import load_dotenv
from pydantic_ai import Agent


SOURCE_PATH = Path("~/github.com/larryhudson/stoa-clone").expanduser()
SSH_HOST = "claudebox"
DOCKER_CONTEXT = "claudebox"
IMAGE = "alpine/git:latest"
MODEL = "fireworks:accounts/fireworks/models/minimax-m2p7"
PROMPT = "Inspect the repository and make the smallest useful change."

SESSION_ID = f"standalone-{uuid.uuid4().hex[:12]}"
REMOTE_ROOT = "/home/larry/.cache/pydantic-ai-sandboxed-tools-standalone"
REMOTE_REPO = f"{REMOTE_ROOT}/{SESSION_ID}/repo"
WORKSPACE = "/workspace/repo"


async def main() -> None:
    load_dotenv()
    container_name = f"standalone-{SESSION_ID}"

    async def read_file(path: str) -> str:
        """Read a text file from a repo-relative path."""
        log(f"[tool] read_file path={path!r}")
        result = await docker_exec(["cat", repo_path(path)])
        return result if result.startswith("exit_code:") else result

    async def edit_file(path: str, old_str: str, new_str: str) -> str:
        """Replace exactly one occurrence of old_str in a repo-relative text file."""
        log(f"[tool] edit_file path={path!r} old_chars={len(old_str)} new_chars={len(new_str)}")
        content = await read_file(path)
        if content.startswith("exit_code:"):
            return content
        if old_str == "":
            return "old_str must not be empty."
        count = content.count(old_str)
        if count == 0:
            return "old_str was not found in the file."
        if count > 1:
            return f"old_str was found {count} times; provide a more specific string."
        await write_file(path, content.replace(old_str, new_str, 1))
        return f"Edited {path}"

    async def write_file(path: str, content: str) -> str:
        """Write a text file to a repo-relative path."""
        log(f"[tool] write_file path={path!r} chars={len(content)}")
        encoded = base64.b64encode(content.encode()).decode()
        result = await docker_exec(
            [
                "sh",
                "-c",
                'mkdir -p "$(dirname "$1")" && printf %s "$2" | base64 -d > "$1"',
                "write-file",
                repo_path(path),
                encoded,
            ]
        )
        if result.startswith("exit_code:"):
            raise RuntimeError(result)
        return f"Wrote {path}"

    async def exec_shell(command: str, timeout_seconds: int | None = None) -> str:
        """Run a shell command inside the sandbox at the repository root."""
        log(f"[tool] exec_shell command={command!r}")
        result = await docker_exec(["sh", "-lc", command], cwd=WORKSPACE, timeout=timeout_seconds or 120)
        first_line = result.splitlines()[0] if result else ""
        log(f"[tool] exec_shell -> {first_line}")
        return result

    async def docker_exec(argv: list[str], *, cwd: str | None = None, timeout: int = 120) -> str:
        command = ["docker", "--context", DOCKER_CONTEXT, "exec"]
        if cwd:
            command.extend(["--workdir", cwd])
        command.append(container_name)
        command.extend(argv)
        return await run(command, timeout=timeout, format_errors=True)

    try:
        await sync_to_remote()
        await run_remote_container(container_name)
        await exec_shell(f"git config --global --add safe.directory {shlex.quote(WORKSPACE)}")

        agent = Agent(MODEL, tools=[read_file, edit_file, write_file, exec_shell])
        result = await agent.run(PROMPT)
        print(result.output)

        await sync_back()
    finally:
        await run(
            ["docker", "--context", DOCKER_CONTEXT, "rm", "--force", container_name],
            timeout=120,
            check=False,
        )
        await run(["ssh", SSH_HOST, f"rm -rf {shlex.quote(f'{REMOTE_ROOT}/{SESSION_ID}')}"], check=False)


async def sync_to_remote() -> None:
    if not SOURCE_PATH.is_dir():
        raise ValueError(f"SOURCE_PATH must be an existing directory: {SOURCE_PATH}")

    started = time.perf_counter()
    log("[timing] source upload starting...")
    await run(["ssh", SSH_HOST, f"mkdir -p {shlex.quote(REMOTE_REPO)}"])
    await run(
        [
            "rsync",
            "-az",
            "--delete",
            "--delete-excluded",
            "--filter",
            ":- .gitignore",
            "--exclude",
            ".sandbox-sources/",
            "--exclude",
            ".agent-sessions/",
            f"{SOURCE_PATH.resolve()}/",
            f"{SSH_HOST}:{REMOTE_REPO}/",
        ],
        timeout=300,
    )
    log(f"[timing] source upload finished in {duration(time.perf_counter() - started)}")


async def run_remote_container(container_name: str) -> None:
    started = time.perf_counter()
    log("[timing] docker run starting...")
    await run(
        [
            "docker",
            "--context",
            DOCKER_CONTEXT,
            "run",
            "--detach",
            "--name",
            container_name,
            "--workdir",
            "/workspace",
            "--entrypoint",
            "sleep",
            "--mount",
            f"type=bind,source={REMOTE_REPO},target={WORKSPACE}",
            IMAGE,
            "infinity",
        ],
        timeout=300,
    )
    log(f"[timing] docker run finished in {duration(time.perf_counter() - started)}")


async def sync_back() -> None:
    started = time.perf_counter()
    log("[timing] sync-back starting...")
    await run(
        [
            "rsync",
            "-az",
            "--delete",
            "--filter",
            ":- .gitignore",
            "--exclude",
            ".sandbox-sources/",
            "--exclude",
            ".agent-sessions/",
            f"{SSH_HOST}:{REMOTE_REPO}/",
            f"{SOURCE_PATH.resolve()}/",
        ],
        timeout=300,
    )
    log(f"[timing] sync-back finished in {duration(time.perf_counter() - started)}")


async def run(
    argv: list[str],
    *,
    timeout: int = 120,
    check: bool = True,
    format_errors: bool = False,
) -> str:
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(process.communicate(), timeout=timeout)
        timed_out = False
    except TimeoutError:
        process.kill()
        stdout_bytes, stderr_bytes = await process.communicate()
        timed_out = True

    stdout = stdout_bytes.decode(errors="replace")
    stderr = stderr_bytes.decode(errors="replace")
    exit_code = 124 if timed_out else process.returncode
    if exit_code == 0:
        return stdout

    formatted = format_result(exit_code, stdout, stderr, timed_out)
    if check and not format_errors:
        raise RuntimeError(formatted)
    return formatted


def repo_path(path: str) -> str:
    candidate = PurePosixPath(path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError("Use repo-relative paths inside the workspace.")
    return str(PurePosixPath(WORKSPACE, candidate))


def format_result(exit_code: int | None, stdout: str, stderr: str, timed_out: bool) -> str:
    parts = [f"exit_code: {exit_code}"]
    if timed_out:
        parts.append("timed_out: true")
    if stdout:
        parts.append(f"stdout:\n{truncate(stdout)}")
    if stderr:
        parts.append(f"stderr:\n{truncate(stderr)}")
    return "\n\n".join(parts)


def truncate(value: str, limit: int = 20_000) -> str:
    return value if len(value) <= limit else f"{value[:limit]}\n\n[truncated {len(value) - limit} characters]"


def duration(seconds: float) -> str:
    return f"{seconds * 1000:.0f}ms" if seconds < 1 else f"{seconds:.2f}s"


def log(message: str) -> None:
    print(message, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
