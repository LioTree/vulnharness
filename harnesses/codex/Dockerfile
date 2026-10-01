# Install pinned Codex and codex-acp. Do not overwrite recorded image tags.
ARG BASE_IMAGE=vulnharness-base
FROM ${BASE_IMAGE}
ARG CODEX_VERSION=0.145.0
ARG CODEX_ACP_VERSION=1.1.9
ARG CODEX_ACP_SHA256=69bf9e55664300cd0618da8a4eddcce275c2f76cf6d24b03f5d625d659cf85d9
ENV CODEX_ACP_VERSION=$CODEX_ACP_VERSION CODEX_ACP_SHA256=$CODEX_ACP_SHA256
ARG NPM_REGISTRY=https://registry.npmjs.org/
RUN npm config set registry "$NPM_REGISTRY" \
    && npm install -g --ignore-scripts --no-audit --fund=false "@openai/codex@${CODEX_VERSION}" \
    && python3 -c 'import hashlib, os, pathlib, urllib.request; version=os.environ["CODEX_ACP_VERSION"]; expected=os.environ["CODEX_ACP_SHA256"]; url=f"https://registry.npmjs.org/@agentclientprotocol/codex-acp/-/codex-acp-{version}.tgz"; raw=urllib.request.urlopen(url, timeout=60).read(); assert hashlib.sha256(raw).hexdigest()==expected, "codex-acp tarball changed"; pathlib.Path("/tmp/codex-acp.tgz").write_bytes(raw)' \
    && npm install -g --ignore-scripts --no-audit --fund=false /tmp/codex-acp.tgz \
    && npm install -g --ignore-scripts --no-audit --fund=false "@openai/codex@${CODEX_VERSION}" \
    && rm -f /tmp/codex-acp.tgz \
    && codex --version | grep -F "${CODEX_VERSION}" \
    && codex-acp --version | grep -F "${CODEX_ACP_VERSION}" \
    && npm cache clean --force
# The native subagent model picker checks Codex's model catalog, not just
# agents.default_subagent_model. Pin the catalog template to this CLI release;
# the adapter replaces its slugs with only the declared experiment models.
RUN python3 -c 'import hashlib, pathlib, urllib.request; url="https://raw.githubusercontent.com/openai/codex/rust-v0.145.0/codex-rs/models-manager/models.json"; raw=urllib.request.urlopen(url,timeout=30).read(); expected="497d7653bb22358baa29ebd4a70be55ce990b73a64896848a59179485b37db9d"; assert hashlib.sha256(raw).hexdigest()==expected, "Codex catalog changed"; pathlib.Path("/opt/vulnharness/codex-upstream-models.json").write_bytes(raw)'
ENV PYTHONPATH=/opt/vulnharness
COPY cli /opt/vulnharness/cli
COPY harnesses/launch.sh /opt/vulnharness/launch.sh
COPY harnesses/codex/harness.json /opt/vulnharness/harness.json
COPY base/apply_contract.py /opt/vulnharness/apply_contract.py
RUN chmod +x /opt/vulnharness/launch.sh
