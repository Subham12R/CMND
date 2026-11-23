# Agent image for the Docker allowlisted-egress proof.
# The container runs read-only with only /tmp writable, so HOME lives there.
# Non-essential traffic (telemetry, update checks) is disabled so the only
# destination the agent needs is the provider API, which is all the egress
# allowlist permits.
FROM node:22-slim
RUN npm install -g @anthropic-ai/claude-code@2.1.328 && npm cache clean --force
ENV HOME=/tmp \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    DISABLE_AUTOUPDATER=1 \
    DISABLE_TELEMETRY=1
USER node
WORKDIR /workspace
