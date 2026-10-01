#!/bin/sh
# Build the current V2 tags from pinned upstream CLIs on vulnharness-base.
# Historical tags are not rebuilt or retagged by this script:
#   vulnharness-pi:0.85.1, vulnharness-pi:0.85.1-v2, vulnharness-pi:0.85.1-v2-r1
#   vulnharness-codex:0.144.1, vulnharness-codex:0.145.0-v2, vulnharness-codex:0.145.0-acp1.1.9
#   vulnharness-opencode:1.18.32, vulnharness-opencode:1.18.32-v2
# The older Dockerfiles remain for those tags. New manifests use launch-v2.sh.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
cd "$root"
docker build -t "${VULNHARNESS_PI_V2_TAG:-vulnharness-pi:0.85.1-v2-r2}" \
    -f harnesses/pi/Dockerfile.v2-source .
docker build -t "${VULNHARNESS_CODEX_ACP_TAG:-vulnharness-codex:0.145.0-acp1.1.9-r2}" \
    -f harnesses/codex/Dockerfile.acp .
docker build -t "${VULNHARNESS_OPENCODE_V2_TAG:-vulnharness-opencode:1.18.32-v2-r1}" \
    -f harnesses/opencode/Dockerfile.v2-source .
