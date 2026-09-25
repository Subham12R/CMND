# Apple Virtualization.framework assets

Odessus does not download or select a kernel, Linux rootfs, or guest binary.
The operator supplies local ARM64 assets and configures their absolute paths:

```bash
export ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR=/absolute/path/to/odessus-apple-vm
export ODESSUS_APPLE_VIRTUALIZATION_KERNEL=/absolute/path/to/Image
export ODESSUS_APPLE_VIRTUALIZATION_ROOTFS=/absolute/path/to/rootfs.ext4
```

The rootfs image must:

- boot an ARM64 Linux kernel as `/dev/vda`;
- include the virtio-fs and virtio-vsock drivers;
- mount the `workspace` virtio-fs tag at `/workspace`; and
- start `/usr/local/bin/odessus-guest --port 1024` before it reports readiness.

Install the guest agent into the rootfs using the image's normal provisioning
process. For a systemd-based image, the service is equivalent to:

```ini
[Unit]
Description=Odessus guest command agent
After=local-fs.target

[Service]
ExecStart=/usr/local/bin/odessus-guest --port 1024
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
```

Build the dependency-free Linux arm64 agent from the repository:

```bash
scripts/build-apple-guest-agent.sh
```

Copy the resulting `dist/odessus-guest` into the rootfs as
`/usr/local/bin/odessus-guest` and enable the service. The helper itself is
built and signed locally:

```bash
scripts/build-apple-virtualization-helper.sh
```

## Reproducible Ubuntu ARM64 assets

On an Apple Silicon Mac, the repository can build a complete local asset set
with OrbStack's ARM64 Ubuntu machine. It does not change the global Docker
context:

```bash
scripts/build-apple-assets.sh --auto-start-orbstack --force --integration
source dist/apple-virtualization/env
```

The builder creates the guest agent, signed helper, Ubuntu rootfs, initrd, and
kernel configuration. It decompresses Ubuntu's kernel and normalizes its
EFI/PE wrapper into a raw uncompressed ARM64 `Image` for
`VZLinuxBootLoader`; the generated `manifest.json` records SHA-256 digests.
The helper loads the sibling `initrd` and boots the rootfs with virtio-vsock
and virtio-fs modules. `--integration` is opt-in and runs the real VM lifecycle
check; omit it when only generating assets.

Verify readiness without starting a VM:

```bash
uv run odessus virtualization doctor --json
```

Framework presence without an entitled helper, kernel, rootfs, or guest agent
is unavailable. Odessus does not fall back to Docker, trusted host, SSH, or a
remote/cloud VM when the Apple backend is selected.
