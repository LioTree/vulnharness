FROM vulnharness-base

ARG OPENCODE_VERSION=1.18.32
ARG NPM_REGISTRY=https://registry.npmjs.org/
RUN npm config set registry "$NPM_REGISTRY" \
    && npm install -g --allow-scripts=opencode-ai --no-audit --fund=false "opencode-ai@${OPENCODE_VERSION}" \
    && npm cache clean --force

COPY launch.sh /opt/vulnharness/launch.sh
COPY harness.json /opt/vulnharness/harness.json
RUN chmod +x /opt/vulnharness/launch.sh
