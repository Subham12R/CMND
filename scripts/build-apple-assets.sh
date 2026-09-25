#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
output_dir="${ODESSUS_APPLE_ASSET_OUTPUT:-${repo_root}/dist/apple-virtualization}"
builder="${ODESSUS_APPLE_ASSET_BUILDER:-odessus-apple-noble}"
ubuntu_release="${ODESSUS_APPLE_UBUNTU_RELEASE:-noble}"
rootfs_size="${ODESSUS_APPLE_ROOTFS_SIZE:-4G}"
plan=false
force=false
auto_start=false
integration=false

usage() {
  cat <<'EOF'
Build local Apple Virtualization assets with an ARM64 Ubuntu machine in OrbStack.

Usage:
  scripts/build-apple-assets.sh [options]

Options:
  --output-dir PATH       Asset output directory (default: dist/apple-virtualization)
  --builder NAME          OrbStack machine name (default: odessus-apple-noble)
  --ubuntu-release NAME   Ubuntu release passed to debootstrap (default: noble)
  --rootfs-size SIZE      Raw ext4 image size, e.g. 4G (default: 4G)
  --auto-start-orbstack   Start OrbStack when it is installed but stopped
  --force                 Replace existing generated assets
  --integration           Run the opt-in Apple VM lifecycle test after doctor
  --plan                  Print the plan without requiring OrbStack or writing files
  -h, --help              Show this help
EOF
}

fail() {
  printf 'build-apple-assets: %s\n' "$1" >&2
  exit 2
}

