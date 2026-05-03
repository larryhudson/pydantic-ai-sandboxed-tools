#!/usr/bin/env bash
set -euo pipefail

ROOT="${HOME}/.cache/pydantic-ai-sandboxed-tools/firecracker"
SESSION="${1:-smoke}"
SESSION_DIR="${HOME}/.cache/pydantic-ai-sandboxed-tools/sessions/${SESSION}"
mkdir -p "${SESSION_DIR}"

FIRECRACKER="${ROOT}/firecracker"
KERNEL="$(ls "${ROOT}"/vmlinux-* | tail -1)"
BASE_ROOTFS="$(ls "${ROOT}"/*.ext4 | tail -1)"
KEY="$(ls "${ROOT}"/*.id_rsa | tail -1)"

API_SOCKET="${SESSION_DIR}/firecracker.socket"
LOGFILE="${SESSION_DIR}/firecracker.log"
ROOTFS="${SESSION_DIR}/rootfs.ext4"
PIDFILE="${SESSION_DIR}/firecracker.pid"
TAP_DEV="tap-${SESSION:0:8}"
TAP_IP="172.16.0.1"
GUEST_IP="172.16.0.2"
MASK_SHORT="/30"
FC_MAC="06:00:AC:10:00:02"

sudo pkill -F "${PIDFILE}" 2>/dev/null || true
sudo rm -f "${API_SOCKET}"
sudo ip link del "${TAP_DEV}" 2>/dev/null || true
cp "${BASE_ROOTFS}" "${ROOTFS}"

sudo ip tuntap add dev "${TAP_DEV}" mode tap
sudo ip addr add "${TAP_IP}${MASK_SHORT}" dev "${TAP_DEV}"
sudo ip link set dev "${TAP_DEV}" up
sudo sh -c "echo 1 > /proc/sys/net/ipv4/ip_forward"
sudo iptables -P FORWARD ACCEPT
HOST_IFACE="$(ip -j route list default | jq -r '.[0].dev')"
sudo iptables -t nat -C POSTROUTING -o "${HOST_IFACE}" -j MASQUERADE 2>/dev/null \
  || sudo iptables -t nat -A POSTROUTING -o "${HOST_IFACE}" -j MASQUERADE

sudo "${FIRECRACKER}" --api-sock "${API_SOCKET}" --enable-pci >"${SESSION_DIR}/console.log" 2>&1 &
echo "$!" > "${PIDFILE}"

for _ in $(seq 1 50); do
  [ -S "${API_SOCKET}" ] && break
  sleep 0.1
done

sudo curl -fsS -X PUT --unix-socket "${API_SOCKET}" \
  --data "{\"log_path\":\"${LOGFILE}\",\"level\":\"Info\",\"show_level\":true,\"show_log_origin\":true}" \
  "http://localhost/logger" >/dev/null

sudo curl -fsS -X PUT --unix-socket "${API_SOCKET}" \
  --data "{\"vcpu_count\":1,\"mem_size_mib\":1024}" \
  "http://localhost/machine-config" >/dev/null

sudo curl -fsS -X PUT --unix-socket "${API_SOCKET}" \
  --data "{\"kernel_image_path\":\"${KERNEL}\",\"boot_args\":\"console=ttyS0 reboot=k panic=1 pci=on\"}" \
  "http://localhost/boot-source" >/dev/null

sudo curl -fsS -X PUT --unix-socket "${API_SOCKET}" \
  --data "{\"drive_id\":\"rootfs\",\"path_on_host\":\"${ROOTFS}\",\"is_root_device\":true,\"is_read_only\":false}" \
  "http://localhost/drives/rootfs" >/dev/null

sudo curl -fsS -X PUT --unix-socket "${API_SOCKET}" \
  --data "{\"iface_id\":\"net1\",\"guest_mac\":\"${FC_MAC}\",\"host_dev_name\":\"${TAP_DEV}\"}" \
  "http://localhost/network-interfaces/net1" >/dev/null

sleep 0.05
sudo curl -fsS -X PUT --unix-socket "${API_SOCKET}" \
  --data '{"action_type":"InstanceStart"}' \
  "http://localhost/actions" >/dev/null

for _ in $(seq 1 40); do
  if ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=1 -i "${KEY}" "root@${GUEST_IP}" "true" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "${KEY}" "root@${GUEST_IP}" \
  "ip route replace default via ${TAP_IP} dev eth0; echo 'nameserver 1.1.1.1' > /etc/resolv.conf; uname -a; command -v git || true"
