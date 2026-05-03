from __future__ import annotations

import asyncio
from pathlib import Path

from dotenv import load_dotenv
from pydantic_ai import Agent

from pydantic_ai_sandboxed_tools.sandbox.runtime import SandboxConfig, init_sandbox


def log(message: str) -> None:
    print(message, flush=True)


async def main() -> None:
    load_dotenv()
    sandbox = await init_sandbox(
        config=SandboxConfig(
            id="stoa-clone-dev",
            source_path=Path("~/github.com/larryhudson/stoa-clone").expanduser(),
            remote_host="claudebox",
            backend="remote-docker",
            image="alpine/git:latest",
            logger=log,
        )
    )

    try:
        agent = Agent(
            model="fireworks:accounts/fireworks/models/minimax-m2p7",
            tools=sandbox.tools(),
        )

        result = await agent.run(
            "Inspect the repository and make the smallest useful change.",
        )
        print(result.output)
    finally:
        await sandbox.close()

    resumed = await init_sandbox(
        config=SandboxConfig(
            id="stoa-clone-dev",
            remote_host="claudebox",
            backend="remote-docker",
            image="alpine/git:latest",
            logger=log,
        )
    )

    try:
        agent = Agent(
            model="fireworks:accounts/fireworks/models/minimax-m2p7",
            tools=resumed.tools(),
        )

        result = await agent.run(
            "Continue from the previous state and finish the implementation.",
        )
        print(result.output)
    finally:
        await resumed.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
