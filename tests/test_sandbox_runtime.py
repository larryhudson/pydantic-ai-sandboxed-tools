from __future__ import annotations

from pathlib import Path

import pytest

from pydantic_ai_sandboxed_tools.sandbox.base import ExecResult, SessionSpec, UnsafePathError
from pydantic_ai_sandboxed_tools.sandbox import runtime
from pydantic_ai_sandboxed_tools.sandbox.runtime import Sandbox, SandboxConfig, apply_exact_replacement


class FakeSession:
    id = "container-123"

    def __init__(self) -> None:
        self.spec = SessionSpec(repo_url="https://example.com/repo.git")
        self.exec_calls: list[tuple[list[str], str | None, int | None]] = []
        self.files = {
            "README.md": "hello world\n",
            "duplicate.txt": "same\nsame\n",
        }
        self.destroyed = False
        self.sync_count = 0

    async def exec(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
    ) -> ExecResult:
        self.exec_calls.append((argv, cwd, timeout_seconds))
        if argv == ["sh", "-lc", "false"]:
            return ExecResult(exit_code=1, stderr="failed")
        return ExecResult(exit_code=0, stdout="ok")

    async def read_file(self, path: str) -> str:
        if path == "../secret":
            raise UnsafePathError("Parent directory traversal is not allowed.")
        return self.files.get(path, f"read {path}")

    async def write_file(self, path: str, content: str) -> None:
        if path == "/secret":
            raise UnsafePathError("Use repo-relative paths, not absolute paths.")
        self.files[path] = content

    async def list_files(self, path: str = ".") -> str:
        return f"listed {path}"

    async def git_diff(self) -> str:
        return "diff --git a/file b/file"

    async def sync_from_sandbox(self) -> None:
        self.sync_count += 1

    async def inspect_state(self) -> str | None:
        return "running"

    async def stop(self) -> None:
        pass

    async def start_existing(self) -> None:
        pass

    async def destroy(self) -> None:
        self.destroyed = True


def make_sandbox() -> tuple[Sandbox, FakeSession]:
    session = FakeSession()
    sandbox = Sandbox(
        session_id="sandbox-123",
        session=session,
        config=SandboxConfig(source_path=Path.cwd()),
        source_path=None,
        local_workspace_path=None,
        owns_local_workspace=False,
    )
    return sandbox, session


def test_tools_returns_pydantic_ai_callables() -> None:
    sandbox, _ = make_sandbox()

    tools = sandbox.tools()

    assert [tool.__name__ for tool in tools] == [
        "read_file",
        "edit_file",
        "write_file",
        "exec_shell",
    ]
    assert all(callable(tool) for tool in tools)
    assert all(tool.__doc__ for tool in tools)


async def test_tools_delegate_to_sandbox_session() -> None:
    sandbox, session = make_sandbox()

    assert await sandbox.read_file("README.md") == "hello world\n"
    assert await sandbox.edit_file("README.md", "world", "there") == "Edited README.md"
    assert await sandbox.read_file("README.md") == "hello there\n"
    assert await sandbox.write_file("README.md", "hello") == "Wrote README.md"

    result = await sandbox.exec_shell("pwd", timeout_seconds=3)

    assert "exit_code: 0" in result
    assert "stdout:\nok" in result
    assert session.exec_calls == [(["sh", "-lc", "pwd"], "/workspace/repo", 3)]


async def test_path_rejections_are_returned_to_model() -> None:
    sandbox, _ = make_sandbox()

    assert await sandbox.read_file("../secret") == (
        "Path rejected: Parent directory traversal is not allowed."
    )
    assert await sandbox.write_file("/secret", "nope") == (
        "Path rejected: Use repo-relative paths, not absolute paths."
    )


async def test_edit_file_rejects_missing_and_ambiguous_replacements() -> None:
    sandbox, _ = make_sandbox()

    assert await sandbox.edit_file("README.md", "missing", "new") == (
        "old_str was not found in the file."
    )
    assert await sandbox.edit_file("duplicate.txt", "same", "new") == (
        "old_str was found 2 times; provide a more specific string."
    )
    assert await sandbox.edit_file("README.md", "", "new") == "old_str must not be empty."


