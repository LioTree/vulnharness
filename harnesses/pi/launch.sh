#!/usr/bin/env bash
set -Eeuo pipefail

usage() {
    cat <<'USAGE'
Usage:
  launch.sh [--task <task> | --interactive]

Options:
  --task <task>      Vulnerability target, natural-language task, or
                     composed markers such as {{hunt:logic}}{{search-history:false}}.
  --target <target>  Compatibility alias for --task.
  --interactive      Start Pi with no initial prompt (same as omitting TASK).
  --dry-run          Show prompt and command without starting tmux.
  -h, --help         Show this help.
USAGE
}

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VULNHARNESS_TASK_TEMPLATES="${VULNHARNESS_TASK_TEMPLATES:-${script_dir}/task-templates}"

lookup_tsv() {
    local table="$1"
    local token="$2"
    local value=""

    if [ -f "$table" ]; then
        value="$(awk -F '\t' -v t="$token" '
            $0 ~ /^[[:space:]]*#/ { next }
            NF < 2 { next }
            $1 == t { print $2; exit }
        ' "$table")"
    fi
    printf '%s' "$value"
}

lookup_task_alias() {
    local token="$1"
    local canon

    canon="$(lookup_tsv "${VULNHARNESS_TASK_TEMPLATES}/aliases.tsv" "$token")"
    if [ -n "$canon" ]; then
        printf '%s' "$canon"
    else
        printf '%s' "$token"
    fi
}

trim_fragment_text() {
    local text="$1"
    text="${text#"${text%%[![:space:]]*}"}"
    text="${text%"${text##*[![:space:]]}"}"
    printf '%s' "$text"
}

load_task_fragment() {
    local inner="$1"
    local name arg path text phrase

    inner="${inner#"${inner%%[![:space:]]*}"}"
    inner="${inner%"${inner##*[![:space:]]}"}"
    if [ -z "$inner" ]; then
        echo "Unknown TASK template marker: {{}}" >&2
        return 2
    fi

    inner="${inner/：/:}"
    if [[ "$inner" == *:* ]]; then
        name="${inner%%:*}"
        arg="${inner#*:}"
    else
        name="$inner"
        arg=""
    fi

    name="$(lookup_task_alias "$name")"
    if [ -n "$arg" ]; then
        arg="$(lookup_task_alias "$arg")"
        path="${VULNHARNESS_TASK_TEMPLATES}/${name}.md"
        if [ -f "$path" ]; then
            phrase="$(lookup_tsv "${VULNHARNESS_TASK_TEMPLATES}/${name}-kinds.tsv" "$arg")"
            if [ -z "$phrase" ]; then
                echo "Unknown TASK template marker: {{${inner}}}" >&2
                return 2
            fi
            text="$(<"$path")"
            text="${text//\$1/${phrase}}"
            trim_fragment_text "$text"
            return 0
        fi
        path="${VULNHARNESS_TASK_TEMPLATES}/${name}/${arg}.md"
    else
        path="${VULNHARNESS_TASK_TEMPLATES}/${name}.md"
    fi

    if [ ! -f "$path" ]; then
        echo "Unknown TASK template marker: {{${inner}}}" >&2
        return 2
    fi

    text="$(<"$path")"
    trim_fragment_text "$text"
}

expand_task_templates() {
    local src="$1"
    local result="" rest="$src" prefix inner frag

    while [[ "$rest" == *"{{"* ]]; do
        prefix="${rest%%\{\{*}"
        rest="${rest#*\{\{}"
        if [[ "$rest" != *"}}"* ]]; then
            echo "Unclosed TASK template marker in: $src" >&2
            return 2
        fi
        inner="${rest%%\}\}*}"
        rest="${rest#*\}\}}"
        result+="$prefix"
        frag="$(load_task_fragment "$inner")" || return
        if [ -n "$result" ] && [ -n "$frag" ] && [[ ! "$result" =~ [[:space:]]$ ]] && [[ ! "$frag" =~ ^[[:space:]] ]]; then
            result+=" "
        fi
        result+="$frag"
    done
    result+="$rest"
    printf '%s' "$result"
}

WORKSPACE_ROOT="${WORKSPACE_ROOT:-/workspace}"
VULNHARNESS_TMUX_SESSION="${VULNHARNESS_TMUX_SESSION:-vulnharness}"
VULNHARNESS_LEADER_NAME="${VULNHARNESS_LEADER_NAME:-vulnharness}"
VULNHARNESS_RUNTIME_DIR="${VULNHARNESS_RUNTIME_DIR:-/tmp/vulnharness-launch}"
VULNHARNESS_MODEL="${VULNHARNESS_MODEL:-}"
VULNHARNESS_EFFORT="${VULNHARNESS_EFFORT:-}"
VULNHARNESS_PROMPT_FILE="${VULNHARNESS_PROMPT_FILE:-}"
# Parent directory for run-meta-<timestamp>/ (TASK only).
# Unset → ${WORKSPACE_ROOT}/artifacts. Empty string → skip writing run-meta.
# Skills provenance is the host-side skills.lock.json. Model used is in Pi traces.
# VULNHARNESS_RUN_META_DIR may be set by the environment.

dry_run=0
task="${TASK:-${TARGET:-}}"

# This marker shares the run's durable trajectory mount. Once an initial
# prompt has been started, a restarted container resumes its saved session
# instead of re-sending the prompt.
trajectory_dir="/var/lib/vulnharness/trajectory"
resume_marker="${trajectory_dir}/.vulnharness-initial-prompt-started"
resume_existing=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --task)
            if [ "$#" -lt 2 ]; then
                echo "--task requires a value" >&2
                exit 2
            fi
            task="$2"
            shift 2
            ;;
        --task=*)
            task="${1#--task=}"
            shift
            ;;
        --target)
            if [ "$#" -lt 2 ]; then
                echo "--target requires a value" >&2
                exit 2
            fi
            task="$2"
            shift 2
            ;;
        --target=*)
            task="${1#--target=}"
            shift
            ;;
        --interactive)
            task=""
            shift
            ;;
        --dry-run)
            dry_run=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        --)
            echo "Unexpected positional arguments. Pass TASK=..., --task, or --interactive." >&2
            usage >&2
            exit 2
            ;;
        -*)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
        *)
            echo "Unexpected positional argument: $1" >&2
            echo "Pass TASK=..., --task, or --interactive." >&2
            usage >&2
            exit 2
            ;;
    esac
