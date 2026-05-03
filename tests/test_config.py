from pydantic_ai_sandboxed_tools.config import DEFAULT_MODEL


def test_default_model_is_fireworks_minimax() -> None:
    assert DEFAULT_MODEL == "fireworks:accounts/fireworks/models/minimax-m2p7"
