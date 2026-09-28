FROM node:24-trixie

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    VULNHARNESS_TMUX_SESSION=vulnharness \
    WORKSPACE_ROOT=/workspace \
    LAUNCHER_ENTRY=/opt/vulnharness/launcher/launch.sh

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        containerd \
        curl \
        docker-buildx \
        docker-cli \
        docker-compose \
        docker.io \
        git \
        golang-go \
        iproute2 \
        iptables \
        jq \
        kmod \
        less \
        openjdk-21-jdk \
        openssh-client \
        php-cli \
        procps \
        python3 \
        ripgrep \
        fd-find \
        tmux \
        uidmap \
        unzip \
        vim \
        wget \
        zip \
        unrar-free \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
RUN mkdir -p \
        /opt/vulnharness/launcher \
        /root/.pi/agent/skills \
        /root/.pi/agent \
        /workspace/.pi/npm \
        /workspace/.pi/reminders \
        /workspace/artifacts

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
    # && pi install -l npm:pi-system-reminders \
    && pi install --approve -l npm:pi-web-access@0.29.0 \
    && npm cache clean --force
RUN printf '%s\n' \
    '{}' \
    > /root/.pi/agent/settings.json \
    && printf '%s\n' \
    '{' \
    '  "workflow": "none"' \
    '}' \
    > /root/.pi/web-search.json

COPY launcher/launch.sh /opt/vulnharness/launcher/launch.sh
COPY launcher/task-templates/ /opt/vulnharness/launcher/task-templates/
COPY docker/tmux.conf /root/.tmux.conf
COPY image-workspace/ /workspace/

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh /opt/vulnharness/launcher/launch.sh

ENTRYPOINT ["/entrypoint.sh"]