async def test_cleanup_does_not_delete_caller_owned_source_path(tmp_path: Path) -> None:
    session = FakeSession()
    source_path = tmp_path / "source"
    source_path.mkdir()
    marker = source_path / "README.md"
    marker.write_text("hello", encoding="utf-8")
    sandbox = Sandbox(
        session_id="sandbox-123",
        session=session,
        config=SandboxConfig(source_path=source_path),
        source_path=None,
        local_workspace_path=source_path,
        owns_local_workspace=False,
    )

    await sandbox.cleanup()

    assert session.sync_count == 1
    assert session.destroyed
    assert marker.read_text(encoding="utf-8") == "hello"


async def test_default_policy_does_not_sync_after_write_or_exec() -> None:
    session = FakeSession()
    sandbox = Sandbox(
        session_id="sandbox-123",
        session=session,
        config=SandboxConfig(source_path=Path.cwd()),
        source_path=None,
        local_workspace_path=None,
        owns_local_workspace=False,
    )

    await sandbox.write_file("README.md", "hello")
    await sandbox.exec_shell("pwd")
    await sandbox.exec_shell("false")

    assert session.sync_count == 0


async def test_manual_policy_does_not_sync_on_cleanup() -> None:
    session = FakeSession()
    sandbox = Sandbox(
        session_id="sandbox-123",
        session=session,
        config=SandboxConfig(source_path=Path.cwd(), sync_policy="manual"),
        source_path=None,
        local_workspace_path=None,
        owns_local_workspace=False,
    )

    await sandbox.cleanup()

    assert session.sync_count == 0


async def test_never_policy_skips_explicit_sync() -> None:
    session = FakeSession()
    sandbox = Sandbox(
        session_id="sandbox-123",
        session=session,
        config=SandboxConfig(source_path=Path.cwd(), sync_policy="never"),
        source_path=None,
        local_workspace_path=None,
        owns_local_workspace=False,
    )

    await sandbox.sync()

    assert session.sync_count == 0


async def test_source_copy_respects_gitignore_and_deletes_excluded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    async def fake_check_host_command(argv: list[str], *, timeout_seconds: int):
        commands.append(argv)
        return ExecResult(exit_code=0)

    monkeypatch.setattr(runtime, "check_host_command", fake_check_host_command)

    await runtime._sync_directory(
        tmp_path,
        tmp_path / "staged",
        logger=None,
        label="source copy",
        respect_gitignore=True,
        delete_excluded=True,
    )

    command = commands[0]
    assert command[:3] == ["rsync", "-a", "--delete"]
    assert "-az" not in command
    assert command[command.index("--filter") + 1] == ":- .gitignore"
    assert "--delete-excluded" in command
    assert ".sandbox-sources/" in command
    assert ".agent-sessions/" in command


async def test_sync_back_respects_gitignore_without_deleting_excluded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    async def fake_check_host_command(argv: list[str], *, timeout_seconds: int):
        commands.append(argv)
        return ExecResult(exit_code=0)

    monkeypatch.setattr(runtime, "check_host_command", fake_check_host_command)

    await runtime._sync_directory(
        tmp_path,
        tmp_path / "source",
        logger=None,
        label="source sync-back",
        respect_gitignore=True,
        delete_excluded=False,
    )

    command = commands[0]
    assert command[command.index("--filter") + 1] == ":- .gitignore"
    assert "--delete-excluded" not in command


async def test_gitignore_filter_can_be_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    async def fake_check_host_command(argv: list[str], *, timeout_seconds: int):
        commands.append(argv)
        return ExecResult(exit_code=0)

    monkeypatch.setattr(runtime, "check_host_command", fake_check_host_command)

    await runtime._sync_directory(
        tmp_path,
        tmp_path / "staged",
        logger=None,
        label="source copy",
        respect_gitignore=False,
        delete_excluded=True,
    )

    assert "--filter" not in commands[0]


def test_apply_exact_replacement() -> None:
    result = apply_exact_replacement("abc def abc", "def", "xyz")

    assert result.content == "abc xyz abc"
    assert result.error is None
