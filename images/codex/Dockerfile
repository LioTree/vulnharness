ARG BASE_IMAGE=vulnharness-base:0.2.0
FROM ${BASE_IMAGE}

ARG CODEX_VERSION
RUN test -n "${CODEX_VERSION}" -a "${CODEX_VERSION}" != "latest" \
    || { echo "CODEX_VERSION build-arg is required and cannot be 'latest' (e.g. --build-arg CODEX_VERSION=0.170.0)" >&2; exit 1; } \
    && npm install -g @openai/codex@${CODEX_VERSION} \
    && test "$(codex --version)" = "codex-cli ${CODEX_VERSION}"

COPY images/runtime /opt/vulnharness/runtime
COPY images/codex/driver.py /opt/vulnharness/driver.py
RUN chmod 0755 /opt/vulnharness/runtime/vulnharness-entry
