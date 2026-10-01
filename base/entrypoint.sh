#!/bin/sh
set -eu

LAUNCHER_ENTRY=${LAUNCHER_ENTRY:-/opt/vulnharness/launch.sh}

start_dockerd() {
    mkdir -p /var/run /var/lib/docker

    if [ -S /var/run/docker.sock ]; then
        return 0
    fi

    dockerd ${DOCKERD_ARGS:-} >/var/log/dockerd.log 2>&1 &

    i=0
    while [ "$i" -lt 60 ]; do
        if docker info >/dev/null 2>&1; then
            return 0
        fi
        i=$((i + 1))
        sleep 1
    done

    echo "dockerd failed to start; see /var/log/dockerd.log" >&2
    return 1
}

if [ "${START_DOCKERD:-1}" = "1" ]; then
    start_dockerd
fi

if [ -f /opt/vulnharness/harness.json ]; then
    python3 /opt/vulnharness/apply_contract.py
fi

if [ "$#" -gt 0 ]; then
    case "$1" in
        -*)
            exec "$LAUNCHER_ENTRY" "$@"
            ;;
        *)
            exec "$@"
            ;;
    esac
fi

if [ ! -x "$LAUNCHER_ENTRY" ]; then
    echo "not a vulnharness harness image: missing $LAUNCHER_ENTRY" >&2
    exit 1
fi

exec "$LAUNCHER_ENTRY"
