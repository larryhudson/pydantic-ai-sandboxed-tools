from typing import TYPE_CHECKING

from firecracker_agent.sandbox.base import ExecResult, SandboxBackend, SandboxSession, SessionSpec

if TYPE_CHECKING:
    from firecracker_agent.sandbox.runtime import Sandbox, SandboxConfig

__all__ = [
    "ExecResult",
    "Sandbox",
    "SandboxBackend",
    "SandboxConfig",
    "SandboxSession",
    "SessionSpec",
    "init_sandbox",
]


def __getattr__(name: str):
    if name in {"Sandbox", "SandboxConfig", "init_sandbox"}:
        from firecracker_agent.sandbox.runtime import Sandbox, SandboxConfig, init_sandbox

        return {
            "Sandbox": Sandbox,
            "SandboxConfig": SandboxConfig,
            "init_sandbox": init_sandbox,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
