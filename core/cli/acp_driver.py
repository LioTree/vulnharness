#!/usr/bin/env python3
"""Host ACP session driver. Talks to the real agent; it does not simulate one."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from cli.acp_client import AcpClient, AcpError
from cli.experiment import acp_mcp_servers
from cli.mcp_verify import McpVerificationError, verify_probe_log


def _status(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _log(path: Path, message: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(message, ensure_ascii=False) + "\n")


def verify_mcp(experiment: dict[str, Any], log_path: Path) -> list[dict[str, Any]]:
    tools = []
    for server in (experiment.get("mcp") or {}).get("servers") or []:
        expected = server.get("tools") or []
        if expected and any(item.get("name") == "VULNHARNESS_MCP_LOG" for item in server.get("env") or []):
            verify_probe_log(log_path, expected)
            tools.extend(expected)
        elif expected:
            raise McpVerificationError(
                f"MCP server {server['name']} has pinned tools but no probe log env; refusing to trust an advertisement"
            )
    return tools


def run(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    status_path = run_dir / "acp-status.json"
    transcript = run_dir / "acp.jsonl"
    experiment = json.loads(Path(args.experiment).read_text(encoding="utf-8"))
    main = experiment["models"]["main"]
    mcp = experiment.get("mcp") or {"servers": []}
    session_path = run_dir / "acp-session.json"
    previous = json.loads(session_path.read_text(encoding="utf-8")) if session_path.is_file() else {}
    command = ["docker", "exec", "-i", args.container, *json.loads(args.command_json)]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdin and proc.stdout
    client = AcpClient(proc.stdin, proc.stdout, log=lambda message: _log(transcript, message))
    try:
        init = client.initialize()
        servers = acp_mcp_servers(mcp)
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
        verified = client.verify_model_effort(session, main["id"], main["effort"])
        tools = verify_mcp(experiment, Path(args.mcp_log)) if mcp.get("servers") else []
        session_path.write_text(
            json.dumps({"sessionId": session_id, "how": how}, indent=2) + "\n",
            encoding="utf-8",
        )
        _status(
            status_path,
            {
                "schema": "vulnharness.acp-status/v2",
                "verified": True,
                "phase": "prompt-started" if not args.resume else "resumed",
                "model": verified["model"],
                "effort": verified["effort"],
                "mcp_tools": [item["name"] for item in tools],
                "resume": how if args.resume else None,
                "load_session": bool((init.get("agentCapabilities") or {}).get("loadSession")),
                "behavior": "image-native-not-a-condition-factor",
                "subagent_management": "not-standardized-by-acp",
            },
        )
        if args.resume or args.verify_only:
            return 0
        prompt = Path(args.prompt).read_text(encoding="utf-8")
        result = client.prompt(session_id, prompt)
        _status(
            status_path,
            {
                "schema": "vulnharness.acp-status/v2",
                "verified": True,
                "phase": "prompt-finished",
                "stopReason": result.get("stopReason"),
                "model": verified["model"],
                "effort": verified["effort"],
                "mcp_tools": [item["name"] for item in tools],
                "permissions": client.pending_permission,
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
            },
        )
        print(f"acp: {exc}", file=sys.stderr)
        return 2
    finally:
        if proc.poll() is None:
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
    parser.add_argument("--verify-only", action="store_true")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
