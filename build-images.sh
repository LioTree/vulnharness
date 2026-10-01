#!/bin/sh
# Build pinned harnesses on vulnharness-base. Recorded image tags are immutable:
# choose an unused VULNHARNESS_*_TAG when changing the recipe.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
cd "$root"
base_tag=${VULNHARNESS_BASE_TAG:-vulnharness-base}
pi_tag=${VULNHARNESS_PI_TAG:-vulnharness-pi:0.85.1-v2-r2}
codex_tag=${VULNHARNESS_CODEX_TAG:-vulnharness-codex:0.145.0-acp1.1.9-r2}
opencode_tag=${VULNHARNESS_OPENCODE_TAG:-vulnharness-opencode:1.18.32-v2-r1}
for tag in "$pi_tag" "$codex_tag" "$opencode_tag"; do
    if docker image inspect "$tag" >/dev/null 2>&1; then
        echo "error: image tag already exists: $tag; select an unused VULNHARNESS_*_TAG" >&2
        exit 1
    fi
done
docker build -t "$base_tag" -f base/Dockerfile base
docker build --build-arg "BASE_IMAGE=$base_tag" -t "$pi_tag" \
    -f harnesses/pi/Dockerfile .
docker build --build-arg "BASE_IMAGE=$base_tag" -t "$codex_tag" \
    -f harnesses/codex/Dockerfile .
docker build --build-arg "BASE_IMAGE=$base_tag" -t "$opencode_tag" \
    -f harnesses/opencode/Dockerfile .
