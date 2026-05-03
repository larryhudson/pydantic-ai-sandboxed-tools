from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Literal
import uuid

from pydantic_ai_sandboxed_tools.session_store import (
    create_session_record,
    delete_session,
    load_session,
    save_session,
    set_session_state,
)
from pydantic_ai_sandboxed_tools.sandbox.base import SandboxSession, SessionSpec, UnsafePathError
from pydantic_ai_sandboxed_tools.sandbox.factory import get_backend
from pydantic_ai_sandboxed_tools.sandbox.process import check_host_command


SyncPolicy = Literal["manual", "on_close", "never"]


@dataclass(frozen=True)
class EditResult:
    content: str
    error: str | None = None


@dataclass
class SandboxConfig:
    source_path: str | Path | None = None
    id: str | None = None
    remote_host: str = "claudebox"
    backend: str = "remote-docker"
    image: str = "alpine/git:latest"
    cpus: int = 2
    memory: str = "4G"
    sync_policy: SyncPolicy = "on_close"
    respect_gitignore: bool = True
    logger: Callable[[str], None] | None = None


class Sandbox:
    def __init__(
        self,
        *,
        session_id: str,
        session: SandboxSession,
        config: SandboxConfig,
        source_path: Path | None,
        local_workspace_path: Path | None,
        owns_local_workspace: bool,
    ) -> None:
        self._session_id = session_id
        self._session = session
        self._config = config
        self._source_path = source_path
        self._local_workspace_path = local_workspace_path
        self._owns_local_workspace = owns_local_workspace

    @property
    def id(self) -> str:
        return self._session_id

    @property
    def container_id(self) -> str:
        return self._session.id

    @property
    def session(self) -> SandboxSession:
        return self._session

    def tools(self) -> list[Callable[..., Any]]:
        return [
            self.read_file,
            self.edit_file,
            self.write_file,
            self.exec_shell,
        ]

    async def sync(self) -> None:
        if self._config.sync_policy == "never":
            return
        await self._session.sync_from_sandbox()
        if self._source_path and self._local_workspace_path:
            await _sync_directory(
                self._local_workspace_path,
                self._source_path,
                logger=self._config.logger,
                label="source sync-back",
                respect_gitignore=self._config.respect_gitignore,
                delete_excluded=False,
            )

    async def read_file(self, path: str) -> str:
        """Read a text file from a repo-relative path."""
        self._log_tool(f"[tool] read_file path={path!r}")
        try:
            result = await self._session.read_file(path)
        except UnsafePathError as exc:
            return f"Path rejected: {exc}"
        self._log_tool(f"[tool] read_file -> {len(result)} chars")
        return result

    async def edit_file(self, path: str, old_str: str, new_str: str) -> str:
        """Replace exactly one occurrence of old_str in a repo-relative text file."""
        self._log_tool(
            f"[tool] edit_file path={path!r} old_chars={len(old_str)} new_chars={len(new_str)}"
        )
        try:
            content = await self._session.read_file(path)
            result = apply_exact_replacement(content, old_str, new_str)
            if result.error:
                return result.error
            await self._session.write_file(path, result.content)
        except UnsafePathError as exc:
            return f"Path rejected: {exc}"
        self._log_tool("[tool] edit_file -> ok")
        return f"Edited {path}"

    async def write_file(self, path: str, content: str) -> str:
        """Write a text file to a repo-relative path."""
        self._log_tool(f"[tool] write_file path={path!r} chars={len(content)}")
        try:
            await self._session.write_file(path, content)
        except UnsafePathError as exc:
            return f"Path rejected: {exc}"
        self._log_tool("[tool] write_file -> ok")
        return f"Wrote {path}"

    async def exec_shell(self, command: str, timeout_seconds: int | None = None) -> str:
        """Run a shell command inside the sandbox at the repository root."""
        self._log_tool(f"[tool] exec_shell command={command!r}")
        result = await self._session.exec(
            ["sh", "-lc", command],
            cwd=self._session.spec.workspace,
            timeout_seconds=timeout_seconds,
        )
        self._log_tool(f"[tool] exec_shell -> exit_code={result.exit_code}")
        return result.format_for_model()

    async def close(self) -> None:
        await self._sync_on_close()
        await self._session.stop()
        set_session_state(self._session_id, "stopped")
        if self._config.logger:
            self._config.logger(f"[session] {self._session_id} stopped")

    async def cleanup(self) -> None:
        await self._sync_on_close()
        await self._session.destroy()
        if self._local_workspace_path and self._owns_local_workspace:
            shutil.rmtree(self._local_workspace_path, ignore_errors=True)
        delete_session(self._session_id)
        if self._config.logger:
            self._config.logger(f"[session] {self._session_id} destroyed")

    async def __aenter__(self) -> "Sandbox":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.cleanup()

    def _log_tool(self, message: str) -> None:
        if self._config.logger:
            self._config.logger(message)

    async def _sync_on_close(self) -> None:
        if self._config.sync_policy == "on_close":
            await self.sync()


