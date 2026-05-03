from __future__ import annotations

import base64
import hashlib
import shlex
import time
from dataclasses import dataclass

from pydantic_ai_sandboxed_tools.sandbox.base import (
    ExecResult,
    PathPolicy,
    SandboxBackend,
    SandboxError,
    SessionSpec,
)
from pydantic_ai_sandboxed_tools.sandbox.process import check_host_command, run_host_command


REMOTE_HOST = "claudebox"
REMOTE_ROOT = "$HOME/.cache/pydantic-ai-sandboxed-tools"


class FirecrackerBackend(SandboxBackend):
    def __init__(self, host: str = REMOTE_HOST) -> None:
        self.host = host

    async def create(self, spec: SessionSpec) -> "FirecrackerSession":
        session_id = _session_id()
        session = FirecrackerSession(id=session_id, spec=spec, host=self.host)
        try:
            await session.launch()
            if spec.local_workspace_path:
                await session.import_local_workspace()
            else:
                await session.clone_repo()
            return session
        except Exception:
            await session.destroy()
            raise

    def attach(self, session_id: str, spec: SessionSpec) -> "FirecrackerSession":
        return FirecrackerSession(id=session_id, spec=spec, host=self.host)


@dataclass
class FirecrackerSession:
    id: str
    spec: SessionSpec
    host: str = REMOTE_HOST

    @property
    def path_policy(self) -> PathPolicy:
        return PathPolicy(self.spec.workspace)

    async def launch(self) -> None:
        guest_octet = _guest_octet(self.id)
        script = f"""
set -euo pipefail

ROOT="{REMOTE_ROOT}/firecracker"
SESSION_DIR="{REMOTE_ROOT}/sessions/{self.id}"
mkdir -p "${{SESSION_DIR}}"

FIRECRACKER="${{ROOT}}/firecracker"
KERNEL="$(ls "${{ROOT}}"/vmlinux-* | tail -1)"
BASE_ROOTFS="$(
  find "${{ROOT}}" -maxdepth 1 -type f -name '*-runner.ext4' | sort -V | tail -1
)"
if [ -z "${{BASE_ROOTFS}}" ]; then
  BASE_ROOTFS="$(
    find "${{ROOT}}" -maxdepth 1 -type f -name '*.ext4' ! -name '*-runner.ext4' | sort -V | tail -1
  )"
fi
KEY="$(ls "${{ROOT}}"/*.id_rsa | tail -1)"

test -x "${{FIRECRACKER}}"
test -f "${{KERNEL}}"
test -f "${{BASE_ROOTFS}}"
test -f "${{KEY}}"

API_SOCKET="${{SESSION_DIR}}/firecracker.socket"
LOGFILE="${{SESSION_DIR}}/firecracker.log"
ROOTFS="${{SESSION_DIR}}/rootfs.ext4"
PIDFILE="${{SESSION_DIR}}/firecracker.pid"
SNAPSHOT="${{SESSION_DIR}}/snapshot.vmstate"
MEMFILE="${{SESSION_DIR}}/snapshot.mem"
TAP_DEV="fc{self.id[-8:]}"
TAP_IP="172.16.{guest_octet}.1"
GUEST_IP="172.16.{guest_octet}.2"
MASK_SHORT="/30"
FC_MAC="$(printf '06:00:AC:10:%02X:02' {guest_octet})"

if [ -s "${{PIDFILE}}" ] && sudo kill -0 "$(cat "${{PIDFILE}}")" 2>/dev/null; then
  echo "${{GUEST_IP}}"
  exit 0
fi

sudo rm -f "${{API_SOCKET}}"
sudo ip link del "${{TAP_DEV}}" 2>/dev/null || true
if [ ! -f "${{ROOTFS}}" ]; then
  cp "${{BASE_ROOTFS}}" "${{ROOTFS}}"
fi

sudo ip tuntap add dev "${{TAP_DEV}}" mode tap
sudo ip addr add "${{TAP_IP}}${{MASK_SHORT}}" dev "${{TAP_DEV}}"
sudo ip link set dev "${{TAP_DEV}}" up
sudo sh -c "echo 1 > /proc/sys/net/ipv4/ip_forward"
sudo iptables -P FORWARD ACCEPT
HOST_IFACE="$(ip -j route list default | jq -r '.[0].dev')"
sudo iptables -t nat -C POSTROUTING -o "${{HOST_IFACE}}" -j MASQUERADE 2>/dev/null \\
  || sudo iptables -t nat -A POSTROUTING -o "${{HOST_IFACE}}" -j MASQUERADE

sudo "${{FIRECRACKER}}" --api-sock "${{API_SOCKET}}" --enable-pci >"${{SESSION_DIR}}/console.log" 2>&1 &
echo "$!" > "${{PIDFILE}}"

for _ in $(seq 1 50); do
  [ -S "${{API_SOCKET}}" ] && break
  sleep 0.1
done

sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
  --data "{{\\"log_path\\":\\"${{LOGFILE}}\\",\\"level\\":\\"Info\\",\\"show_level\\":true,\\"show_log_origin\\":true}}" \\
  "http://localhost/logger" >/dev/null

if [ -f "${{SNAPSHOT}}" ] && [ -f "${{MEMFILE}}" ]; then
  sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
    --data "{{\\"snapshot_path\\":\\"${{SNAPSHOT}}\\",\\"mem_backend\\":{{\\"backend_path\\":\\"${{MEMFILE}}\\",\\"backend_type\\":\\"File\\"}},\\"track_dirty_pages\\":true,\\"resume_vm\\":true}}" \\
    "http://localhost/snapshot/load" >/dev/null

  for _ in $(seq 1 80); do
    if ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=1 -i "${{KEY}}" "root@${{GUEST_IP}}" "true" >/dev/null 2>&1; then
      break
    fi
    sleep 0.25
  done

  echo "${{GUEST_IP}}"
  exit 0
fi

sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
  --data "{{\\"vcpu_count\\":{self.spec.cpus},\\"mem_size_mib\\":{_memory_mib(self.spec.memory)},\\"track_dirty_pages\\":true}}" \\
  "http://localhost/machine-config" >/dev/null
sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
  --data "{{\\"kernel_image_path\\":\\"${{KERNEL}}\\",\\"boot_args\\":\\"console=ttyS0 reboot=k panic=1 pci=on\\"}}" \\
  "http://localhost/boot-source" >/dev/null
sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
  --data "{{\\"drive_id\\":\\"rootfs\\",\\"path_on_host\\":\\"${{ROOTFS}}\\",\\"is_root_device\\":true,\\"is_read_only\\":false}}" \\
  "http://localhost/drives/rootfs" >/dev/null
sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
  --data "{{\\"iface_id\\":\\"net1\\",\\"guest_mac\\":\\"${{FC_MAC}}\\",\\"host_dev_name\\":\\"${{TAP_DEV}}\\"}}" \\
  "http://localhost/network-interfaces/net1" >/dev/null

sleep 0.05
sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
  --data '{{"action_type":"InstanceStart"}}' \\
  "http://localhost/actions" >/dev/null

for _ in $(seq 1 80); do
  if ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=1 -i "${{KEY}}" "root@${{GUEST_IP}}" "true" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "${{KEY}}" "root@${{GUEST_IP}}" \\
  "ip route replace default via ${{TAP_IP}} dev eth0; echo 'nameserver 1.1.1.1' > /etc/resolv.conf"

echo "${{GUEST_IP}}"
"""
        self._log("[timing] firecracker launch starting...")
        result = await run_host_command(_ssh(self.host, script), timeout_seconds=300)
        if result.exit_code != 0:
            guest_ip = f"172.16.{guest_octet}.2"
            if guest_ip not in result.stdout or await self.inspect_state() != "running":
                raise SandboxError(result.format_for_model())
        self._log("[timing] firecracker launch finished")

    async def clone_repo(self) -> None:
        self._log(f"[timing] repo setup starting... clone_mode={self.spec.clone_mode}")
        bootstrap = await self.exec(
            [
                "sh",
                "-lc",
                "command -v git >/dev/null || (apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y git ca-certificates)",
            ],
            timeout_seconds=300,
        )
        if bootstrap.exit_code != 0:
            raise SandboxError(bootstrap.format_for_model())

        script = _clone_script()
        result = await self.exec(
            [
                "sh",
                "-c",
                script,
                "setup-repo",
                self.spec.repo_url,
                self.spec.workspace,
                self.spec.ref or "",
                self.spec.clone_mode,
            ],
            timeout_seconds=300,
        )
        if result.exit_code != 0:
            raise SandboxError(result.format_for_model())
        sync_result = await self.exec(["sync"], timeout_seconds=60)
        if sync_result.exit_code != 0:
            raise SandboxError(sync_result.format_for_model())
        self._log("[timing] repo setup finished")

    async def import_local_workspace(self) -> None:
        if not self.spec.local_workspace_path:
            raise SandboxError("local_workspace_path is required for workspace import")

        started = time.perf_counter()
        self._log("[timing] workspace upload starting...")
        remote_repo = f".cache/pydantic-ai-sandboxed-tools/sessions/{self.id}/import/repo/"
        await check_host_command(
            _ssh(
                self.host,
                f'mkdir -p "{REMOTE_ROOT}/sessions/{self.id}/import/repo"',
            ),
            timeout_seconds=60,
        )
        await check_host_command(
            [
                "rsync",
                "-az",
                "--delete",
                f"{self.spec.local_workspace_path}/",
                f"{self.host}:{remote_repo}",
            ],
            timeout_seconds=300,
        )
        self._log(f"[timing] workspace upload finished in {_format_duration(time.perf_counter() - started)}")

        self._log("[timing] workspace import starting...")
        guest_octet = _guest_octet(self.id)
        workspace = shlex.quote(self.spec.workspace)
        script = f"""
set -euo pipefail

ROOT="{REMOTE_ROOT}/firecracker"
SESSION_DIR="{REMOTE_ROOT}/sessions/{self.id}"
GUEST_IP="172.16.{guest_octet}.2"
TAP_IP="172.16.{guest_octet}.1"
KEY="$(ls "${{ROOT}}"/*.id_rsa | tail -1)"

ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=3 -i "${{KEY}}" "root@${{GUEST_IP}}" \\
  "command -v git >/dev/null || (apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y git ca-certificates)"

cd "${{SESSION_DIR}}/import/repo"
tar -cf - . | ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "${{KEY}}" "root@${{GUEST_IP}}" \\
  "rm -rf {workspace}; mkdir -p {workspace}; tar -xf - -C {workspace}; git config --global --add safe.directory {workspace}; sync"
"""
        await check_host_command(_ssh(self.host, script), timeout_seconds=300)
        self._log(f"[timing] workspace import finished in {_format_duration(time.perf_counter() - started)}")

    async def exec(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
    ) -> ExecResult:
        command = shlex.join(argv)
        if cwd:
            command = f"cd {shlex.quote(cwd)} && {command}"
        return await run_host_command(
            _guest_ssh(self.host, self.id, command),
            timeout_seconds=timeout_seconds or self.spec.command_timeout_seconds,
        )

    async def read_file(self, path: str) -> str:
        resolved = self.path_policy.resolve_repo_path(path)
        result = await self.exec(["cat", resolved])
        return result.format_for_model() if result.exit_code != 0 else result.stdout

    async def write_file(self, path: str, content: str) -> None:
        resolved = self.path_policy.resolve_repo_path(path)
        encoded = base64.b64encode(content.encode()).decode()
        result = await self.exec(
            [
                "sh",
                "-c",
                'mkdir -p "$(dirname "$1")" && printf %s "$2" | base64 -d > "$1"',
                "write-file",
                resolved,
                encoded,
            ]
        )
        if result.exit_code != 0:
            raise SandboxError(result.format_for_model())

    async def list_files(self, path: str = ".") -> str:
        resolved = self.path_policy.resolve_repo_path(path)
        result = await self.exec(["find", resolved, "-maxdepth", "2", "-type", "f"], cwd=self.spec.workspace)
        return result.format_for_model() if result.exit_code != 0 else result.stdout

    async def git_diff(self) -> str:
        result = await self.exec(
            ["git", "-c", f"safe.directory={self.spec.workspace}", "diff", "--", "."],
            cwd=self.spec.workspace,
        )
        return result.format_for_model() if result.exit_code != 0 else result.stdout

    async def sync_from_sandbox(self) -> None:
        if not self.spec.local_workspace_path:
            return

        started = time.perf_counter()
        self._log("[timing] workspace sync-back starting...")
        guest_octet = _guest_octet(self.id)
        workspace = shlex.quote(self.spec.workspace)
        script = f"""
set -euo pipefail

ROOT="{REMOTE_ROOT}/firecracker"
SESSION_DIR="{REMOTE_ROOT}/sessions/{self.id}"
GUEST_IP="172.16.{guest_octet}.2"
KEY="$(ls "${{ROOT}}"/*.id_rsa | tail -1)"
EXPORT_DIR="${{SESSION_DIR}}/export/repo"

rm -rf "${{EXPORT_DIR}}"
mkdir -p "${{EXPORT_DIR}}"
ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=3 -i "${{KEY}}" "root@${{GUEST_IP}}" \\
  "cd {workspace}; sync; tar -cf - ." | tar -xf - -C "${{EXPORT_DIR}}"
"""
        await check_host_command(_ssh(self.host, script), timeout_seconds=300)
        remote_export = f"{self.host}:.cache/pydantic-ai-sandboxed-tools/sessions/{self.id}/export/repo/"
        await check_host_command(
            [
                "rsync",
                "-az",
                "--delete",
                remote_export,
                f"{self.spec.local_workspace_path}/",
            ],
            timeout_seconds=300,
        )
        self._log(f"[timing] workspace sync-back finished in {_format_duration(time.perf_counter() - started)}")

    async def inspect_state(self) -> str | None:
        result = await run_host_command(
            _ssh(
                self.host,
                f'PIDFILE="{REMOTE_ROOT}/sessions/{self.id}/firecracker.pid"; '
                'if [ -s "$PIDFILE" ] && sudo kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then echo running; else echo stopped; fi',
            ),
            timeout_seconds=60,
        )
        state = result.stdout.strip()
        return state if result.exit_code == 0 and state else None

    async def stop(self) -> None:
        guest_octet = _guest_octet(self.id)
        script = f"""
set -euo pipefail

ROOT="{REMOTE_ROOT}/firecracker"
SESSION_DIR="{REMOTE_ROOT}/sessions/{self.id}"
PIDFILE="${{SESSION_DIR}}/firecracker.pid"
API_SOCKET="${{SESSION_DIR}}/firecracker.socket"
SNAPSHOT="${{SESSION_DIR}}/snapshot.vmstate"
MEMFILE="${{SESSION_DIR}}/snapshot.mem"
TAP_DEV="fc{self.id[-8:]}"
GUEST_IP="172.16.{guest_octet}.2"
KEY="$(ls "${{ROOT}}"/*.id_rsa | tail -1)"

if [ -s "${{PIDFILE}}" ] && sudo kill -0 "$(cat "${{PIDFILE}}")" 2>/dev/null; then
  ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=3 -i "${{KEY}}" "root@${{GUEST_IP}}" \\
    "sync" >/dev/null 2>&1 || true
  rm -f "${{SNAPSHOT}}" "${{MEMFILE}}"
  if ! sudo curl -fsS -X PATCH --unix-socket "${{API_SOCKET}}" \\
    --data '{{"state":"Paused"}}' \\
    "http://localhost/vm" >/dev/null; then
    rm -f "${{SNAPSHOT}}" "${{MEMFILE}}"
  elif ! sudo curl -fsS -X PUT --unix-socket "${{API_SOCKET}}" \\
    --data "{{\\"snapshot_type\\":\\"Full\\",\\"snapshot_path\\":\\"${{SNAPSHOT}}\\",\\"mem_file_path\\":\\"${{MEMFILE}}\\"}}" \\
    "http://localhost/snapshot/create" >/dev/null; then
    rm -f "${{SNAPSHOT}}" "${{MEMFILE}}"
  fi
  sudo kill "$(cat "${{PIDFILE}}")" 2>/dev/null || true
fi

sudo rm -f "${{PIDFILE}}" "${{API_SOCKET}}"
sudo ip link del "${{TAP_DEV}}" 2>/dev/null || true
"""
        await run_host_command(
            _ssh(self.host, script),
            timeout_seconds=300,
        )

    async def start_existing(self) -> None:
        await self.launch()

    async def destroy(self) -> None:
        script = f"""
set -euo pipefail

SESSION_DIR="{REMOTE_ROOT}/sessions/{self.id}"
PIDFILE="${{SESSION_DIR}}/firecracker.pid"
TAP_DEV="fc{self.id[-8:]}"

if [ -s "${{PIDFILE}}" ]; then
  sudo kill "$(cat "${{PIDFILE}}")" 2>/dev/null || true
fi
sudo rm -f "${{PIDFILE}}" "${{SESSION_DIR}}/firecracker.socket"
sudo ip link del "${{TAP_DEV}}" 2>/dev/null || true
"""
        await run_host_command(
            _ssh(self.host, script),
            timeout_seconds=120,
        )
        await run_host_command(
            _ssh(self.host, f"rm -rf {REMOTE_ROOT}/sessions/{shlex.quote(self.id)}"),
            timeout_seconds=120,
        )

    def _log(self, message: str) -> None:
        if self.spec.logger:
            self.spec.logger(message)


