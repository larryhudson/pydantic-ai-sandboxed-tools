from pydantic_ai_sandboxed_tools.git_cache import cache_key_for_repo


def test_cache_key_is_stable_and_readable() -> None:
    key = cache_key_for_repo("https://github.com/octocat/Hello-World.git")

    assert key.startswith("Hello-World-")
    assert len(key.rsplit("-", maxsplit=1)[-1]) == 16


def test_cache_key_sanitizes_non_path_characters() -> None:
    key = cache_key_for_repo("git@github.com:org/repo name.git")

    assert key.startswith("repo-name-")
