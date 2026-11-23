#!/usr/bin/env bash
set -euo pipefail

: "${CMND_APPLE_VIRTUALIZATION_EXECUTOR:?set CMND_APPLE_VIRTUALIZATION_EXECUTOR}"
: "${CMND_APPLE_VIRTUALIZATION_KERNEL:?set CMND_APPLE_VIRTUALIZATION_KERNEL}"
: "${CMND_APPLE_VIRTUALIZATION_ROOTFS:?set CMND_APPLE_VIRTUALIZATION_ROOTFS}"

for path in \
  "$CMND_APPLE_VIRTUALIZATION_EXECUTOR" \
  "$CMND_APPLE_VIRTUALIZATION_KERNEL" \
  "$CMND_APPLE_VIRTUALIZATION_ROOTFS"; do
  [[ "$path" == /* ]] || {
    printf 'Apple Virtualization asset path must be absolute: %s\n' "$path" >&2
    exit 1
  }
done

codesign -d --entitlements - "$CMND_APPLE_VIRTUALIZATION_EXECUTOR" 2>&1 \
  | grep -q 'com.apple.security.virtualization'
codesign --verify --verbose=2 "$CMND_APPLE_VIRTUALIZATION_EXECUTOR"

CMND_APPLE_VIRTUALIZATION_INTEGRATION=1 \
  uv run --with pytest python -m pytest \
    tests/integration/test_apple_virtualization_integration.py -q