def _ssh(host: str, script: str) -> list[str]:
    return ["ssh", host, f"bash -lc {shlex.quote(script)}"]


def _guest_ssh(host: str, session_id: str, command: str) -> list[str]:
    guest_octet = _guest_octet(session_id)
    guest_ip = f"172.16.{guest_octet}.2"
    key = f"{REMOTE_ROOT}/firecracker/$(ls {REMOTE_ROOT}/firecracker/*.id_rsa | xargs -n1 basename | tail -1)"
    remote_command = (
        f"ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
        f"-o ConnectTimeout=3 -i {key} root@{guest_ip} {shlex.quote(command)}"
    )
    return ["ssh", host, remote_command]


def _session_id() -> str:
    return f"fc-{hashlib.sha256(str(__import__('uuid').uuid4()).encode()).hexdigest()[:12]}"


def _guest_octet(session_id: str) -> int:
    return 10 + (int(hashlib.sha256(session_id.encode()).hexdigest()[:2], 16) % 200)


def _memory_mib(memory: str) -> int:
    value = memory.strip().upper()
    if value.endswith("G"):
        return int(float(value[:-1]) * 1024)
    if value.endswith("M"):
        return int(float(value[:-1]))
    return int(value)


def _format_duration(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.2f}s"


def _clone_script() -> str:
    return """
set -eu
mkdir -p /workspace
repo_url="$1"
workspace="$2"
ref="$3"
clone_mode="$4"

set -- git clone
case "$clone_mode" in
  shallow)
    set -- "$@" --depth 1 --single-branch
    ;;
  partial)
    set -- "$@" --filter=blob:none
    ;;
  partial-shallow)
    set -- "$@" --depth 1 --single-branch --filter=blob:none
    ;;
  full)
    ;;
  *)
    echo "unknown clone mode: $clone_mode" >&2
    exit 2
    ;;
esac

if [ -n "$ref" ] && [ "$clone_mode" != "partial" ]; then
  set -- "$@" --branch "$ref"
fi

"$@" "$repo_url" "$workspace"

if [ -n "$ref" ] && [ "$clone_mode" = "partial" ]; then
  cd "$workspace"
  git checkout "$ref"
elif [ -n "$ref" ]; then
  cd "$workspace"
  git status --short >/dev/null
fi
"""
