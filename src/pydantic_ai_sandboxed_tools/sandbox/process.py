from __future__ import annotations

import asyncio

from pydantic_ai_sandboxed_tools.sandbox.base import ExecResult, SandboxError


OUTPUT_LIMIT = 20_000


def truncate(value: str, limit: int = OUTPUT_LIMIT) -> str:
    if len(value) <= limit:
        return value
    omitted = len(value) - limit
    return f"{value[:limit]}\n\n[truncated {omitted} characters]"


async def run_host_command(argv: list[str], *, timeout_seconds: int) -> ExecResult:
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            process.communicate(),
            timeout=timeout_seconds,
        )
        exit_code = process.returncode
        timed_out = False
    except TimeoutError:
        process.kill()
        stdout_bytes, stderr_bytes = await process.communicate()
        exit_code = 124
        timed_out = True

    return ExecResult(
        exit_code=exit_code,
        stdout=truncate(stdout_bytes.decode(errors="replace")),
        stderr=truncate(stderr_bytes.decode(errors="replace")),
        timed_out=timed_out,
    )


async def check_host_command(argv: list[str], *, timeout_seconds: int) -> ExecResult:
    result = await run_host_command(argv, timeout_seconds=timeout_seconds)
    if result.exit_code != 0:
        raise SandboxError(result.format_for_model())
    return result
