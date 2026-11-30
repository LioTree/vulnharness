"""Grok Build harness driver."""

import os
import uuid
from pathlib import Path

TRAJECTORY = Path("/vh/output/trajectory/grok/sessions")


def config_target(env):
    return Path(env.get("GROK_HOME") or "/root/.grok")


def prepare(env):
    home = config_target(env)
    home.mkdir(parents=True, exist_ok=True)
    TRAJECTORY.mkdir(parents=True, exist_ok=True)
    sessions = home / "sessions"
    if sessions.is_symlink():
        sessions.unlink()
    elif sessions.exists():
        if any(sessions.iterdir()):
            raise RuntimeError("GROK_HOME/sessions must be empty or the trajectory symlink")
        sessions.rmdir()
    sessions.symlink_to(TRAJECTORY, target_is_directory=True)


def new_session():
    return str(uuid.uuid4())


def launch(session, resume, prompt):
    if resume:
        return ["grok", "-r", session]
    return ["grok", "-s", session, prompt]


def discover(session):
    if not session:
        return None
    if any(session in path.name for path in TRAJECTORY.glob("**/*")):
        return session
    return None
