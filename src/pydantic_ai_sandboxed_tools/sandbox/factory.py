from __future__ import annotations

from pydantic_ai_sandboxed_tools.sandbox.apple_container import AppleContainerBackend
from pydantic_ai_sandboxed_tools.sandbox.base import SandboxBackend
from pydantic_ai_sandboxed_tools.sandbox.docker import DockerBackend
from pydantic_ai_sandboxed_tools.sandbox.firecracker import FirecrackerBackend
from pydantic_ai_sandboxed_tools.sandbox.remote_docker import RemoteDockerBackend


def get_backend(name: str, *, remote_host: str | None = None) -> SandboxBackend:
    match name:
        case "docker":
            return DockerBackend()
        case "apple-container":
            return AppleContainerBackend()
        case "firecracker":
            return FirecrackerBackend(host=remote_host or "claudebox")
        case "remote-docker":
            return RemoteDockerBackend(host=remote_host or "claudebox")
        case _:
            raise ValueError(f"Unknown backend: {name}")
