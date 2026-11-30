FROM ubuntu:24.04

ARG NODE_VERSION=24.11.1

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    TERM=xterm-256color \
    PYTHONPATH=/opt/vulnharness

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git tini procps iproute2 iptables \
        openssh-client jq ripgrep file unzip xz-utils zstd python3 python3-venv \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin \
    && rm -rf /var/lib/apt/lists/*

RUN arch=$(dpkg --print-architecture) \
    && case "$arch" in amd64) node_arch=x64 ;; arm64) node_arch=arm64 ;; *) echo "unsupported architecture: $arch" >&2; exit 1 ;; esac \
    && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${node_arch}.tar.xz" -o /tmp/node.tar.xz \
    && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 \
    && rm /tmp/node.tar.xz

RUN mkdir -p /workspace/artifacts /workspace/target /opt/vulnharness

COPY images/runtime /opt/vulnharness/runtime
COPY images/base/docker /usr/local/bin/docker
RUN chmod 0755 /usr/local/bin/docker /opt/vulnharness/runtime/vulnharness-entry \
    && ln -sf /opt/vulnharness/runtime/vulnharness-entry /usr/local/bin/vulnharness-entry

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/vulnharness-entry"]
