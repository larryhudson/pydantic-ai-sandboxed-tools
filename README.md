# pydantic-ai-sandboxed-tools

Host-side coding agents with sandboxed filesystem and shell tools.

The core idea is that the agent loop runs on the host machine, but the tools it receives
operate inside an isolated runtime. A Pydantic AI agent can reason locally while
`read_file`, `edit_file`, `write_file`, and `exec_shell` are executed inside Docker,
Apple `container`, remote Docker, or Firecracker.

## Current Shape

The newer API is sandbox-first:

```python
from pathlib import Path

from pydantic_ai import Agent

from pydantic_ai_sandboxed_tools.sandbox.runtime import SandboxConfig, init_sandbox


def log(message: str) -> None:
    print(message, flush=True)


sandbox = await init_sandbox(
    config=SandboxConfig(
        id="stoa-clone-dev",
        source_path=Path("~/github.com/larryhudson/stoa-clone").expanduser(),
        backend="remote-docker",
        remote_host="claudebox",
        image="alpine/git:latest",
        logger=log,
    )
)

agent = Agent(
    model="fireworks:accounts/fireworks/models/minimax-m2p7",
    tools=sandbox.tools(),
)

result = await agent.run("Inspect the repository and make the smallest useful change.")
print(result.output)
await sandbox.close()
```

`sandbox.tools()` returns Pydantic AI-compatible callables:

- `read_file(path)`
- `edit_file(path, old_str, new_str)`
- `write_file(path, content)`
- `exec_shell(command, timeout_seconds=None)`

`edit_file` is deliberately strict: `old_str` must appear exactly once in the file.
If it is missing, empty, or ambiguous, the tool returns a clear error string instead of
making a guess.

## Source Staging

The runtime accepts a local `source_path` rather than cloning Git itself. Git cloning,
branch selection, or worktree preparation should happen outside the sandbox module.

On create, the runtime copies:

```text
source_path -> .sandbox-sources/<sandbox-id>/repo
```

Then the backend runs against that staged copy. This keeps the sandbox from mounting or
uploading the user's original directory directly.

On `sandbox.sync()`, `sandbox.close()`, or `sandbox.cleanup()`, depending on the sync
policy, changes can be copied back:

```text
.sandbox-sources/<sandbox-id>/repo -> source_path
```

The local staging copy respects `.gitignore` by default:

- source to stage uses `rsync -a --delete --delete-excluded --filter ':- .gitignore'`
- stage to source uses `rsync -a --delete --filter ':- .gitignore'`
- `.sandbox-sources/` and `.agent-sessions/` are always excluded

This avoids copying common ignored directories such as `node_modules`, build outputs,
caches, and `.env` files.

## Sync Policies

`SandboxConfig.sync_policy` controls when changes are copied back to `source_path`:

```python
sync_policy="on_close"  # default: sync during close() and cleanup()
sync_policy="manual"    # only sync when sandbox.sync() is called
sync_policy="never"     # never sync back to source_path
```

We tried an `on_write` policy that synced after `write_file` and successful
`exec_shell`, but remote Docker added roughly three seconds after each write or exec, so
it was removed.

## Backends

Implemented backends:

- `docker`: local Docker
- `apple-container`: local Apple `container` on macOS
- `remote-docker`: Docker on a remote host over SSH
- `firecracker`: Firecracker microVMs on a remote Linux host

The backend interface is shared, so the agent tool surface does not change when switching
runtime.

Remote Docker currently works with direct SSH wrappers in the module. A standalone
comparison script also exists that uses Docker contexts directly:

```bash
docker context create claudebox --docker host=ssh://claudebox
uv run python examples/remote_docker_without_module.py
```

That script is intentionally not built on this package. It is useful for comparing how
much code is needed when the sandbox abstraction is removed.

## Fireworks / Pydantic AI

Install dependencies:

```bash
uv sync
```

Create `.env`:

```bash
FIREWORKS_API_KEY=...
```

The examples use:

```text
fireworks:accounts/fireworks/models/minimax-m2p7
```

## Examples

Sandbox API example:

```bash
uv run python examples/future_sandbox_api_example.py
```

Standalone remote Docker comparison:

```bash
uv run python examples/remote_docker_without_module.py
```

The standalone script assumes:

- SSH host: `claudebox`
- Docker context: `claudebox`
- source repo: `~/github.com/larryhudson/stoa-clone`
- image: `alpine/git:latest`

## CLI

The Typer CLI still exists and is useful for end-to-end experiments:

```bash
uv run pydantic-ai-sandboxed-tools run \
  --backend remote-docker \
  --repo https://github.com/example/repo.git \
  --prompt "Inspect the project and make the smallest useful next change."
```

Resume or destroy sessions:

```bash
uv run pydantic-ai-sandboxed-tools resume <session-id> --prompt "Continue the task."
uv run pydantic-ai-sandboxed-tools destroy <session-id>
```

The CLI is older than the `source_path` API and still owns Git cloning/caching through
`.git-cache/`. The direction of travel is to keep Git preparation outside the sandbox
runtime and have higher-level code pass a `source_path`.

## Current Tradeoffs

The module adds value by handling:

- Pydantic AI-compatible tool creation
- path-scoped file operations
- strict file edits
- sandbox session metadata
- resume/stop/destroy lifecycle
- sync policies
- `.gitignore`-aware staging
- backend swapping across Docker, Apple `container`, remote Docker, and Firecracker

The cost is extra orchestration. For remote Docker specifically, the standalone script
showed that going straight from `source_path` to the remote host can be faster than the
module's current two-step staging path:

```text
source_path -> .sandbox-sources/... -> remote host
```

A likely future optimization is a remote-backend mode that skips local staging and uploads
directly to the remote workspace while keeping the same tool API.
