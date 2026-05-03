from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath
from typing import Callable, Literal, Protocol

from pydantic import BaseModel, Field


class SandboxError(RuntimeError):
    """Raised when a sandbox operation fails."""


class UnsafePathError(SandboxError):
    """Raised when an agent tries to access a path outside the repo workspace."""


class ExecResult(BaseModel):
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    def format_for_model(self) -> str:
        parts = [f"exit_code: {self.exit_code}"]
        if self.timed_out:
            parts.append("timed_out: true")
        if self.stdout:
            parts.append(f"stdout:\n{self.stdout}")
        if self.stderr:
            parts.append(f"stderr:\n{self.stderr}")
        return "\n\n".join(parts)


class SessionSpec(BaseModel):
    repo_url: str
    ref: str | None = None
    image: str = "pydantic-ai-sandboxed-tools-runner:latest"
    cpus: int = Field(default=2, ge=1)
    memory: str = "4G"
    workspace: str = "/workspace/repo"
    command_timeout_seconds: int = Field(default=120, ge=1)
    logger: Callable[[str], None] | None = Field(default=None, exclude=True)
    clone_mode: Literal["full", "shallow", "partial", "partial-shallow"] = "shallow"
    cache_mirror_path: Path | None = None
    local_workspace_path: Path | None = None


@dataclass(frozen=True)
class PathPolicy:
    workspace: str = "/workspace/repo"

    def resolve_repo_path(self, path: str) -> str:
        candidate = PurePosixPath(path)
        if candidate.is_absolute():
            raise UnsafePathError("Use repo-relative paths, not absolute paths.")

        parts = candidate.parts
        if ".." in parts:
            raise UnsafePathError("Parent directory traversal is not allowed.")

        normalized = PurePosixPath(self.workspace, candidate)
        return str(normalized)


class SandboxSession(Protocol):
    id: str
    spec: SessionSpec

    async def exec(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
    ) -> ExecResult: ...

    async def read_file(self, path: str) -> str: ...

    async def write_file(self, path: str, content: str) -> None: ...

    async def list_files(self, path: str = ".") -> str: ...

    async def git_diff(self) -> str: ...

    async def sync_from_sandbox(self) -> None: ...

    async def inspect_state(self) -> str | None: ...

    async def stop(self) -> None: ...

    async def start_existing(self) -> None: ...

    async def destroy(self) -> None: ...


class SandboxBackend(Protocol):
    async def create(self, spec: SessionSpec) -> SandboxSession: ...

    def attach(self, session_id: str, spec: SessionSpec) -> SandboxSession: ...
