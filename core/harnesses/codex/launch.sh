#!/usr/bin/env bash
# Codex adapter. File mounts, skills, and session links come from harness.json.
set -euo pipefail

WORKSPACE_ROOT="${WORKSPACE_ROOT:-/workspace}"
VULNHARNESS_TMUX_SESSION="${VULNHARNESS_TMUX_SESSION:-vulnharness}"
VULNHARNESS_RUNTIME_DIR="${VULNHARNESS_RUNTIME_DIR:-/tmp/vulnharness-launch}"
export CODEX_HOME="${CODEX_HOME:-/root/.codex}"

task=""
if [ -n "${VULNHARNESS_PROMPT_FILE:-}" ] && [ -f "$VULNHARNESS_PROMPT_FILE" ]; then
    task="$(cat "$VULNHARNESS_PROMPT_FILE")"
fi

trajectory_dir="/var/lib/vulnharness/trajectory"
resume_marker="${trajectory_dir}/.vulnharness-initial-prompt-started"
resume_existing=0
if [ -e "$resume_marker" ]; then
    resume_existing=1
    task=""
fi

mkdir -p "$CODEX_HOME" "$VULNHARNESS_RUNTIME_DIR"
if [ -z "${OPENAI_API_KEY:-}" ] && [ -f "$CODEX_HOME/auth.json" ]; then
    OPENAI_API_KEY="$(python3 -c 'import json; print(json.load(open("/root/.codex/auth.json")).get("OPENAI_API_KEY") or "")')"
    export OPENAI_API_KEY
fi
if [ ! -e "$CODEX_HOME/state/session_index.jsonl" ]; then
    : > "$CODEX_HOME/state/session_index.jsonl"
fi
ln -sfn "$CODEX_HOME/state/session_index.jsonl" "$CODEX_HOME/session_index.jsonl"

toml_string() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf '"%s"' "$value"
}

args=(codex --dangerously-bypass-approvals-and-sandbox -C "$WORKSPACE_ROOT")
if [ -n "${VULNHARNESS_MODEL:-}" ]; then
    codex_model="$(python3 /opt/vulnharness/codex_model.py \
        "$VULNHARNESS_MODEL" "$CODEX_HOME/config.toml")"
    args+=(-m "$codex_model")
fi
if [ -n "${VULNHARNESS_EFFORT:-}" ]; then
    args+=(-c "model_reasoning_effort=$(toml_string "$VULNHARNESS_EFFORT")")
fi

command_file="$VULNHARNESS_RUNTIME_DIR/command.sh"
if [ "$resume_existing" -eq 1 ]; then
    {
        printf '#!/usr/bin/env bash\nset -euo pipefail\nexport CODEX_HOME=%q\ncd %q\nexec' \
            "$CODEX_HOME" "$WORKSPACE_ROOT"
        for arg in "${args[@]}"; do
            printf ' %q' "$arg"
        done
        printf ' resume --last\n'
    } > "$command_file"
elif [ -n "$task" ]; then
    prompt_file="$VULNHARNESS_RUNTIME_DIR/initial-prompt.md"
    printf '%s\n' "$task" > "$prompt_file"
    {
        printf '#!/usr/bin/env bash\nset -euo pipefail\nexport CODEX_HOME=%q\nexport OPENAI_API_KEY=%q\ncd %q\nexec %q exec --skip-git-repo-check' \
            "$CODEX_HOME" "${OPENAI_API_KEY:-}" "$WORKSPACE_ROOT" "${args[0]}"
        for arg in "${args[@]:1}"; do
            printf ' %q' "$arg"
        done
        printf ' < %q\n' "$prompt_file"
    } > "$command_file"
else
    {
        printf '#!/usr/bin/env bash\nset -euo pipefail\nexport CODEX_HOME=%q\ncd %q\nexec' \
            "$CODEX_HOME" "$WORKSPACE_ROOT"
        for arg in "${args[@]}"; do
            printf ' %q' "$arg"
        done
        printf '\n'
    } > "$command_file"
fi
chmod +x "$command_file"

mkdir -p "$trajectory_dir"
: > "$resume_marker"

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

if ! command -v tmux >/dev/null 2>&1 || ! command -v codex >/dev/null 2>&1; then
    echo "tmux and codex are required" >&2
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
echo "[vulnharness] continue in this session: codex resume --last"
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
            "export CODEX_HOME='$CODEX_HOME'; cd '$WORKSPACE_ROOT'; codex resume --last || exec bash"
    fi
    sleep 2
done
