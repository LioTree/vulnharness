FROM ubuntu:24.04

ARG NODE_VERSION=24.11.1
ARG ZMX_VERSION=1.0.2

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    TERM=xterm-256color \
    PYTHONPATH=/opt/vulnharness \
    ZMX_DIR=/run/vulnharness/zmx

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

RUN arch=$(dpkg --print-architecture) \
    && case "$arch" in \
        amd64) zmx_arch=x86_64; zmx_sha256=2b749b04da1f09a60d08b296b0cb530408f45673bd1e26d6c004b7d96d36f4dd ;; \
        arm64) zmx_arch=aarch64; zmx_sha256=630c47a1ff93112df5a323e4cee8bfe9abaec0d16501f7f160c33093b914ee7c ;; \
        *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/neurosnap/zmx/releases/download/v${ZMX_VERSION}/zmx-${ZMX_VERSION}-linux-${zmx_arch}.tar.gz" -o /tmp/zmx.tar.gz \
    && echo "${zmx_sha256}  /tmp/zmx.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/zmx.tar.gz -C /usr/local/bin zmx \
    && rm /tmp/zmx.tar.gz \
    && chmod 0755 /usr/local/bin/zmx \
    && zmx version | grep -F "${ZMX_VERSION}"

RUN mkdir -p /workspace/artifacts /workspace/target /opt/vulnharness

COPY images/runtime /opt/vulnharness/runtime
COPY images/base/docker /usr/local/bin/docker
RUN chmod 0755 /usr/local/bin/docker /opt/vulnharness/runtime/vulnharness-entry \
    && ln -sf /opt/vulnharness/runtime/vulnharness-entry /usr/local/bin/vulnharness-entry

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/vulnharness-entry"]
