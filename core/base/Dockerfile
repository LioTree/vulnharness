FROM node:24-trixie

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    VULNHARNESS_TMUX_SESSION=vulnharness \
    WORKSPACE_ROOT=/workspace \
    LAUNCHER_ENTRY=/opt/vulnharness/launch.sh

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
        /opt/vulnharness \
        /root/.agents/skills \
        /var/lib/vulnharness/trajectory \
        /workspace/artifacts

COPY entrypoint.sh /entrypoint.sh
COPY apply_contract.py /opt/vulnharness/apply_contract.py
COPY tmux.conf /root/.tmux.conf
RUN chmod +x /entrypoint.sh /opt/vulnharness/apply_contract.py

ENTRYPOINT ["/entrypoint.sh"]
