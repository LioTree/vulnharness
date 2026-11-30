"""Pi harness driver."""

import json
import os
import uuid
from pathlib import Path

SESSIONS = Path("/vh/output/trajectory/pi/sessions")


def config_target(env):
    return Path(env.get("PI_CODING_AGENT_DIR") or "/root/.pi/agent")


def prepare(env):
    SESSIONS.mkdir(parents=True, exist_ok=True)


def new_session():
    return str(uuid.uuid4())


def launch(session, resume, prompt):
    argv = ["pi", "--session-dir", str(SESSIONS)]
    if resume:
        argv += ["--session", session]
    else:
        argv += ["--session-id", session, "--", prompt]
    return argv


def discover(session):
    for path in SESSIONS.glob("**/*.jsonl"):
        try:
            with path.open() as handle:
                header = json.loads(handle.readline())
        except (OSError, ValueError):
            continue
        if header.get("type") == "session" and header.get("id") == session:
            return session
    return None
