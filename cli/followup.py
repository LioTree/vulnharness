"""Human follow-up ledger. A line exists only after session/prompt returns stopReason."""

from __future__ import annotations

import fcntl
import json
from pathlib import Path
from typing import Any, IO

IDLE_PHASES = frozenset({"prompt-finished", "follow-up-finished"})
BUSY_PHASES = frozenset({"prompt-started", "resumed", "follow-up-started"})
LEDGER = "human-followups.jsonl"


class FollowUpError(Exception):
    pass


def follow_up_ready(status: dict[str, Any]) -> None:
    phase = status.get("phase")
    if phase not in IDLE_PHASES:
        raise FollowUpError(
            f"follow-up requires phase prompt-finished or follow-up-finished, not {phase!r}"
        )


def acquire_follow_up_lock(run_dir: Path) -> IO[str]:
    """Exclusive non-blocking lock. Caller must keep the handle open."""
    path = run_dir / "follow-up.lock"
    handle = path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        handle.close()
        raise FollowUpError("another follow-up holds this run; refusing to send") from exc
    return handle


def release_follow_up_lock(handle: IO[str] | None) -> None:
    if handle is None or handle.closed:
        return
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    handle.close()


def successful_prompt_count(transcript: str) -> int:
    count = 0
    for line in transcript.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if item.get("direction") != "response" or item.get("method") != "session/prompt":
            continue
        result = item.get("result") or {}
        if isinstance(result, dict) and result.get("stopReason"):
            count += 1
    return count


def commit_followup_ledger(
    run_dir: Path,
    *,
    text: str,
    session_id: str,
    status: dict[str, Any],
) -> None:
    """Append one human follow-up. Identical text may be sent twice; do not dedupe."""
    if status.get("phase") != "follow-up-finished" or not status.get("stopReason"):
        raise FollowUpError("refusing to record a follow-up that did not return stopReason")
    if not session_id or status.get("sessionId") != session_id:
        raise FollowUpError("refusing to record a follow-up for a different session")
    line = json.dumps(
        {"text": text, "sessionId": session_id, "stopReason": status["stopReason"]},
        ensure_ascii=False,
    )
    with (run_dir / LEDGER).open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def assert_followup_archive_consistent(run_dir: Path) -> None:
    native_path = run_dir / 'trajectory' / 'native-status.json'
    if native_path.is_file():
        state = json.loads(native_path.read_text())
        if state.get('phase') not in IDLE_PHASES:
            raise FollowUpError('native run has no finished turn or is busy; refusing to save')
        turns_path = run_dir / 'trajectory' / 'native-turns.jsonl'
        if not turns_path.is_file():
            raise FollowUpError('native completed-turn evidence is missing')
        turns = [json.loads(line) for line in turns_path.read_text().splitlines() if line.strip()]
        if len(turns) != state.get('completed_turns') or not turns:
            raise FollowUpError('native status and completed-turn evidence disagree')
        ledger_path = run_dir / 'trajectory' / LEDGER
        rows = [json.loads(line) for line in ledger_path.read_text().splitlines() if line.strip()] if ledger_path.is_file() else []
        expected = [row for index, row in enumerate(turns, 1) if row.get('prompt_index', index) > 1]
        if rows != expected:
            raise FollowUpError('native follow-up ledger does not match completed native turns')
        if any(row.get('sessionId') != state.get('sessionId') or not row.get('stopReason') for row in turns):
            raise FollowUpError('native completed turns changed session or lack stop reason')
        return
    status_path = run_dir / "acp-status.json"
    if status_path.is_file():
        status = json.loads(status_path.read_text(encoding="utf-8"))
        if status.get("phase") in BUSY_PHASES:
            raise FollowUpError(
                f"prompt is still running ({status.get('phase')}); refusing to save"
            )
    transcript_path = run_dir / "acp.jsonl"
    ledger_path = run_dir / LEDGER
    transcript = transcript_path.read_text(encoding="utf-8") if transcript_path.is_file() else ""
    prompts = successful_prompt_count(transcript) if transcript else 0
    expected = max(prompts - 1, 0)
    if not ledger_path.is_file():
        if expected:
            raise FollowUpError(
                "ACP transcript has a successful follow-up prompt but human-followups.jsonl is missing"
            )
        return
    rows = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    if len(rows) != expected:
        raise FollowUpError(
            f"human-followups.jsonl has {len(rows)} lines but the ACP transcript has "
            f"{expected} successful follow-up prompts"
        )
    session_path = run_dir / "acp-session.json"
    saved = ""
    if session_path.is_file():
        saved = str(json.loads(session_path.read_text(encoding="utf-8")).get("sessionId") or "")
    for row in rows:
        if saved and row.get("sessionId") != saved:
            raise FollowUpError("human follow-up ledger names a different session than acp-session.json")
        if not row.get("stopReason"):
            raise FollowUpError("human follow-up ledger line has no stopReason")
