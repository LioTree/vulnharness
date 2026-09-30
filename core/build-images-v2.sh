#!/bin/sh
# Build v2 harness tags from the already pinned CLI images. Does not retag v1.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
cd "$root"
docker build -t "${VULNHARNESS_PI_V2_TAG:-vulnharness-pi:0.85.1-v2}" \
    -f harnesses/pi/Dockerfile.v2 .
docker build -t "${VULNHARNESS_CODEX_V2_TAG:-vulnharness-codex:0.145.0-v2}" \
    -f harnesses/codex/Dockerfile.v2 .
# acp1.1.9 is the retained fa6dbe0 image. Do not retag it; glue changes build r1.
docker build -t "${VULNHARNESS_CODEX_ACP_TAG:-vulnharness-codex:0.145.0-acp1.1.9-r1}" \
    -f harnesses/codex/Dockerfile.acp .
docker build -t "${VULNHARNESS_OPENCODE_V2_TAG:-vulnharness-opencode:1.18.32-v2}" \
    -f harnesses/opencode/Dockerfile.v2 .
