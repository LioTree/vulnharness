FROM vulnharness-base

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

# models.json and web-search.json come from the host profile at start.
# settings.json here only holds harness defaults; model and effort come from env.
COPY settings.json /root/.pi/agent/settings.json
COPY web-search.json /root/.pi/web-search.json
COPY launch.sh /opt/vulnharness/launch.sh
COPY harness.json /opt/vulnharness/harness.json
COPY task-templates/ /opt/vulnharness/task-templates/
COPY image-workspace/ /workspace/
RUN chmod +x /opt/vulnharness/launch.sh
