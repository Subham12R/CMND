#!/usr/bin/env bash
set -euo pipefail

: "${ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR:?set ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR}"
: "${ODESSUS_APPLE_VIRTUALIZATION_KERNEL:?set ODESSUS_APPLE_VIRTUALIZATION_KERNEL}"
: "${ODESSUS_APPLE_VIRTUALIZATION_ROOTFS:?set ODESSUS_APPLE_VIRTUALIZATION_ROOTFS}"

for path in \
  "$ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR" \
  "$ODESSUS_APPLE_VIRTUALIZATION_KERNEL" \
  "$ODESSUS_APPLE_VIRTUALIZATION_ROOTFS"; do
  [[ "$path" == /* ]] || {
    printf 'Apple Virtualization asset path must be absolute: %s\n' "$path" >&2
    exit 1
  }
done

codesign -d --entitlements - "$ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR" 2>&1 \
  | grep -q 'com.apple.security.virtualization'
codesign --verify --verbose=2 "$ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR"

ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1 \
  uv run --with pytest python -m pytest \
    tests/integration/test_apple_virtualization_integration.py -q
