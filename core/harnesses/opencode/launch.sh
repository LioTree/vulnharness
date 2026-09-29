#!/usr/bin/env bash
# OpenCode adapter. File mounts, skills, and session links come from harness.json.
set -euo pipefail

WORKSPACE_ROOT="${WORKSPACE_ROOT:-/workspace}"
VULNHARNESS_TMUX_SESSION="${VULNHARNESS_TMUX_SESSION:-vulnharness}"
VULNHARNESS_RUNTIME_DIR="${VULNHARNESS_RUNTIME_DIR:-/tmp/vulnharness-launch}"
export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-/root/.config}"
export XDG_DATA_HOME="${XDG_DATA_HOME:-/root/.local/share}"
export XDG_STATE_HOME="${XDG_STATE_HOME:-/root/.local/state}"
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-/root/.cache}"
export OPENCODE_DISABLE_AUTOUPDATE=1

task=""
if [ -n "${VULNHARNESS_PROMPT_FILE:-}" ] && [ -f "$VULNHARNESS_PROMPT_FILE" ]; then
    task="$(cat "$VULNHARNESS_PROMPT_FILE")"
fi

mkdir -p "$VULNHARNESS_RUNTIME_DIR" "$XDG_CACHE_HOME"

model_args=()
if [ -n "${VULNHARNESS_MODEL:-}" ]; then
    model_args=(--model "$VULNHARNESS_MODEL")
fi
if [ -n "${VULNHARNESS_EFFORT:-}" ]; then
    model_args+=(--variant "$VULNHARNESS_EFFORT")
fi

command_file="$VULNHARNESS_RUNTIME_DIR/command.sh"
{
    printf '#!/usr/bin/env bash\nset -euo pipefail\n'
    printf 'export XDG_CONFIG_HOME=%q\n' "$XDG_CONFIG_HOME"
    printf 'export XDG_DATA_HOME=%q\n' "$XDG_DATA_HOME"
    printf 'export XDG_STATE_HOME=%q\n' "$XDG_STATE_HOME"
    printf 'export XDG_CACHE_HOME=%q\n' "$XDG_CACHE_HOME"
    printf 'export OPENCODE_DISABLE_AUTOUPDATE=1\n'
    printf 'cd %q\n' "$WORKSPACE_ROOT"
    if [ -n "$task" ]; then
        printf 'exec opencode run --pure --auto --dir %q' "$WORKSPACE_ROOT"
        for arg in "${model_args[@]}"; do
            printf ' %q' "$arg"
        done
        printf ' %q\n' "$task"
    else
        printf 'exec opencode --pure --auto'
        for arg in "${model_args[@]}"; do
            printf ' %q' "$arg"
        done
        printf ' %q\n' "$WORKSPACE_ROOT"
    fi
} > "$command_file"
chmod +x "$command_file"

write_back_secrets() {
    local secrets="/run/vulnharness/secrets"
    local spec="/opt/vulnharness/harness.json"
    if [ ! -d "$secrets" ] || [ ! -f "$spec" ]; then
        return 0
    fi
    while IFS="$(printf '\t')" read -r name path; do
        if [ -n "$name" ] && [ -f "$path" ]; then
            cp -a "$path" "$secrets/$name" 2>/dev/null || true
        fi
    done <<EOF
$(jq -r '.files[]? | "\(.name)\t\(.path)"' "$spec" 2>/dev/null || true)
EOF
}

if ! command -v tmux >/dev/null 2>&1 || ! command -v opencode >/dev/null 2>&1; then
    echo "tmux and opencode are required" >&2
    exit 1
fi

stay_file="$VULNHARNESS_RUNTIME_DIR/stay.sh"
cat > "$stay_file" <<EOF
#!/usr/bin/env bash
set +e
bash $(printf '%q' "$command_file")
status=\$?
echo
echo "[vulnharness] first turn exited \$status. This pane keeps the output."
echo "[vulnharness] continue: opencode run --continue"
exec bash
EOF
chmod +x "$stay_file"

if ! tmux has-session -t "$VULNHARNESS_TMUX_SESSION" 2>/dev/null; then
    tmux new-session -d -s "$VULNHARNESS_TMUX_SESSION" -c "$WORKSPACE_ROOT" "$stay_file"
fi

terminate() {
    write_back_secrets
    tmux kill-session -t "$VULNHARNESS_TMUX_SESSION" 2>/dev/null || true
    exit 0
}
trap terminate INT TERM
trap write_back_secrets EXIT

while true; do
    if ! tmux has-session -t "$VULNHARNESS_TMUX_SESSION" 2>/dev/null; then
        tmux new-session -d -s "$VULNHARNESS_TMUX_SESSION" -c "$WORKSPACE_ROOT" \
            "export XDG_CONFIG_HOME='$XDG_CONFIG_HOME' XDG_DATA_HOME='$XDG_DATA_HOME' XDG_STATE_HOME='$XDG_STATE_HOME' XDG_CACHE_HOME='$XDG_CACHE_HOME' OPENCODE_DISABLE_AUTOUPDATE=1; cd '$WORKSPACE_ROOT'; opencode run --continue --pure --auto --dir '$WORKSPACE_ROOT' || exec bash"
    fi
    sleep 2
done
