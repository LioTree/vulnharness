ARG BASE_IMAGE=vulnharness-base:0.2.0
FROM ${BASE_IMAGE}

ARG GROK_VERSION=1.0.92
ARG GROK_SHA256=add4d201dbf2c0bd6077a36feb55a76939de30bae48dbb06f16b2307d38ceacb
ENV GROK_DISABLE_AUTOUPDATER=1
RUN curl -fL --retry 3 "https://x.ai/cli/grok-${GROK_VERSION}-linux-x86_64" -o /usr/local/bin/grok \
    && echo "${GROK_SHA256}  /usr/local/bin/grok" | sha256sum -c - \
    && chmod 0755 /usr/local/bin/grok \
    && grok --version | grep -F "${GROK_VERSION}"

COPY images/runtime /opt/vulnharness/runtime
COPY images/grok/driver.py /opt/vulnharness/driver.py
RUN chmod 0755 /opt/vulnharness/runtime/vulnharness-entry
