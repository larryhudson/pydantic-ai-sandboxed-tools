from __future__ import annotations

from pydantic_ai_sandboxed_tools.sandbox.oci_cli import OciCliBackend


class DockerBackend(OciCliBackend):
    def __init__(self) -> None:
        super().__init__(
            cli="docker",
            name_prefix="agent",
            remove_command="rm",
            force_flag="--force",
        )