done

# The durable marker wins over every initial-prompt source on resume.
if [ -e "$resume_marker" ]; then
    resume_existing=1
    task=""
fi
if [ "$resume_existing" -eq 0 ] && [ -z "$task" ] && [ -n "$VULNHARNESS_PROMPT_FILE" ] && [ -f "$VULNHARNESS_PROMPT_FILE" ]; then
    task="$(cat "$VULNHARNESS_PROMPT_FILE")"
fi

if [ -n "$task" ] && [[ "$task" == *"{{"* ]]; then
    task="$(expand_task_templates "$task")"
fi

mkdir -p "$VULNHARNESS_RUNTIME_DIR"
prompt_file="$VULNHARNESS_RUNTIME_DIR/initial-prompt.md"
command_file="$VULNHARNESS_RUNTIME_DIR/leader-command.sh"
interactive_command_file="$VULNHARNESS_RUNTIME_DIR/leader-command-interactive.sh"

if [ -n "$task" ]; then
    printf '%s\n' "$task" > "$prompt_file"
fi

write_leader_command() {
    local dest="$1"
    shift
    {
        printf '#!/usr/bin/env bash\n'
        printf 'set -Eeuo pipefail\n'
        printf 'cd %q\n' "$WORKSPACE_ROOT"
        printf 'exec pi'
        for arg in "$@"; do
            printf ' %q' "$arg"
        done
        printf '\n'
    } > "$dest"
    chmod +x "$dest"
}

pi_args=()

if pi --help 2>/dev/null | grep -q -- "--approve"; then
    pi_args+=(--approve)
fi

pi_args+=(
    --name "$VULNHARNESS_LEADER_NAME"
)

if [ -n "$VULNHARNESS_MODEL" ]; then
    pi_args+=(--model "$VULNHARNESS_MODEL")
fi
if [ -n "$VULNHARNESS_EFFORT" ]; then
    pi_args+=(--thinking "$VULNHARNESS_EFFORT")
fi

resume_args=("${pi_args[@]}" --continue)
write_leader_command "$interactive_command_file" "${resume_args[@]}"

if [ -n "$task" ]; then
    pi_args+=("@$prompt_file")
fi

if [ "$resume_existing" -eq 1 ]; then
    pi_args+=(--continue)
fi

write_leader_command "$command_file" "${pi_args[@]}"

print_command() {
    printf 'cd %q\n' "$WORKSPACE_ROOT"
    printf 'pi'
    for arg in "${pi_args[@]}"; do
        printf ' %q' "$arg"
    done
    printf '\n'
}

