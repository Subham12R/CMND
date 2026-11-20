#!/usr/bin/env bash
# Proof point: a real agent CLI (Claude Code) runs inside the Docker
# allowlisted-egress path. Only api.anthropic.com:443 is reachable, the OAuth
# token is injected from ~/.odessus/secrets.env (never printed), and the
# session's hash-chained evidence is verified at the end.
#
# Prerequisites (all checked by `uv run odessus doctor`):
#   - OrbStack running, `scripts/build-docker-egress-proxy.sh` built
#   - docker build -t odessus-claude-agent:proof docker/claude-agent
#   - CLAUDE_CODE_OAUTH_TOKEN in ~/.odessus/secrets.env (from `claude setup-token`)
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

say() { printf '\n\033[1m▸ %s\033[0m\n' "$*"; }

image_ref="$(uv run odessus docker pin --image odessus-claude-agent:proof --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["image"])')"
sessions="$root/.odessus/sessions"
export ODESSUS_DOCKER_TIMEOUT_SECONDS="${ODESSUS_DOCKER_TIMEOUT_SECONDS:-180}"
export ODESSUS_DOCKER_MEMORY_MB="${ODESSUS_DOCKER_MEMORY_MB:-1536}"

common=(
  --repository docker/claude-agent
  --task docker/claude-agent/task.json
  --exec
  --image "$image_ref"
  --allow-host api.anthropic.com:443
  --egress-proxy-binary "$root/dist/odessus-egress-proxy"
  --sessions-root "$sessions"
)

latest() { ls -td "$sessions"/*/ | head -1; }

say "Policy decision for this task"
uv run odessus decide --repository docker/claude-agent --task docker/claude-agent/task.json --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print(f"backend={d[\"selected_backend\"]}  isolation={d[\"isolation_mode\"]}"); [print("  -", r) for r in d["reasons"]]' || true

say "1. Egress: only the provider is reachable"
uv run odessus run "${common[@]}" --json -- node /workspace/egress-check.js >/dev/null 2>&1 || true
cat "$(latest)stdout.txt"

say "2. Claude Code inside the container, token injected from the secret store"
uv run odessus run "${common[@]}" --secret CLAUDE_CODE_OAUTH_TOKEN --json -- \
  claude --print "Reply with exactly one short sentence confirming you are running inside a container, then stop." \
  >/dev/null 2>&1 || true
session="$(latest)"
echo "agent said:"; sed 's/^/  /' "$session/stdout.txt"
if grep -q "CLAUDE_CODE_OAUTH_TOKEN=" "$session"/*.json "$session/events.jsonl" 2>/dev/null; then
  echo "LEAK: token name/value pair found in evidence" >&2; exit 1
fi
echo "token in evidence: no"

say "3. Evidence: decision, network enforcement, integrity"
python3 - "$session" <<'PY'
import json, sys, pathlib
d = pathlib.Path(sys.argv[1])
decision = json.loads((d / "decision.json").read_text())
print(f"isolation label: {decision['isolation_mode']}  backend: {decision['selected_backend']}")
for line in (d / "events.jsonl").read_text().splitlines():
    e = json.loads(line)
    if e["kind"] == "docker_container_started":
        p = e["payload"]
        print(f"network: {p.get('network')} via {p.get('network_enforcement')}  allowlist: {p.get('allowlist')}")
        print(f"image: {p.get('image_digest')}")
PY
uv run odessus evidence verify "$session"
