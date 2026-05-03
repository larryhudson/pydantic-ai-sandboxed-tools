from __future__ import annotations

from firecracker_agent.sandbox.apple_container import AppleContainerBackend
from firecracker_agent.sandbox.base import SandboxBackend
from firecracker_agent.sandbox.docker import DockerBackend
from firecracker_agent.sandbox.firecracker import FirecrackerBackend
from firecracker_agent.sandbox.remote_docker import RemoteDockerBackend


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
