# Install the pinned Pi CLI on vulnharness-base. Do not overwrite recorded tags.
ARG BASE_IMAGE=vulnharness-base
FROM ${BASE_IMAGE}
ENV VULNHARNESS_TASK_TEMPLATES=/opt/vulnharness/task-templates
RUN mkdir -p /root/.pi/agent /opt/vulnharness
ARG NPM_REGISTRY=https://registry.npmjs.org/
RUN npm config set registry "$NPM_REGISTRY" \
    && npm config set fetch-retries 5 \
    && npm config set fetch-retry-mintimeout 20000 \
    && npm config set fetch-retry-maxtimeout 120000 \
    && npm config set fetch-timeout 300000 \
    && npm config set audit false \
    && npm config set fund false \
    && npm install -g --ignore-scripts --no-audit --fund=false @earendil-works/pi-coding-agent@0.85.1 \
    && GIT_TERMINAL_PROMPT=0 pi install --approve -l https://github.com/LioTree/pi-teams@vulnharness \
    && pi install --approve -l npm:pi-web-access@0.29.0 \
    && npm cache clean --force
COPY harnesses/pi/settings.json /root/.pi/agent/settings.json
COPY harnesses/pi/web-search.json /root/.pi/web-search.json
COPY harnesses/pi/task-templates/ /opt/vulnharness/task-templates/
COPY harnesses/pi/image-workspace/ /workspace/
ENV PYTHONPATH=/opt/vulnharness
COPY cli /opt/vulnharness/cli
COPY harnesses/launch.sh /opt/vulnharness/launch.sh
COPY harnesses/pi/harness.json /opt/vulnharness/harness.json
COPY base/apply_contract.py /opt/vulnharness/apply_contract.py
COPY harnesses/pi/pi-mcp-extension.mjs /opt/vulnharness/pi-mcp-extension.mjs
RUN chmod +x /opt/vulnharness/launch.sh && pi --version | grep -F 0.85.1
