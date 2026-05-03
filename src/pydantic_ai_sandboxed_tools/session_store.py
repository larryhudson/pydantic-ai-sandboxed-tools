from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import shutil

from pydantic import BaseModel
from pydantic_ai import ModelMessage, ModelMessagesTypeAdapter


def sessions_root() -> Path:
    return Path.cwd() / ".agent-sessions"


class StoredSession(BaseModel):
    session_id: str
    backend: str
    container_id: str
    repo_url: str
    source_path: str | None = None
    ref: str | None = None
    image: str
    model: str
    cpus: int
    memory: str
    workspace: str
    clone_mode: str
    local_worktree_path: str | None = None
    owns_local_worktree: bool = True
    state: str = "running"
    created_at: str
    updated_at: str


def create_session_record(
    *,
    session_id: str,
    backend: str,
    container_id: str,
    repo_url: str,
    ref: str | None,
    image: str,
    model: str,
    cpus: int,
    memory: str,
    workspace: str,
    clone_mode: str,
    local_worktree_path: str | None = None,
    source_path: str | None = None,
    owns_local_worktree: bool = True,
    state: str = "running",
) -> StoredSession:
    now = _now()
    return StoredSession(
        session_id=session_id,
        backend=backend,
        container_id=container_id,
        repo_url=repo_url,
        source_path=source_path,
        ref=ref,
        image=image,
        model=model,
        cpus=cpus,
        memory=memory,
        workspace=workspace,
        clone_mode=clone_mode,
        local_worktree_path=local_worktree_path,
        owns_local_worktree=owns_local_worktree,
        state=state,
        created_at=now,
        updated_at=now,
    )


def save_session(record: StoredSession) -> None:
    path = _session_dir(record.session_id)
    path.mkdir(parents=True, exist_ok=True)
    record.updated_at = _now()
    _metadata_path(record.session_id).write_text(record.model_dump_json(indent=2), encoding="utf-8")


def set_session_state(session_id: str, state: str) -> StoredSession:
    record = load_session(session_id)
    record.state = state
    save_session(record)
    return record


def load_session(session_id: str) -> StoredSession:
    return StoredSession.model_validate_json(_metadata_path(session_id).read_text(encoding="utf-8"))


def save_messages(session_id: str, messages_json: bytes) -> None:
    path = _session_dir(session_id)
    path.mkdir(parents=True, exist_ok=True)
    _messages_path(session_id).write_bytes(messages_json)


def load_messages(session_id: str) -> list[ModelMessage]:
    path = _messages_path(session_id)
    if not path.exists():
        return []
    return ModelMessagesTypeAdapter.validate_json(path.read_bytes())


def delete_session(session_id: str) -> None:
    shutil.rmtree(_session_dir(session_id), ignore_errors=True)


def _session_dir(session_id: str) -> Path:
    return sessions_root() / session_id


def _metadata_path(session_id: str) -> Path:
    return _session_dir(session_id) / "session.json"


def _messages_path(session_id: str) -> Path:
    return _session_dir(session_id) / "messages.json"


def _now() -> str:
    return datetime.now(UTC).isoformat()
