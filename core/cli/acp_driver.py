#!/usr/bin/env python3
"""Host ACP session driver. Talks to the real agent; it does not simulate one."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from cli.acp_client import AcpClient, AcpError
from cli.experiment import acp_mcp_servers
from cli.mcp_verify import McpVerificationError, probe_log_offset, verify_probe_log


def _status(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _log(path: Path, message: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(message, ensure_ascii=False) + "\n")


def verify_mcp(
    experiment: dict[str, Any],
    log_path: Path,
    *,
    offset: int = 0,
    token: str | None = None,
) -> list[dict[str, Any]]:
    tools = []
    for server in (experiment.get("mcp") or {}).get("servers") or []:
        expected = server.get("tools") or []
        if experiment.get("mcp_recording") == "relay-v1":
            deadline = time.monotonic() + 30
            while True:
                try:
                    rows = verify_probe_log(log_path, expected, offset=offset, server=server["name"], token=token)
                    break
                except McpVerificationError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            tools.extend([{ "name": item["name"], "inputSchema": item["inputSchema"] } for item in rows[-1].get("listed_tools", [])])
            continue
        if expected and any(item.get("name") == "VULNHARNESS_MCP_LOG" for item in server.get("env") or []):
            verify_probe_log(log_path, expected, offset=offset)
            tools.extend(expected)
        elif expected:
            raise McpVerificationError(
                f"MCP server {server['name']} has pinned tools but no probe log env; refusing to trust an advertisement"
            )
    return tools


def _status_body(
    *,
    phase: str,
    verified: dict[str, Any],
    tools: list[dict[str, Any]],
    token: str,
    extra: dict[str, Any],
) -> dict[str, Any]:
    body = {
        "schema": "vulnharness.acp-status/v2",
        "verified": True,
        "phase": phase,
        "model": verified["model"],
        "effort": verified["effort"],
        "mcp_tools": [item["name"] for item in tools],
        "token": token,
        "behavior": "image-native-not-a-condition-factor",
    }
    body.update(extra)
    return body


def run(args: argparse.Namespace, *, opener=None) -> int:
    run_dir = Path(args.run_dir)
    status_path = Path(args.status_file) if getattr(args, "status_file", "") else run_dir / "acp-status.json"
    transcript = run_dir / "acp.jsonl"
    experiment = json.loads(Path(args.experiment).read_text(encoding="utf-8"))
    main = experiment["models"]["main"]
    mcp = experiment.get("mcp") or {"servers": []}
    session_path = run_dir / "acp-session.json"
    previous_bytes = session_path.read_bytes() if session_path.is_file() else None
    previous = json.loads(previous_bytes) if previous_bytes else {}
    log_path = Path(args.mcp_log)
    log_offset = probe_log_offset(log_path)
    proc = None
    if opener is None:
        command = ["docker", "exec", "-i", args.container, *json.loads(args.command_json)]
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert proc.stdin and proc.stdout
        client = AcpClient(proc.stdin, proc.stdout, log=lambda message: _log(transcript, message))
    else:
        client = opener()
    try:
        init = client.initialize()
        servers = acp_mcp_servers(mcp)
        if experiment.get("mcp_recording") == "relay-v1":
            from cli.mcp_relay import acp_servers
            servers = acp_servers(mcp, getattr(args, "status_token", ""))
        resume_id = str(previous.get("sessionId") or "")
        if args.resume:
            if not resume_id:
                raise AcpError("resume requested but this run has no ACP session id")
            if client.can_load():
                session = client.load_session(resume_id, "/workspace", servers)
                how = "session/load"
            elif client.can_resume():
                session = client.resume_session(resume_id, "/workspace", servers)
                how = "session/resume"
            else:
                raise AcpError("agent does not advertise ACP resume; refusing to open a new session")
            session_id = resume_id
        else:
            session = client.new_session("/workspace", servers)
            session_id = str(session["sessionId"])
            how = "session/new"
        verified = client.verify_model_effort(
            session, main["id"], main["effort"], session_id=session_id if args.resume else ""
        )
        tools = verify_mcp(experiment, log_path, offset=log_offset, token=getattr(args, "status_token", "")) if mcp.get("servers") else []
        if args.verify_only:
            if previous_bytes is not None and session_path.read_bytes() != previous_bytes:
                raise AcpError("verify-only rewrote an existing ACP session")
            _status(
                status_path,
                _status_body(
                    phase="verified",
                    verified=verified,
                    tools=tools,
                    token=getattr(args, "status_token", ""),
                    extra={
                        "resume": None,
                        "load_session": bool((init.get("agentCapabilities") or {}).get("loadSession")),
                        "session_persisted": False,
                    },
                ),
            )
            return 0
        session_path.write_text(
            json.dumps({"sessionId": session_id, "how": how}, indent=2) + "\n",
            encoding="utf-8",
        )
        follow_up = str(getattr(args, "follow_up", "") or "")
        if not follow_up:
            _status(
                status_path,
                _status_body(
                    phase="resumed" if args.resume else "prompt-started",
                    verified=verified,
                    tools=tools,
                    token=getattr(args, "status_token", ""),
                    extra={
                        "resume": how if args.resume else None,
                        "load_session": bool((init.get("agentCapabilities") or {}).get("loadSession")),
                        "subagent_management": "not-standardized-by-acp",
                    },
                ),
            )
        if args.resume and not follow_up:
            return 0
        prompt = Path(follow_up).read_text(encoding="utf-8") if follow_up else Path(args.prompt).read_text(encoding="utf-8")
        if follow_up and not prompt.strip():
            raise AcpError("follow-up text is empty")
        if args.resume and session_id != resume_id:
            raise AcpError("refusing to prompt a different session than the saved one")
        echoed = str(session.get("sessionId") or "")
        if args.resume and echoed and echoed != resume_id:
            raise AcpError("refusing to prompt a different session than the saved one")
        result = client.prompt(session_id, prompt)
        _status(
            status_path,
            {
                "schema": "vulnharness.acp-status/v2",
                "verified": True,
                "phase": "follow-up-finished" if follow_up else "prompt-finished",
                "stopReason": result.get("stopReason"),
                "sessionId": session_id,
                "model": verified["model"],
                "effort": verified["effort"],
                "mcp_tools": [item["name"] for item in tools],
                "permissions": client.pending_permission,
                "token": getattr(args, "status_token", ""),
                "behavior": "image-native-not-a-condition-factor",
            },
        )
        return 0
    except (AcpError, McpVerificationError, OSError) as exc:
        _status(
            status_path,
            {
                "schema": "vulnharness.acp-status/v2",
                "verified": False,
                "phase": "error",
                "error": str(exc),
                "token": getattr(args, "status_token", ""),
            },
        )
        print(f"acp: {exc}", file=sys.stderr)
        return 2
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Drive one ACP session inside a run container")
    parser.add_argument("--container", required=True)
    parser.add_argument("--command-json", required=True)
    parser.add_argument("--experiment", required=True)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--mcp-log", required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--follow-up", default="", help="human follow-up file; never the first prompt")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--status-token", default="")
    parser.add_argument("--status-file", default="")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
