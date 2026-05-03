from __future__ import annotations

from firecracker_agent.sandbox.oci_cli import OciCliBackend


class AppleContainerBackend(OciCliBackend):
    def __init__(self) -> None:
        super().__init__(
            cli="container",
            name_prefix="agent",
            remove_command="delete",
            force_flag="--force",
            run_args=["--dns", "1.1.1.1"],
        )