if [ "$dry_run" -eq 1 ]; then
    echo "tmux session: $VULNHARNESS_TMUX_SESSION"
    echo "workspace: $WORKSPACE_ROOT"
    if [ -n "$task" ]; then
        echo "prompt file: $prompt_file"
    else
        echo "prompt file: (none; interactive, no initial prompt)"
    fi
    echo "leader command:"
    print_command
    echo
    if [ -n "$task" ]; then
        echo "initial prompt:"
        cat "$prompt_file"
    else
        echo "initial prompt: (none; interactive, no initial prompt)"
    fi
    exit 0
fi

# Snapshot the expanded TASK. Failures are non-fatal so a missing/readonly
# mount cannot block the dig. Do not copy auth/settings/models or the skills
# tree. Pi traces are live-bound; they already record model_change.
write_run_meta() {
    local parent ts meta_dir

    if [ -z "${VULNHARNESS_RUN_META_DIR+x}" ]; then
        parent="${WORKSPACE_ROOT}/artifacts"
    elif [ -z "${VULNHARNESS_RUN_META_DIR}" ]; then
        echo "VULNHARNESS_RUN_META_DIR is empty; skipping run-meta write"
        return 0
    else
        parent="${VULNHARNESS_RUN_META_DIR}"
    fi

    ts="$(date -u +%Y%m%dT%H%M%SZ)"
    meta_dir="${parent}/run-meta-${ts}"

    if ! mkdir -p "$meta_dir" 2>/dev/null; then
        echo "warning: could not create run-meta dir: $meta_dir (skipping)" >&2
        return 0
    fi

    if [ -n "$task" ]; then
        if ! printf '%s\n' "$task" >"${meta_dir}/TASK.md" 2>/dev/null; then
            echo "warning: could not write TASK.md under $meta_dir" >&2
        fi
    else
        if ! printf '%s\n' "no initial prompt" >"${meta_dir}/TASK.md" 2>/dev/null; then
            echo "warning: could not write TASK.md under $meta_dir" >&2
        fi
    fi

    echo "Run meta written to: $meta_dir"
}

write_run_meta

mkdir -p "$trajectory_dir"
: > "$resume_marker"

write_back_secrets() {
    local secrets="/run/vulnharness/secrets"
    local spec="/opt/vulnharness/harness.json"
    local name path
    if [ ! -d "$secrets" ] || [ ! -f "$spec" ]; then
        return 0
    fi
    # A CLI that rewrites a mounted file by rename leaves the new file in the
    # container layer. Copy declared files back onto the profile mount.
    while IFS="$(printf '\t')" read -r name path; do
        if [ -n "$name" ] && [ -f "$path" ]; then
            cp -a "$path" "$secrets/$name" 2>/dev/null || true
        fi
    done <<EOF
$(jq -r '.files[]? | "\(.name)\t\(.path)"' "$spec" 2>/dev/null || true)
EOF
}

if ! command -v tmux >/dev/null 2>&1; then
    echo "tmux is required but was not found in PATH" >&2
    exit 1
fi

if ! command -v pi >/dev/null 2>&1; then
    echo "pi is required but was not found in PATH" >&2
    exit 1
fi

start_leader_session() {
    local cmd="$1"
    tmux new-session -d \
        -s "$VULNHARNESS_TMUX_SESSION" \
        -c "$WORKSPACE_ROOT" \
        "$cmd"
}

if tmux has-session -t "$VULNHARNESS_TMUX_SESSION" 2>/dev/null; then
    echo "Reusing existing tmux session: $VULNHARNESS_TMUX_SESSION"
else
    start_leader_session "$command_file"
    echo "Started Pi leader in tmux session: $VULNHARNESS_TMUX_SESSION"
fi

echo "Attach with: docker exec -it <container> tmux attach -t $VULNHARNESS_TMUX_SESSION"

terminate() {
    write_back_secrets
    tmux kill-session -t "$VULNHARNESS_TMUX_SESSION" 2>/dev/null || true
    exit 0
}
trap terminate INT TERM
trap write_back_secrets EXIT

# Keep the container up after Pi/tmux exits so interactive follow-up work
# can continue. Respawn an empty Pi (do not replay the original TASK).
# SIGINT/SIGTERM still tear down tmux and exit so docker stop works.
while true; do
    if ! tmux has-session -t "$VULNHARNESS_TMUX_SESSION" 2>/dev/null; then
        echo "Pi/tmux session ended; restarting interactive Pi"
        start_leader_session "$interactive_command_file"
    fi
    sleep 2
done
