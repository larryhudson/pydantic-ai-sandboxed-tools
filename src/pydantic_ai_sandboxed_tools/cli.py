from __future__ import annotations

import asyncio
import os
import shutil
import time
from pathlib import Path
from typing import Annotated, Literal

from dotenv import load_dotenv
import typer

from pydantic_ai_sandboxed_tools.agent import run_coding_agent
from pydantic_ai_sandboxed_tools.config import DEFAULT_MODEL
from pydantic_ai_sandboxed_tools.git_cache import prepare_local_worktree
from pydantic_ai_sandboxed_tools.sandbox.base import SessionSpec
from pydantic_ai_sandboxed_tools.sandbox.factory import get_backend
from pydantic_ai_sandboxed_tools.session_store import (
    create_session_record,
    delete_session,
    load_messages,
    load_session,
    save_messages,
    save_session,
    set_session_state,
)

app = typer.Typer(no_args_is_help=True)
CloneMode = Literal["full", "shallow", "partial", "partial-shallow"]


@app.callback()
def main() -> None:
    """Run host-side coding agents with sandboxed tools."""


@app.command()
def run(
    repo: Annotated[str, typer.Option(help="Git repository URL to clone inside the sandbox.")],
    prompt: Annotated[str, typer.Option(help="Task prompt for the coding agent.")],
    backend: Annotated[
        str,
        typer.Option(help="Sandbox backend: docker, apple-container, firecracker, or remote-docker."),
    ] = "docker",
    ref: Annotated[str | None, typer.Option(help="Optional git branch, tag, or SHA.")] = None,
    image: Annotated[str, typer.Option(help="Runner OCI image.")] = "pydantic-ai-sandboxed-tools-runner:latest",
    model: Annotated[
        str | None,
        typer.Option(help="Pydantic AI model string. Defaults to AGENT_MODEL or Fireworks MiniMax M2.7."),
    ] = None,
    cpus: Annotated[int, typer.Option(help="Sandbox CPU count.")] = 2,
    memory: Annotated[str, typer.Option(help="Sandbox memory, e.g. 4G.")] = "4G",
    clone_mode: Annotated[
        CloneMode,
        typer.Option(help="Git clone mode: full, shallow, partial, or partial-shallow."),
    ] = "shallow",
    repo_cache: Annotated[
        bool,
        typer.Option(help="Use project-local .git-cache to prepare the local session worktree."),
    ] = True,
    destroy_at_end: Annotated[
        bool,
        typer.Option(help="Destroy the sandbox when the run finishes instead of stopping it for resume."),
    ] = False,
    verbose: Annotated[bool, typer.Option(help="Log agent tool calls as they happen.")] = False,
) -> None:
    """Run one agent session in a fresh sandbox."""
    load_dotenv()
    asyncio.run(
        _run(
            repo=repo,
            prompt=prompt,
            backend_name=backend,
            ref=ref,
            image=image,
            model=model or os.environ.get("AGENT_MODEL", DEFAULT_MODEL),
            cpus=cpus,
            memory=memory,
            clone_mode=clone_mode,
            repo_cache=repo_cache,
            destroy_at_end=destroy_at_end,
            verbose=verbose,
        )
    )


@app.command()
def resume(
    session_id: Annotated[str, typer.Argument(help="Session ID returned by a previous run.")],
    prompt: Annotated[str, typer.Option(help="Next task prompt for the coding agent.")],
    model: Annotated[
        str | None,
        typer.Option(help="Optional model override. Defaults to the model stored with the session."),
    ] = None,
    destroy_at_end: Annotated[
        bool,
        typer.Option(help="Destroy the sandbox when this resumed run finishes instead of stopping it."),
    ] = False,
    verbose: Annotated[bool, typer.Option(help="Log agent tool calls as they happen.")] = False,
) -> None:
    """Resume an existing sandbox session with persisted message history."""
    load_dotenv()
    asyncio.run(
        _resume(
            session_id=session_id,
            prompt=prompt,
            model=model,
            destroy_at_end=destroy_at_end,
            verbose=verbose,
        )
    )


@app.command()
def destroy(
    session_id: Annotated[str, typer.Argument(help="Session ID to destroy.")],
) -> None:
    """Destroy a running sandbox session and remove its local metadata."""
    asyncio.run(_destroy(session_id=session_id))