async def init_sandbox(*, config: SandboxConfig) -> Sandbox:
    record = None
    if config.id:
        try:
            record = load_session(config.id)
        except Exception:
            record = None

    if record is not None:
        backend = get_backend(record.backend, remote_host=config.remote_host)
        session = backend.attach(
            record.container_id,
            SessionSpec(
                repo_url=record.repo_url,
                ref=record.ref,
                image=record.image,
                cpus=record.cpus,
                memory=record.memory,
                workspace=record.workspace,
                clone_mode=record.clone_mode,  # type: ignore[arg-type]
                local_workspace_path=Path(record.local_worktree_path) if record.local_worktree_path else None,
                logger=config.logger,
            ),
        )
        live_state = await session.inspect_state()
        if live_state != "running":
            await session.start_existing()
            set_session_state(record.session_id, "running")
        return Sandbox(
            session_id=record.session_id,
            session=session,
            config=config,
            source_path=Path(record.source_path) if record.source_path else None,
            local_workspace_path=Path(record.local_worktree_path) if record.local_worktree_path else None,
            owns_local_workspace=record.owns_local_worktree,
        )

    if config.source_path is None:
        raise ValueError("source_path is required when creating a new sandbox")
    source_path = Path(config.source_path).expanduser().resolve()
    if not source_path.is_dir():
        raise ValueError(f"source_path must be an existing directory: {source_path}")

    backend = get_backend(config.backend, remote_host=config.remote_host)
    public_session_id = config.id or f"sandbox-{uuid.uuid4().hex[:12]}"
    workspace_path = _staged_workspace_path(public_session_id)
    await _sync_directory(
        source_path,
        workspace_path,
        logger=config.logger,
        label="source copy",
        respect_gitignore=config.respect_gitignore,
        delete_excluded=True,
    )

    spec = SessionSpec(
        repo_url=str(source_path),
        image=config.image,
        cpus=config.cpus,
        memory=config.memory,
        local_workspace_path=workspace_path,
        logger=config.logger,
    )

    try:
        session = await backend.create(spec)
    except Exception:
        shutil.rmtree(workspace_path.parent, ignore_errors=True)
        raise

    record = create_session_record(
        session_id=public_session_id,
        backend=config.backend,
        container_id=session.id,
        repo_url=str(source_path),
        ref=None,
        image=config.image,
        model="",
        cpus=config.cpus,
        memory=config.memory,
        workspace=spec.workspace,
        clone_mode=spec.clone_mode,
        local_worktree_path=str(workspace_path),
        source_path=str(source_path),
        owns_local_worktree=True,
    )
    save_session(record)
    return Sandbox(
        session_id=public_session_id,
        session=session,
        config=config,
        source_path=source_path,
        local_workspace_path=workspace_path,
        owns_local_workspace=True,
    )


def _staged_workspace_path(session_id: str) -> Path:
    return Path.cwd() / ".sandbox-sources" / session_id / "repo"


def apply_exact_replacement(content: str, old_str: str, new_str: str) -> EditResult:
    if old_str == "":
        return EditResult(content, "old_str must not be empty.")

    count = content.count(old_str)
    if count == 0:
        return EditResult(content, "old_str was not found in the file.")
    if count > 1:
        return EditResult(content, f"old_str was found {count} times; provide a more specific string.")

    return EditResult(content.replace(old_str, new_str, 1))


async def _sync_directory(
    source: Path,
    destination: Path,
    *,
    logger: Callable[[str], None] | None,
    label: str,
    respect_gitignore: bool,
    delete_excluded: bool,
) -> None:
    if source == destination:
        return

    destination.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    if logger:
        logger(f"[timing] {label} starting...")
    command = [
        "rsync",
        "-a",
        "--delete",
        "--exclude",
        ".sandbox-sources/",
        "--exclude",
        ".agent-sessions/",
    ]
    if respect_gitignore:
        command.extend(["--filter", ":- .gitignore"])
    if delete_excluded:
        command.append("--delete-excluded")
    command.extend([f"{source}/", f"{destination}/"])
    await check_host_command(command, timeout_seconds=300)
    if logger:
        logger(f"[timing] {label} finished in {_format_duration(time.perf_counter() - started)}")


def _format_duration(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.2f}s"
