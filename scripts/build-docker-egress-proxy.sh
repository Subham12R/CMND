#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
output="${ODESSUS_DOCKER_EGRESS_PROXY_OUTPUT:-${repo_root}/dist/odessus-egress-proxy}"

if [[ "$output" != /* ]]; then
  output="${repo_root}/${output}"
fi

if ! command -v go >/dev/null 2>&1; then
  echo "Go is required to build the Docker egress proxy" >&2
  exit 2
fi

mkdir -p "$(dirname "$output")"
(
  cd "${repo_root}/runtimes/egress-proxy"
  GOTOOLCHAIN=local GOOS=linux GOARCH=arm64 CGO_ENABLED=0 \
    go build -trimpath -ldflags='-s -w' -o "$output" .
)
chmod 755 "$output"
printf 'built %s\n' "$output"
