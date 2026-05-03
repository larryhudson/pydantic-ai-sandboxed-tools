from __future__ import annotations

import hashlib
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from pydantic_ai_sandboxed_tools.sandbox.process import check_host_command


@dataclass(frozen=True)
class GitCacheResult:
    mirror_path: Path
    cache_key: str
    created: bool


@dataclass(frozen=True)
class LocalWorktreeResult:
    path: Path
    cache_key: str
    used_mirror: bool


def cache_root() -> Path:
    return Path.cwd() / ".git-cache"


def cache_key_for_repo(repo_url: str) -> str:
    digest = hashlib.sha256(repo_url.encode()).hexdigest()[:16]
    name = repo_url.rstrip("/").rsplit("/", maxsplit=1)[-1]
    name = re.sub(r"\.git$", "", name)
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip(".-") or "repo"
    return f"{name}-{digest}"


async def prepare_git_cache(
    repo_url: str,
    *,
    logger: Callable[[str], None] | None = None,
) -> GitCacheResult:
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True)

    key = cache_key_for_repo(repo_url)
    mirror_path = root / f"{key}.git"
    created = not mirror_path.exists()

    started = time.perf_counter()
    _log(logger, f"[timing] git cache {'create' if created else 'fetch'} starting...")

    if created:
        await check_host_command(
            ["git", "clone", "--mirror", repo_url, str(mirror_path)],
            timeout_seconds=300,
        )
    else:
        await check_host_command(
            ["git", "-C", str(mirror_path), "remote", "update", "--prune"],
            timeout_seconds=300,
        )

    _log(logger, f"[timing] git cache ready in {_format_duration(time.perf_counter() - started)}")
    return GitCacheResult(mirror_path=mirror_path, cache_key=key, created=created)


async def prepare_local_worktree(
    repo_url: str,
    *,
    ref: str | None,
    clone_mode: str,
    use_cache: bool,
    logger: Callable[[str], None] | None = None,
) -> LocalWorktreeResult:
    root = cache_root()
    worktrees_root = root / "worktrees"
    worktrees_root.mkdir(parents=True, exist_ok=True)

    key = cache_key_for_repo(repo_url)
    worktree_path = worktrees_root / f"{key}-{uuid.uuid4().hex[:12]}"

    started = time.perf_counter()
    _log(logger, "[timing] local worktree prepare starting...")

    if use_cache:
        cache = await prepare_git_cache(repo_url, logger=logger)
        await check_host_command(["git", "clone", str(cache.mirror_path), str(worktree_path)], timeout_seconds=300)
        await check_host_command(
            ["git", "-C", str(worktree_path), "remote", "set-url", "origin", repo_url],
            timeout_seconds=60,
        )
        if ref:
            await check_host_command(
                ["git", "-C", str(worktree_path), "checkout", ref],
                timeout_seconds=120,
            )
        else:
            await check_host_command(
                ["git", "-C", str(worktree_path), "status", "--short"],
                timeout_seconds=60,
            )
        used_mirror = True
    else:
        command = ["git", "clone", *clone_args(clone_mode)]
        if ref and clone_mode != "partial":
            command.extend(["--branch", ref])
        command.extend([repo_url, str(worktree_path)])
        await check_host_command(command, timeout_seconds=300)
        if ref and clone_mode == "partial":
            await check_host_command(
                ["git", "-C", str(worktree_path), "checkout", ref],
                timeout_seconds=120,
            )
        used_mirror = False

    _log(logger, f"[timing] local worktree ready in {_format_duration(time.perf_counter() - started)}")
    return LocalWorktreeResult(path=worktree_path, cache_key=key, used_mirror=used_mirror)


def clone_args(clone_mode: str) -> list[str]:
    match clone_mode:
        case "shallow":
            return ["--depth", "1", "--single-branch"]
        case "partial":
            return ["--filter=blob:none"]
        case "partial-shallow":
            return ["--depth", "1", "--single-branch", "--filter=blob:none"]
        case "full":
            return []
        case _:
            raise ValueError(f"Unknown clone mode: {clone_mode}")


def _log(logger: Callable[[str], None] | None, message: str) -> None:
    if logger:
        logger(message)


def _format_duration(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.2f}s"
