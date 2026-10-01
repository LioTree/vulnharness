# Install the pinned OpenCode CLI on vulnharness-base. Do not overwrite recorded tags.
ARG BASE_IMAGE=vulnharness-base
FROM ${BASE_IMAGE}
ARG OPENCODE_VERSION=1.18.32
ARG NPM_REGISTRY=https://registry.npmjs.org/
RUN npm config set registry "$NPM_REGISTRY" \
    && npm install -g --allow-scripts=opencode-ai --no-audit --fund=false "opencode-ai@${OPENCODE_VERSION}" \
    && npm cache clean --force \
    && opencode --version | grep -F "${OPENCODE_VERSION}"
ENV PYTHONPATH=/opt/vulnharness
COPY cli /opt/vulnharness/cli
COPY harnesses/launch.sh /opt/vulnharness/launch.sh
COPY harnesses/opencode/harness.json /opt/vulnharness/harness.json
COPY base/apply_contract.py /opt/vulnharness/apply_contract.py
RUN chmod +x /opt/vulnharness/launch.sh
