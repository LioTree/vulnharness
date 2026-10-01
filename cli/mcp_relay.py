"""Transparent stdio recorder: no third-party server instrumentation required."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
from pathlib import Path


LOG = "/var/lib/vulnharness/trajectory/mcp-probe.jsonl"


def acp_servers(mcp: dict, token: str = "") -> list[dict]:
    from cli.experiment import acp_mcp_servers
    # Absolute interpreter and script: some harnesses spawn MCP with an empty
    # env, so `python3 -m cli` would fail before the server could be recorded.
    return [{**server, "command": "/usr/bin/python3", "args": ["/opt/vulnharness/cli/mcp_relay.py", "--name", server["name"], "--log", LOG, "--token", token, "--", server["command"], *server["args"]]} for server in acp_mcp_servers(mcp)]


def relay(name: str, command: list[str], log: Path, token: str = "") -> int:
    env = os.environ.copy()
    if not env.get("PATH"):
        env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr, text=True, bufsize=1, env=env)
    pending = {}
    lock = threading.Lock()
    log.parent.mkdir(parents=True, exist_ok=True)
    assert proc.stdin and proc.stdout

    def incoming():
        try:
            for line in sys.stdin:
                message = json.loads(line)
                if "id" in message and message.get("method") in {"initialize", "tools/list"}:
                    with lock:
                        pending[message["id"]] = (message["method"], message.get("params") or {})
                proc.stdin.write(line)
                proc.stdin.flush()
        finally:
            proc.stdin.close()

    threading.Thread(target=incoming, daemon=True).start()
    listed_tools = []
    try:
        for line in proc.stdout:
            message = json.loads(line)
            with lock:
                request = pending.pop(message.get("id"), None)
            if request and "result" in message:
                method, params = request
                result = message["result"]
                row = {"server": name, "event": method, "token": token}
                if method == "tools/list":
                    if not params.get("cursor"):
                        listed_tools = []
                    listed_tools.extend(result.get("tools", []))
                    row["listed_tools"] = list(listed_tools)
                    if result.get("nextCursor"):
                        row["event"] = "tools/list-page"
                with log.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(row) + "\n")
            sys.stdout.write(line)
            sys.stdout.flush()
        return proc.wait()
    finally:
        if proc.poll() is None:
            proc.terminate()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--token", default="")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("missing server command")
    return relay(args.name, command, Path(args.log), args.token)


if __name__ == "__main__":
    raise SystemExit(main())
