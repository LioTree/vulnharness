"""OpenCode harness driver."""

import os
import sqlite3
from pathlib import Path

TRAJECTORY = Path("/vh/output/trajectory/opencode")
DATABASE = TRAJECTORY / "opencode.db"


def config_target(env):
    return Path(env.get("XDG_CONFIG_HOME") or "/root/.config") / "opencode"


def prepare(env):
    TRAJECTORY.mkdir(parents=True, exist_ok=True)
    env["OPENCODE_DB"] = str(DATABASE)


def new_session():
    return None


def launch(session, resume, prompt):
    if resume:
        return ["opencode", "--session", session]
    return ["opencode", "--prompt", prompt]


def discover(session):
    if not DATABASE.is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True)
        try:
            if session:
                row = connection.execute("SELECT id FROM session_v2 WHERE id = ?", (session,)).fetchone()
            else:
                row = connection.execute("SELECT id FROM session_v2 LIMIT 1").fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    return row[0] if row else None