async def _run(
    *,
    repo: str,
    prompt: str,
    backend_name: str,
    ref: str | None,
    image: str,
    model: str,
    cpus: int,
    memory: str,
    clone_mode: CloneMode,
    repo_cache: bool,
    destroy_at_end: bool,
    verbose: bool,
) -> None:
    backend = get_backend(backend_name)
    session = None

    def verbose_log(message: str) -> None:
        if verbose:
            typer.echo(message, err=True)

    worktree = await prepare_local_worktree(
        repo,
        ref=ref,
        clone_mode=clone_mode,
        use_cache=repo_cache,
        logger=verbose_log if verbose else None,
    )

    create_started = time.perf_counter()
    verbose_log("[timing] creating sandbox...")
    spec = SessionSpec(
        repo_url=repo,
        ref=ref,
        image=image,
        cpus=cpus,
        memory=memory,
        clone_mode=clone_mode,
        local_workspace_path=worktree.path,
        logger=verbose_log if verbose else None,
    )
    try:
        session = await backend.create(spec)
    except Exception:
        shutil.rmtree(worktree.path, ignore_errors=True)
        raise
    verbose_log(f"[timing] sandbox ready in {_format_duration(time.perf_counter() - create_started)}")
    record = create_session_record(
        session_id=session.id,
        backend=backend_name,
        container_id=session.id,
        repo_url=repo,
        ref=ref,
        image=image,
        model=model,
        cpus=cpus,
        memory=memory,
        workspace=spec.workspace,
        clone_mode=clone_mode,
        local_worktree_path=str(worktree.path),
    )
    save_session(record)
    verbose_log(f"[session] {session.id}")

    try:
        await _run_agent_and_persist(
            session_id=session.id,
            session=session,
            model=model,
            prompt=prompt,
            verbose_log=verbose_log,
            verbose=verbose,
            message_history=None,
        )
    finally:
        if destroy_at_end:
            await _destroy_session(
                session=session,
                session_id=session.id,
                verbose_log=verbose_log,
                owns_local_workspace=True,
            )
        else:
            await _stop_session(session=session, session_id=session.id, verbose_log=verbose_log)
            typer.echo(f"\nResume this session with: uv run pydantic-ai-sandboxed-tools resume {session.id} --prompt \"...\"")
            typer.echo(f"Destroy it with: uv run pydantic-ai-sandboxed-tools destroy {session.id}")


async def _resume(
    *,
    session_id: str,
    prompt: str,
    model: str | None,
    destroy_at_end: bool,
    verbose: bool,
) -> None:
    def verbose_log(message: str) -> None:
        if verbose:
            typer.echo(message, err=True)

    record = load_session(session_id)
    backend = get_backend(record.backend)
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
            logger=verbose_log if verbose else None,
        )
    )
    message_history = load_messages(session_id)
    live_state = await session.inspect_state()
    if live_state == "running":
        if record.state != "running":
            set_session_state(session_id, "running")
    else:
        await session.start_existing()
        set_session_state(session_id, "running")

    try:
        await _run_agent_and_persist(
            session_id=session_id,
            session=session,
            model=model or record.model,
            prompt=prompt,
            verbose_log=verbose_log,
            verbose=verbose,
            message_history=message_history,
        )
    finally:
        if destroy_at_end:
            await _destroy_session(
                session=session,
                session_id=session_id,
                verbose_log=verbose_log,
                owns_local_workspace=record.owns_local_worktree,
            )
        else:
            await _stop_session(session=session, session_id=session_id, verbose_log=verbose_log)
            typer.echo(f"\nResume this session with: uv run pydantic-ai-sandboxed-tools resume {session_id} --prompt \"...\"")
            typer.echo(f"Destroy it with: uv run pydantic-ai-sandboxed-tools destroy {session_id}")


async def _destroy(*, session_id: str) -> None:
    record = load_session(session_id)
    backend = get_backend(record.backend)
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
        ),
    )
    await _destroy_session(
        session=session,
        session_id=session_id,
        verbose_log=lambda _: None,
        owns_local_workspace=record.owns_local_worktree,
    )
    typer.echo(f"Destroyed session {session_id}")


async def _run_agent_and_persist(
    *,
    session_id: str,
    session,
    model: str,
    prompt: str,
    verbose_log,
    verbose: bool,
    message_history,
) -> None:
    agent_started = time.perf_counter()
    verbose_log("[timing] agent run starting...")
    result = await run_coding_agent(
        model=model,
        prompt=prompt,
        session=session,
        tool_logger=verbose_log if verbose else None,
        message_history=message_history,
    )
    save_messages(session_id, result.messages_json)
    verbose_log(f"[timing] agent run finished in {_format_duration(time.perf_counter() - agent_started)}")
    typer.echo(result.output)
    diff = await session.git_diff()
    await session.sync_from_sandbox()
    if diff:
        typer.echo("\n--- git diff ---\n")
        typer.echo(diff)


async def _destroy_session(*, session, session_id: str, verbose_log, owns_local_workspace: bool) -> None:
    cleanup_started = time.perf_counter()
    verbose_log("[timing] cleaning up sandbox...")
    await session.destroy()
    if session.spec.local_workspace_path and owns_local_workspace:
        shutil.rmtree(session.spec.local_workspace_path, ignore_errors=True)
    delete_session(session_id)
    verbose_log(f"[timing] sandbox cleaned up in {_format_duration(time.perf_counter() - cleanup_started)}")


async def _stop_session(*, session, session_id: str, verbose_log) -> None:
    cleanup_started = time.perf_counter()
    verbose_log("[timing] stopping sandbox...")
    await session.stop()
    set_session_state(session_id, "stopped")
    verbose_log(f"[timing] sandbox stopped in {_format_duration(time.perf_counter() - cleanup_started)}")


def _format_duration(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.2f}s"


if __name__ == "__main__":
    app()
