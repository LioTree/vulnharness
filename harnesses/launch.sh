#!/bin/sh
# Compile native config inside this run, then wait for the host ACP client.
set -eu

export PYTHONPATH=/opt/vulnharness
python3 -m cli.adapters.compile_entry
mkdir -p /var/lib/vulnharness/trajectory
touch /var/lib/vulnharness/trajectory/.vulnharness-v2-ready
echo "ACP ready; client connects with docker exec"

while true; do
    sleep 3600
done
