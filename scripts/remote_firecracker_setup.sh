#!/usr/bin/env bash
set -euo pipefail

ROOT="${HOME}/.cache/pydantic-ai-sandboxed-tools/firecracker"
mkdir -p "${ROOT}"
cd "${ROOT}"

sudo apt-get update
sudo apt-get install -y curl e2fsprogs iproute2 iptables jq openssh-client squashfs-tools wget

ARCH="$(uname -m)"
release_url="https://github.com/firecracker-microvm/firecracker/releases"
latest="$(basename "$(curl -fsSLI -o /dev/null -w '%{url_effective}' "${release_url}/latest")")"

if [ ! -x "${ROOT}/firecracker" ]; then
  curl -L "${release_url}/download/${latest}/firecracker-${latest}-${ARCH}.tgz" | tar -xz
  cp "release-${latest}-${ARCH}/firecracker-${latest}-${ARCH}" "${ROOT}/firecracker"
  chmod +x "${ROOT}/firecracker"
fi

CI_VERSION="${latest%.*}"

if ! ls "${ROOT}"/vmlinux-* >/dev/null 2>&1; then
  latest_kernel_key="$(
    curl -fsSL "http://spec.ccfc.min.s3.amazonaws.com/?prefix=firecracker-ci/${CI_VERSION}/${ARCH}/vmlinux-&list-type=2" \
      | grep -oP "(?<=<Key>)(firecracker-ci/${CI_VERSION}/${ARCH}/vmlinux-[0-9]+\.[0-9]+\.[0-9]{1,3})(?=</Key>)" \
      | sort -V \
      | tail -1
  )"
  wget "https://s3.amazonaws.com/spec.ccfc.min/${latest_kernel_key}"
fi

if ! ls "${ROOT}"/*.ext4 >/dev/null 2>&1; then
  latest_ubuntu_key="$(
    curl -fsSL "http://spec.ccfc.min.s3.amazonaws.com/?prefix=firecracker-ci/${CI_VERSION}/${ARCH}/ubuntu-&list-type=2" \
      | grep -oP "(?<=<Key>)(firecracker-ci/${CI_VERSION}/${ARCH}/ubuntu-[0-9]+\.[0-9]+\.squashfs)(?=</Key>)" \
      | sort -V \
      | tail -1
  )"
  ubuntu_version="$(basename "${latest_ubuntu_key}" .squashfs | grep -oE '[0-9]+\.[0-9]+')"
  wget -O "ubuntu-${ubuntu_version}.squashfs.upstream" "https://s3.amazonaws.com/spec.ccfc.min/${latest_ubuntu_key}"
  rm -rf squashfs-root
  unsquashfs "ubuntu-${ubuntu_version}.squashfs.upstream"
  ssh-keygen -f id_rsa -N "" -q
  sudo mkdir -p squashfs-root/root/.ssh
  sudo cp id_rsa.pub squashfs-root/root/.ssh/authorized_keys
  mv id_rsa "ubuntu-${ubuntu_version}.id_rsa"
  sudo chown -R root:root squashfs-root
  truncate -s 2G "ubuntu-${ubuntu_version}.ext4"
  sudo mkfs.ext4 -d squashfs-root -F "ubuntu-${ubuntu_version}.ext4"
fi

echo "ROOT=${ROOT}"
echo "FIRECRACKER=${ROOT}/firecracker"
echo "KERNEL=$(ls "${ROOT}"/vmlinux-* | tail -1)"
echo "ROOTFS=$(ls "${ROOT}"/*.ext4 | tail -1)"
echo "KEY=$(ls "${ROOT}"/*.id_rsa | tail -1)"
