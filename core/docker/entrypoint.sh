#!/bin/sh
set -eu

WORKSPACE_ROOT=${WORKSPACE_ROOT:-/workspace}
LAUNCHER_ENTRY=${LAUNCHER_ENTRY:-/opt/vulnharness/launcher/launch.sh}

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

# Point pi's default session/team/task dirs at the current artifacts run.
# Do not bind all of $HOME (auth.json, .npm, .ssh). Do not add extra compose volumes.
bind_pi_traces() {
    artifacts="${WORKSPACE_ROOT}/artifacts"
    if ! mkdir -p "$artifacts" 2>/dev/null; then
        echo "warning: cannot create $artifacts; pi traces stay in-container" >&2
        return 0
    fi

    bind_one() {
        name="$1"
        dest="$2"
        src="${artifacts}/${name}"
        if ! mkdir -p "$src" "$(dirname "$dest")" 2>/dev/null; then
            echo "warning: cannot prepare $name bind ($src -> $dest)" >&2
            return 0
        fi
        if [ -L "$dest" ]; then
            rm -f "$dest"
        elif [ -d "$dest" ]; then
            if [ -n "$(ls -A "$dest" 2>/dev/null || true)" ]; then
                cp -a "$dest"/. "$src"/ 2>/dev/null || true
            fi
            rm -rf "$dest"
        elif [ -e "$dest" ]; then
            echo "warning: $dest exists and is not a directory; skip $name bind" >&2
            return 0
        fi
        ln -s "$src" "$dest"
        echo "pi state: $dest -> $src"
    }

    bind_one pi-sessions /root/.pi/agent/sessions
    bind_one pi-teams /root/.pi/teams
    bind_one pi-tasks /root/.pi/tasks
}

if [ "${START_DOCKERD:-1}" = "1" ]; then
    start_dockerd
fi

if [ "${BIND_PI_TRACES:-1}" = "1" ]; then
    bind_pi_traces
fi

if [ "$#" -gt 0 ]; then
    case "$1" in
        --task|--task=*|--target|--target=*|--interactive|--dry-run|-h|--help)
            exec "$LAUNCHER_ENTRY" "$@"
            ;;
        *)
            exec "$@"
            ;;
    esac
fi

exec "$LAUNCHER_ENTRY"
