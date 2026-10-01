#!/bin/sh
# v2 entrypoint. Compile native config inside this run, then wait for the host ACP client.
set -eu

export PYTHONPATH=/opt/vulnharness
python3 -m cli.adapters.compile_entry
mkdir -p /var/lib/vulnharness/trajectory
touch /var/lib/vulnharness/trajectory/.vulnharness-v2-ready
echo "v2 ready; ACP client connects with docker exec"

writeback() {
    python3 -m cli.credentials_writeback || true
}
trap writeback EXIT INT TERM

while true; do
    sleep 3600
done
