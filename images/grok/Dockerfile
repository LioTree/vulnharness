ARG BASE_IMAGE=vulnharness-base:0.2.0
FROM ${BASE_IMAGE}

ARG GROK_VERSION
ENV GROK_DISABLE_AUTOUPDATER=1
RUN test -n "${GROK_VERSION}" -a "${GROK_VERSION}" != "latest" \
    || { echo "GROK_VERSION build-arg is required and cannot be 'latest' (e.g. --build-arg GROK_VERSION=1.0.106)" >&2; exit 1; } \
    && arch=$(dpkg --print-architecture) \
    && case "$arch" in amd64) grok_arch=x86_64 ;; arm64) grok_arch=aarch64 ;; *) echo "unsupported architecture: $arch" >&2; exit 1 ;; esac \
    && curl -fL --retry 3 "https://x.ai/cli/grok-${GROK_VERSION}-linux-${grok_arch}" -o /usr/local/bin/grok \
    && chmod 0755 /usr/local/bin/grok \
    && grok --version | grep -F "${GROK_VERSION}"

COPY images/runtime /opt/vulnharness/runtime
COPY images/grok/driver.py /opt/vulnharness/driver.py
RUN chmod 0755 /opt/vulnharness/runtime/vulnharness-entry
