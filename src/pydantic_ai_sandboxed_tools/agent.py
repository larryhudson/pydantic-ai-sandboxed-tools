from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from pydantic_ai import Agent, ModelMessage, RunContext

from pydantic_ai_sandboxed_tools.sandbox.base import SandboxSession, UnsafePathError
from pydantic_ai_sandboxed_tools.sandbox.runtime import apply_exact_replacement


DEFAULT_INSTRUCTIONS = """
You are a coding agent working on a Git repository.

The repository is checked out inside an isolated Linux sandbox. You are running on the
host, but all filesystem and shell tools operate inside the sandbox.

Use read_file, edit_file, exec_shell, and write_file to inspect and edit the repo. Prefer
small, reviewable changes. Before finishing, run the most relevant tests or checks you
can infer from the project.

Use exec_shell for shell inspection commands like ls and git diff.
Never claim to have changed files unless git diff shows the change.
"""


@dataclass
class AgentDeps:
    session: SandboxSession
    tool_logger: Callable[[str], None] | None = None


@dataclass
class CodingAgentResult:
    output: str
    messages_json: bytes


def _log_tool(ctx: RunContext[AgentDeps], message: str) -> None:
    if ctx.deps.tool_logger:
        ctx.deps.tool_logger(message)


def build_agent(model: str) -> Agent[AgentDeps, str]:
    agent = Agent(model, deps_type=AgentDeps, instructions=DEFAULT_INSTRUCTIONS)

    @agent.tool
    async def read_file(ctx: RunContext[AgentDeps], path: str) -> str:
        """Read a UTF-8-ish text file from a repo-relative path."""
        _log_tool(ctx, f"[tool] read_file path={path!r}")
        try:
            result = await ctx.deps.session.read_file(path)
        except UnsafePathError as exc:
            return f"Path rejected: {exc}"
        _log_tool(ctx, f"[tool] read_file -> {len(result)} chars")
        return result

    @agent.tool
    async def edit_file(ctx: RunContext[AgentDeps], path: str, old_str: str, new_str: str) -> str:
        """Replace exactly one occurrence of old_str in a repo-relative text file."""
        _log_tool(
            ctx,
            f"[tool] edit_file path={path!r} old_chars={len(old_str)} new_chars={len(new_str)}",
        )
        try:
            content = await ctx.deps.session.read_file(path)
            result = apply_exact_replacement(content, old_str, new_str)
            if result.error:
                return result.error
            await ctx.deps.session.write_file(path, result.content)
        except UnsafePathError as exc:
            return f"Path rejected: {exc}"
        _log_tool(ctx, "[tool] edit_file -> ok")
        return f"Edited {path}"

    @agent.tool
    async def write_file(ctx: RunContext[AgentDeps], path: str, content: str) -> str:
        """Write a text file to a repo-relative path."""
        _log_tool(ctx, f"[tool] write_file path={path!r} chars={len(content)}")
        try:
            await ctx.deps.session.write_file(path, content)
        except UnsafePathError as exc:
            return f"Path rejected: {exc}"
        _log_tool(ctx, "[tool] write_file -> ok")
        return f"Wrote {path}"

    @agent.tool
    async def exec_shell(
        ctx: RunContext[AgentDeps],
        command: str,
        timeout_seconds: int | None = None,
    ) -> str:
        """Run a shell command inside the sandbox at the repository root."""
        _log_tool(ctx, f"[tool] exec_shell command={command!r}")
        result = await ctx.deps.session.exec(
            ["sh", "-lc", command],
            cwd=ctx.deps.session.spec.workspace,
            timeout_seconds=timeout_seconds,
        )
        formatted = result.format_for_model()
        _log_tool(ctx, f"[tool] exec_shell -> exit_code={result.exit_code}")
        return formatted

    return agent


async def run_coding_agent(
    *,
    model: str,
    prompt: str,
    session: SandboxSession,
    tool_logger: Callable[[str], None] | None = None,
    message_history: Sequence[ModelMessage] | None = None,
) -> CodingAgentResult:
    agent = build_agent(model)
    result = await agent.run(
        prompt,
        deps=AgentDeps(session=session, tool_logger=tool_logger),
        message_history=message_history,
    )
    return CodingAgentResult(output=result.output, messages_json=result.all_messages_json())