absolute_path() {
  local path=$1
  if [[ "$path" == /* ]]; then
    printf '%s\n' "$path"
  else
    printf '%s/%s\n' "$repo_root" "$path"
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir)
      [[ $# -ge 2 ]] || fail "--output-dir requires a value"
      output_dir=$2
      shift 2
      ;;
    --builder)
      [[ $# -ge 2 ]] || fail "--builder requires a value"
      builder=$2
      shift 2
      ;;
    --ubuntu-release)
      [[ $# -ge 2 ]] || fail "--ubuntu-release requires a value"
      ubuntu_release=$2
      shift 2
      ;;
    --rootfs-size)
      [[ $# -ge 2 ]] || fail "--rootfs-size requires a value"
      rootfs_size=$2
      shift 2
      ;;
    --auto-start-orbstack)
      auto_start=true
      shift
      ;;
    --force)
      force=true
      shift
      ;;
    --integration)
      integration=true
      shift
      ;;
    --plan)
      plan=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      fail "unknown option: $1"
      ;;
  esac
done

output_dir=$(absolute_path "$output_dir")

[[ "$builder" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || \
  fail "builder name contains unsupported characters: $builder"
[[ "$ubuntu_release" =~ ^[a-z][a-z0-9-]*$ ]] || \
  fail "Ubuntu release contains unsupported characters: $ubuntu_release"
[[ "$rootfs_size" =~ ^[1-9][0-9]*[KMG]$ ]] || \
  fail "rootfs size must look like 1G, 512M, or 4096K: $rootfs_size"

if [[ "$plan" == true ]]; then
  printf 'runtime=orbstack\n'
  printf 'builder=%s\n' "$builder"
  printf 'ubuntu_release=%s\n' "$ubuntu_release"
  printf 'rootfs_size=%s\n' "$rootfs_size"
  printf 'output_dir=%s\n' "$output_dir"
  printf 'integration=%s\n' "$integration"
  exit 0
fi

[[ "$(uname -s)" == "Darwin" ]] || fail "Apple assets require macOS"
[[ "$(uname -m)" == "arm64" ]] || fail "Apple assets require an arm64 Mac"

for command in orb orbctl shasum; do
  command -v "$command" >/dev/null 2>&1 || fail "required command is missing: $command"
done

orb_status=$(orbctl status 2>/dev/null || true)
if ! grep -qi 'running' <<<"$orb_status"; then
  if [[ "$auto_start" != true ]]; then
    fail "OrbStack is not running; use --auto-start-orbstack or run orbctl start"
  fi
  orbctl start
  for _ in $(seq 1 30); do
    orb_status=$(orbctl status 2>/dev/null || true)
    grep -qi 'running' <<<"$orb_status" && break
    sleep 1
done
  grep -qi 'running' <<<"$orb_status" || fail "OrbStack did not become ready"
fi

if [[ -e "$output_dir" && "$force" != true ]]; then
  for artifact in helper kernel initrd rootfs guest env manifest doctor; do
    [[ ! -e "$output_dir/$artifact" ]] || fail "output exists; use --force: $output_dir/$artifact"
  done
fi
mkdir -p "$output_dir"

printf 'building guest agent\n' >&2
guest_output="$output_dir/guest"
ODESSUS_GUEST_OUTPUT="$guest_output" \
  "$repo_root/scripts/build-apple-guest-agent.sh" >/dev/null

printf 'building signed Apple helper\n' >&2
helper_log=$(mktemp)
trap 'rm -f "$helper_log"' EXIT
"$repo_root/scripts/build-apple-virtualization-helper.sh" 2>&1 | tee "$helper_log"
helper_output=$(tail -n 1 "$helper_log")
[[ -x "$helper_output" ]] || fail "helper build did not produce an executable: $helper_output"

if ! orb list 2>/dev/null | awk '{print $1}' | grep -Fxq "$builder"; then
  printf 'creating OrbStack builder %s\n' "$builder" >&2
  orb create "ubuntu:${ubuntu_release}" "$builder"
fi

orb -m "$builder" sh -c 'test "$(uname -m)" = aarch64'
orb -m "$builder" sh -c '. /etc/os-release && test "$ID" = ubuntu'

build_id="odessus-apple-$$-$(date +%s)"
builder_home=$(orb -m "$builder" sh -c 'printf %s "$HOME"')
remote_guest_dir="${builder_home}/odessus-assets/${build_id}"
remote_guest="${remote_guest_dir}/guest"
remote_root="/tmp/${build_id}"
remote_kernel="${remote_root}/Image"
remote_initrd="${remote_root}/initrd"
remote_rootfs="${remote_root}/rootfs.ext4"
remote_config="${remote_root}/kernel.config"

orbctl run -m "$builder" mkdir -p "$remote_guest_dir" "$remote_root"
orbctl push -m "$builder" "$guest_output" "odessus-assets/${build_id}/"

printf 'provisioning Ubuntu ARM64 rootfs in OrbStack\n' >&2
orb -m "$builder" sudo bash -s -- \
  "$ubuntu_release" \
  "$rootfs_size" \
  "$remote_guest" \
  "$remote_root" \
  "$remote_kernel" \
  "$remote_rootfs" \
  "$remote_config" \
  "$remote_initrd" <<'REMOTE_BUILDER'
set -euo pipefail

release=$1
rootfs_size=$2
guest_binary=$3
work_root=$4
kernel_output=$5
rootfs_output=$6
config_output=$7
initrd_output=$8
mount_point="${work_root}/mnt"
mirror='http://ports.ubuntu.com/ubuntu-ports'

unmount_rootfs() {
  mountpoint -q "${mount_point}/dev" && umount -R "${mount_point}/dev"
  mountpoint -q "${mount_point}/proc" && umount "${mount_point}/proc"
  mountpoint -q "${mount_point}/sys" && umount "${mount_point}/sys"
  mountpoint -q "${mount_point}" && umount "${mount_point}"
}

cleanup() {
  set +e
  unmount_rootfs
}
trap cleanup EXIT

rm -rf "$work_root"
mkdir -p "$mount_point"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  debootstrap \
  e2fsprogs

truncate -s "$rootfs_size" "$rootfs_output"
mkfs.ext4 -F -L odessus-root "$rootfs_output"
mount -o loop "$rootfs_output" "$mount_point"
debootstrap --arch=arm64 --variant=minbase "$release" "$mount_point" "$mirror"

rm -f "$mount_point/etc/resolv.conf"
cp -L /etc/resolv.conf "$mount_point/etc/resolv.conf"
cat > "$mount_point/etc/apt/sources.list" <<EOF
 deb [arch=arm64] $mirror $release main universe
 deb [arch=arm64] $mirror ${release}-updates main universe
 deb [arch=arm64] $mirror ${release}-security main universe
EOF
sed -i 's/^ //' "$mount_point/etc/apt/sources.list"

mount --rbind /dev "$mount_point/dev"
mount --make-rslave "$mount_point/dev"
mount -t proc proc "$mount_point/proc"
mount -t sysfs sysfs "$mount_point/sys"

chroot "$mount_point" /usr/bin/env -i \
  HOME=/root \
  PATH=/usr/sbin:/usr/bin:/sbin:/bin \
  DEBIAN_FRONTEND=noninteractive \
  /bin/bash -s <<'ROOTFS'
set -euo pipefail
apt-get update
apt-get install -y \
  ca-certificates \
  kmod \
  linux-image-virtual \
  mount \
  systemd-sysv
mkdir -p /workspace /usr/local/bin /etc/modules-load.d /etc/systemd/system/multi-user.target.wants
ROOTFS

install -m 0755 "$guest_binary" "$mount_point/usr/local/bin/odessus-guest"

cat > "$mount_point/etc/fstab" <<'EOF'
workspace /workspace virtiofs defaults 0 0
EOF

cat > "$mount_point/etc/modules-load.d/odessus.conf" <<'EOF'
virtiofs
vsock
vmw_vsock_virtio_transport_common
vmw_vsock_virtio_transport
EOF

cat > "$mount_point/etc/systemd/system/odessus-guest.service" <<'EOF'
[Unit]
Description=Odessus guest command agent
After=systemd-modules-load.service local-fs.target
RequiresMountsFor=/workspace

[Service]
ExecStart=/usr/local/bin/odessus-guest --port 1024
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF
ln -s ../odessus-guest.service \
  "$mount_point/etc/systemd/system/multi-user.target.wants/odessus-guest.service"

kernel=$(find "$mount_point/boot" -maxdepth 1 -type f -name 'vmlinuz-*' | sort | tail -n 1)
[[ -n "$kernel" ]] || { echo 'Ubuntu kernel image was not installed' >&2; exit 1; }
kernel_name=$(basename "$kernel")
version=${kernel_name#vmlinuz-}
config="$mount_point/boot/config-${version}"
[[ -f "$config" ]] || { echo "kernel config is missing: $config" >&2; exit 1; }

for symbol in CONFIG_VIRTIO CONFIG_VIRTIO_BLK CONFIG_VIRTIO_MMIO CONFIG_EXT4_FS; do
  grep -q "^${symbol}=y$" "$config" || {
    echo "kernel requires built-in ${symbol}" >&2
    exit 1
  }
done

for module in virtiofs vsock vmw_vsock_virtio_transport_common vmw_vsock_virtio_transport; do
  find "$mount_point/lib/modules" -type f \
    \( -name "${module}.ko" -o -name "${module}.ko.*" \) \
    -print -quit | grep -q . || {
      echo "kernel module is missing: ${module}" >&2
      exit 1
    }
done

if gzip -t "$kernel" >/dev/null 2>&1; then
  gzip -dc "$kernel" > "$kernel_output"
else
  cp "$kernel" "$kernel_output"
fi
cp "$config" "$config_output"
initrd=$(find "$mount_point/boot" -maxdepth 1 -type f -name 'initrd.img-*' | sort | tail -n 1)
[[ -n "$initrd" ]] || { echo 'Ubuntu initramfs was not generated' >&2; exit 1; }
cp "$initrd" "$initrd_output"
sync
unmount_rootfs
set +e
e2fsck -fy "$rootfs_output"
fsck_status=$?
set -e
((fsck_status <= 1)) || {
  echo "rootfs filesystem check failed with status ${fsck_status}" >&2
  exit "$fsck_status"
}
e2fsck -fn "$rootfs_output" >/dev/null
chmod 0644 "$kernel_output" "$rootfs_output" "$config_output" "$initrd_output"
printf 'kernel=%s\nrootfs=%s\nconfig=%s\ninitrd=%s\n' \
  "$kernel_output" "$rootfs_output" "$config_output" "$initrd_output"
REMOTE_BUILDER

mkdir -p "$output_dir"
linux_output_dir="/mnt/mac${output_dir}"
orbctl run -m "$builder" mkdir -p "$linux_output_dir"
orbctl run -m "$builder" cp "$remote_kernel" "$linux_output_dir/kernel"
orbctl run -m "$builder" cp "$remote_initrd" "$linux_output_dir/initrd"
orbctl run -m "$builder" cp "$remote_rootfs" "$linux_output_dir/rootfs"
orbctl run -m "$builder" cp "$remote_config" "$linux_output_dir/kernel.config"
python3 "$repo_root/scripts/normalize-apple-kernel.py" \
  "$output_dir/kernel" "$output_dir/kernel"
cp "$helper_output" "$output_dir/helper"
chmod 755 "$output_dir/helper" "$output_dir/guest"

sha256() {
  shasum -a 256 "$1" | awk '{print $1}'
}

cat > "$output_dir/env" <<EOF
export ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR=$(printf '%q' "$output_dir/helper")
export ODESSUS_APPLE_VIRTUALIZATION_KERNEL=$(printf '%q' "$output_dir/kernel")
export ODESSUS_APPLE_VIRTUALIZATION_ROOTFS=$(printf '%q' "$output_dir/rootfs")
EOF

python3 - "$output_dir/manifest.json" \
  "$builder" "$ubuntu_release" "$rootfs_size" \
  "$output_dir/helper" "$output_dir/guest" "$output_dir/kernel" \
  "$output_dir/initrd" "$output_dir/rootfs" "$output_dir/kernel.config" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

manifest_path, builder, release, rootfs_size, *paths = sys.argv[1:]
keys = ("helper", "guest", "kernel", "initrd", "rootfs", "kernel_config")

def digest(path: str) -> str:
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return "sha256:" + value.hexdigest()

manifest = {
    "runtime": "orbstack",
    "builder": builder,
    "ubuntu_release": release,
    "rootfs_size": rootfs_size,
    "assets": {
        key: {"path": path, "sha256": digest(path)}
        for key, path in zip(keys, paths)
    },
}
Path(manifest_path).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY

cat > "$output_dir/doctor.json" <<'EOF'
{}
EOF
# The environment file is explicit and local; doctor never starts a VM.
set -a
. "$output_dir/env"
set +a
uv run odessus virtualization doctor --json | tee "$output_dir/doctor.json"

if [[ "$integration" == true ]]; then
  ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1 \
    "$repo_root/scripts/verify-apple-virtualization-helper.sh"
fi

printf 'assets written to %s\n' "$output_dir"
printf 'source %s/env before running Odessus\n' "$output_dir"
