#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
output=${ODESSUS_GUEST_OUTPUT:-"$repo_root/dist/odessus-guest"}
if [[ "$output" != /* ]]; then
  output="$repo_root/$output"
fi

command -v go >/dev/null 2>&1 || {
  printf 'Go is required to build the Linux arm64 guest agent\n' >&2
  exit 1
}
mkdir -p "$(dirname "$output")"
(
  cd "$repo_root/runtimes/guest-agent"
  GOOS=linux GOARCH=arm64 CGO_ENABLED=0 \
    go build -trimpath -ldflags='-s -w' -o "$output" .
)
if [[ ! -x "$output" ]]; then
  printf 'guest agent binary is missing: %s\n' "$output" >&2
  exit 1
fi
printf '%s\n' "$output"
