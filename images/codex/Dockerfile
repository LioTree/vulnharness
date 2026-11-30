ARG BASE_IMAGE=vulnharness-base:0.2.0
FROM ${BASE_IMAGE}

ARG CODEX_VERSION=0.170.0
RUN npm install -g @openai/codex@${CODEX_VERSION} \
    && test "$(codex --version)" = "codex-cli ${CODEX_VERSION}"

COPY images/runtime /opt/vulnharness/runtime
COPY images/codex/driver.py /opt/vulnharness/driver.py
RUN chmod 0755 /opt/vulnharness/runtime/vulnharness-entry
