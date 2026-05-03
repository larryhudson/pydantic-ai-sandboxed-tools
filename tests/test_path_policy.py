import pytest

from pydantic_ai_sandboxed_tools.sandbox.base import PathPolicy, UnsafePathError


def test_resolves_repo_relative_path() -> None:
    policy = PathPolicy("/workspace/repo")

    assert policy.resolve_repo_path("src/app.py") == "/workspace/repo/src/app.py"


@pytest.mark.parametrize("path", ["../secret", "src/../../secret", "/etc/passwd"])
def test_rejects_paths_outside_repo(path: str) -> None:
    policy = PathPolicy("/workspace/repo")

    with pytest.raises(UnsafePathError):
        policy.resolve_repo_path(path)
