"""Codex harness driver."""

import json
import re
import subprocess
import uuid
from pathlib import Path

TRAJECTORY = Path("/vh/output/trajectory/codex/sessions")
PATTERN = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")


def config_target(env):
    return Path(env.get("CODEX_HOME") or "/root/.codex")


def prepare(env):
    home = config_target(env)
    home.mkdir(parents=True, exist_ok=True)
    TRAJECTORY.mkdir(parents=True, exist_ok=True)
    sessions = home / "sessions"
    if sessions.is_symlink():
        sessions.unlink()
    elif sessions.exists():
        if any(sessions.iterdir()):
            raise RuntimeError("CODEX_HOME/sessions must be empty or the trajectory symlink")
        sessions.rmdir()
    sessions.symlink_to(TRAJECTORY, target_is_directory=True)
    auth = home / "auth.json"
    key = env.get("OPENAI_API_KEY")
    if not key:
        return
    if auth.exists():
        saved_key = json.loads(auth.read_text()).get("OPENAI_API_KEY")
        if not isinstance(saved_key, str) or saved_key == key:
            return
    result = subprocess.run(
        ["codex", "login", "--with-api-key"],
        input=key,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "codex login failed")


def new_session():
    return None


def launch(session, resume, prompt):
    if resume:
        return ["codex", "resume", session]
    return ["codex", prompt]


def discover(session):
    if session:
        return session if any(PATTERN.search(path.name) and session in path.name for path in TRAJECTORY.glob("**/rollout-*.jsonl*")) else None
    files = sorted(TRAJECTORY.glob("**/rollout-*.jsonl*"), key=lambda path: path.stat().st_mtime, reverse=True)
    for path in files:
        match = PATTERN.search(path.name)
        if match:
            return match.group(1)
    return None
