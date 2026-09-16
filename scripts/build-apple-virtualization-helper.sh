#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
package_root="$repo_root/apple-virtualization-helper"
entitlements="$package_root/Resources/odessus-virtualization.entitlements"

swift_bin=$(xcrun --find swift)
codesign_bin=$(xcrun --find codesign)
if [[ ! -f "$entitlements" ]]; then
  printf 'missing entitlement file: %s\n' "$entitlements" >&2
  exit 1
fi

"$swift_bin" build \
  --package-path "$package_root" \
  --configuration release \
  --product odessus-apple-vm
bin_dir=$("$swift_bin" build \
  --package-path "$package_root" \
  --configuration release \
  --show-bin-path)
binary="$bin_dir/odessus-apple-vm"
if [[ ! -x "$binary" ]]; then
  printf 'release helper binary is missing: %s\n' "$binary" >&2
  exit 1
fi

"$codesign_bin" \
  --force \
  --sign "${CODE_SIGN_IDENTITY:--}" \
  --entitlements "$entitlements" \
  "$binary"
"$codesign_bin" --verify --verbose=2 "$binary"
printf '%s\n' "$binary"
