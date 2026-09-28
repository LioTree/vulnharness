#!/bin/sh
# Build the base image, then each harness image.
set -eu

root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
base_tag=${VULNHARNESS_BASE_TAG:-vulnharness-base}

docker build -t "$base_tag" -f "$root/base/Dockerfile" "$root/base"
docker build -t "${VULNHARNESS_PI_TAG:-vulnharness-pi:0.85.1}" \
    -f "$root/harnesses/pi/Dockerfile" "$root/harnesses/pi"
docker build -t "${VULNHARNESS_CODEX_TAG:-vulnharness-codex:0.144.1}" \
    -f "$root/harnesses/codex/Dockerfile" "$root/harnesses/codex"
docker build -t "${VULNHARNESS_OPENCODE_TAG:-vulnharness-opencode:1.18.32}" \
    -f "$root/harnesses/opencode/Dockerfile" "$root/harnesses/opencode"
