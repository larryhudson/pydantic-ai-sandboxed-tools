#!/usr/bin/env bash
set -euo pipefail

ROOT="${HOME}/.cache/pydantic-ai-sandboxed-tools/firecracker"
BASE_ROOTFS="$(find "${ROOT}" -maxdepth 1 -type f -name 'ubuntu-*.ext4' ! -name '*-runner.ext4' | sort -V | tail -1)"

if [ -z "${BASE_ROOTFS}" ]; then
  echo "No base Ubuntu rootfs found in ${ROOT}" >&2
  exit 1
fi

RUNNER_ROOTFS="${BASE_ROOTFS%.ext4}-runner.ext4"

if [ -f "${RUNNER_ROOTFS}" ]; then
  echo "RUNNER_ROOTFS=${RUNNER_ROOTFS}"
  exit 0
fi

TMP_ROOTFS="${RUNNER_ROOTFS}.tmp"
MOUNT_DIR="$(mktemp -d)"

cleanup() {
  sudo umount -R "${MOUNT_DIR}" 2>/dev/null || true
  rmdir "${MOUNT_DIR}" 2>/dev/null || true
  rm -f "${TMP_ROOTFS}"
}
trap cleanup EXIT

cp --sparse=always "${BASE_ROOTFS}" "${TMP_ROOTFS}"

sudo mount -o loop "${TMP_ROOTFS}" "${MOUNT_DIR}"
sudo mount --bind /dev "${MOUNT_DIR}/dev"
sudo mount -t devpts devpts "${MOUNT_DIR}/dev/pts"
sudo mount -t proc proc "${MOUNT_DIR}/proc"
sudo mount -t sysfs sys "${MOUNT_DIR}/sys"
sudo mount --bind /run "${MOUNT_DIR}/run"
sudo cp /etc/resolv.conf "${MOUNT_DIR}/etc/resolv.conf"
sudo mkdir -p "${MOUNT_DIR}/tmp" "${MOUNT_DIR}/var/tmp"
sudo chmod 1777 "${MOUNT_DIR}/tmp" "${MOUNT_DIR}/var/tmp"
sudo mkdir -p "${MOUNT_DIR}/var/cache/apt/archives/partial"
sudo mkdir -p "${MOUNT_DIR}/var/log/apt" "${MOUNT_DIR}/var/log"
sudo touch "${MOUNT_DIR}/var/log/dpkg.log" "${MOUNT_DIR}/var/log/apt/term.log" "${MOUNT_DIR}/var/log/apt/history.log"

sudo chroot "${MOUNT_DIR}" apt-get update
sudo chroot "${MOUNT_DIR}" env DEBIAN_FRONTEND=noninteractive apt-get install -y \
  ca-certificates \
  coreutils \
  findutils \
  git \
  gzip \
  openssh-client \
  rsync \
  tar
sudo chroot "${MOUNT_DIR}" apt-get clean
sudo rm -rf "${MOUNT_DIR}/var/lib/apt/lists/"*

sudo umount -R "${MOUNT_DIR}"
rmdir "${MOUNT_DIR}"
trap - EXIT

mv "${TMP_ROOTFS}" "${RUNNER_ROOTFS}"
echo "RUNNER_ROOTFS=${RUNNER_ROOTFS}"
