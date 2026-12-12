ARG BASE_IMAGE=vulnharness-base:0.2.0
FROM ${BASE_IMAGE}

ARG OPENCODE_VERSION
ENV OPENCODE_DISABLE_AUTOUPDATE=1
RUN test -n "${OPENCODE_VERSION}" -a "${OPENCODE_VERSION}" != "latest" \
    || { echo "OPENCODE_VERSION build-arg is required and cannot be 'latest' (e.g. --build-arg OPENCODE_VERSION=2.2.7)" >&2; exit 1; } \
    && npm install -g @opencode/cli@${OPENCODE_VERSION} \
    && opencode --version | grep -F "${OPENCODE_VERSION}"

COPY images/runtime /opt/vulnharness/runtime
COPY images/opencode/driver.py /opt/vulnharness/driver.py
RUN chmod 0755 /opt/vulnharness/runtime/vulnharness-entry
