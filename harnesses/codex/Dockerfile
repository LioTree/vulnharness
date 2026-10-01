FROM vulnharness-base

ARG CODEX_VERSION=0.144.1
ARG NPM_REGISTRY=https://registry.npmjs.org/
RUN npm config set registry "$NPM_REGISTRY" \
    && npm install -g --ignore-scripts --no-audit --fund=false "@openai/codex@${CODEX_VERSION}" \
    && npm cache clean --force

COPY launch.sh /opt/vulnharness/launch.sh
COPY harness.json /opt/vulnharness/harness.json
COPY model.py /opt/vulnharness/codex_model.py
RUN chmod +x /opt/vulnharness/launch.sh /opt/vulnharness/codex_model.py
