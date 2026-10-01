#!/usr/bin/env python3
"""ACP facade over pinned Pi --mode rpc. MCP tools are a real extension, not a stub."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import threading
import queue
from pathlib import Path
from typing import Any

from cli.adapters.jsonrpc import NdjsonRpc, RpcError
from cli.experiment import split_model, acp_mcp_servers
from cli.mcp_verify import McpVerificationError, probe_log_offset, verify_probe_log

EXPERIMENT = Path("/run/vulnharness/experiment.json")
SPEC = Path("/run/vulnharness/mcp-servers.json")
REPORT = Path("/var/lib/vulnharness/trajectory/pi-mcp-tools.json")
LOG = Path("/var/lib/vulnharness/trajectory/mcp-probe.jsonl")
EXTENSION = Path("/opt/vulnharness/pi-mcp-extension.mjs")
SUBAGENT_EXTENSION = Path(
    "/usr/local/lib/node_modules/@earendil-works/pi-coding-agent/examples/extensions/subagent/index.ts"
)
ROLE_AGENT = Path("/root/.pi/agent/agents/vulnharness-role.md")
SESSION_DIR = Path("/var/lib/vulnharness/trajectory/pi-sessions")


def _relay_token(servers: list) -> str:
    if not servers or not isinstance(servers[0], dict):
        return ""
    args = servers[0].get("args") or []
    for index, arg in enumerate(args):
        if arg == "--token" and index + 1 < len(args):
            return str(args[index + 1])
    return ""


class PiRpc:
    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        assert proc.stdin and proc.stdout
        self.stdin = proc.stdin
        self.stdout = proc.stdout
        self.next_id = 1
        self.lock = threading.Lock()
        self.pending = {}
        self.events = queue.Queue()
        threading.Thread(target=self._dispatch, daemon=True).start()

    def _dispatch(self) -> None:
        try:
            while True:
                line = self.stdout.readline()
                if not line:
                    raise RpcError("pi rpc closed stdout")
                message = json.loads(line)
                with self.lock:
                    waiter = self.pending.get(str(message.get("id"))) if message.get("type") == "response" else None
                (waiter if waiter is not None else self.events).put(message)
        except (OSError, ValueError, RpcError) as exc:
            with self.lock:
                for waiter in self.pending.values():
                    waiter.put(exc)
            self.events.put(exc)

    def command(self, payload: dict[str, Any]) -> dict[str, Any]:
        waiter = queue.Queue()
        with self.lock:
            request_id = str(self.next_id)
            self.next_id += 1
            self.pending[request_id] = waiter
            self.stdin.write(json.dumps({**payload, "id": request_id}) + "\n")
            self.stdin.flush()
        try:
            message = waiter.get(timeout=30)
            if isinstance(message, Exception):
                raise RpcError(str(message))
            if not message.get("success", True):
                raise RpcError(f"pi {payload.get('type')} failed: {message.get('error')}")
            return message
        except queue.Empty as exc:
            raise RpcError(f"pi {payload.get('type')} response timed out") from exc
        finally:
            with self.lock:
                self.pending.pop(request_id, None)

    def read(self) -> dict[str, Any]:
        message = self.events.get()
        if isinstance(message, Exception):
            raise RpcError(str(message))
        if not isinstance(message, dict):
            raise RpcError("pi rpc sent a non-object")
        return message


def config_options(model_id: str, effort: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "model",
            "name": "Model",
            "category": "model",
            "type": "select",
            "currentValue": model_id,
            "options": [{"value": model_id, "name": model_id}],
        },
        {
            "id": "effort",
            "name": "Effort",
            "category": "effort",
            "type": "select",
            "currentValue": effort,
            "options": [{"value": effort, "name": effort}],
        },
    ]


class PiAcp:
    def __init__(self) -> None:
        self.experiment = json.loads(EXPERIMENT.read_text(encoding="utf-8"))
        self.main = self.experiment["models"]["main"]
        self.provider, self.model = split_model(self.main["id"])
        self.effort = self.main["effort"]
        self.mcp = self.experiment.get("mcp") or {"servers": []}
        self.proc: subprocess.Popen[str] | None = None
        self.rpc: PiRpc | None = None
        self.session_id = ""
        self.cancelled = threading.Event()
        self._turn = threading.Lock()
        self._prompt_queued = False

    def start(self, session_path: str = "", servers: list | None = None) -> None:
        requested = servers if servers is not None else []
        if not isinstance(requested, list):
            raise RpcError("ACP mcpServers must be a list")
        expected = acp_mcp_servers(self.experiment.get("mcp") or {"servers": []})
        if self.experiment.get("mcp_recording") == "relay-v1":
            from cli.mcp_relay import acp_servers
            token = _relay_token(requested)
            expected = acp_servers(self.experiment.get("mcp") or {"servers": []}, token)
        if expected and requested != expected:
            raise RpcError("ACP MCP servers do not match the frozen experiment")
        self.mcp = {"servers": [dict(server) for server in requested]}
        self.close()
        SPEC.write_text(json.dumps(self.mcp) + "\n", encoding="utf-8")
        if REPORT.exists():
            REPORT.unlink()
        self._mcp_offset = probe_log_offset(LOG)
        command = [
            "pi",
            "--mode", "rpc",
            "--approve",
            "--name", "vulnharness",
            "--model", self.main["id"],
            "--thinking", self.effort,
            "--models", self.main["id"],
            "--session-dir", str(SESSION_DIR),
            "--extension", str(EXTENSION),
        ]
        if ROLE_AGENT.is_file():
            if not SUBAGENT_EXTENSION.is_file():
                raise RpcError("pi child role is configured but the pinned subagent extension is missing")
            command.extend(["--extension", str(SUBAGENT_EXTENSION)])
        if session_path:
            command.extend(["--session", session_path])
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            text=True,
        )
        self.rpc = PiRpc(self.proc)
        self._verify_model()
        state = self.rpc.command({"type": "get_state"})
        data = state.get("data") or {}
        session_file = str(data.get("sessionFile") or "")
        if not session_file.startswith(str(SESSION_DIR) + "/"):
            raise RpcError(f"pi session file is not in the run trajectory: {session_file}")
        if session_path and Path(session_file) != Path(session_path):
            raise RpcError(f"pi loaded {session_file}, not the saved session {session_path}")
        if session_path:
            messages = self.rpc.command({"type": "get_messages"})
            prior = [
                item
                for item in ((messages.get("data") or {}).get("messages") or [])
                if isinstance(item, dict) and item.get("role") == "user"
            ]
            if not prior:
                raise RpcError("pi resumed session has no prior user message; refusing to replay the first prompt")
        self.session_id = session_file
        self._verify_mcp()

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def _verify_model(self) -> None:
        assert self.rpc
        response = self.rpc.command(
            {"type": "set_model", "provider": self.provider, "modelId": self.model}
        )
        data = response.get("data") or {}
        got_provider = str(data.get("provider") or "")
        got_model = str(data.get("id") or data.get("modelId") or "")
        if got_provider != self.provider or got_model != self.model:
            raise RpcError(
                f"pi effective model {got_provider}/{got_model} != {self.provider}/{self.model}"
            )
        self.rpc.command({"type": "set_thinking_level", "level": self.effort})
        state = self.rpc.command({"type": "get_state"}).get("data") or {}
        if state.get("thinkingLevel") != self.effort:
            raise RpcError("Pi thinking level read-back does not match the frozen effort")
        levels = self.rpc.command({"type": "get_available_thinking_levels"})
        available = ((levels.get("data") or {}).get("levels") or [])
        if self.effort not in available:
            raise RpcError(f"pi does not advertise effort {self.effort}; levels={available}")

    def _verify_mcp(self) -> None:
        expected = self.mcp.get("servers") or []
        deadline = time.time() + 20
        while time.time() < deadline:
            if REPORT.is_file():
                report = json.loads(REPORT.read_text(encoding="utf-8"))
                if report.get("error"):
                    raise RpcError(f"pi MCP extension failed: {report['error']}")
                break
            time.sleep(0.2)
        else:
            raise RpcError("pi MCP extension did not report a connection")
        if not expected:
            return
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        by_name = {item.get("name"): item for item in report.get("servers") or []}
        for server in expected:
            tools = by_name.get(server["name"], {}).get("tools") or []
            names = {tool.get("name") for tool in tools}
            wanted = {tool["name"] for tool in server.get("tools") or []}
            if not wanted.issubset(names):
                raise RpcError(f"pi MCP extension did not list {sorted(wanted)} for {server['name']}")
            if any(item.get("name") == "VULNHARNESS_MCP_LOG" for item in server.get("env") or []):
                verify_probe_log(LOG, server.get("tools") or [], offset=getattr(self, "_mcp_offset", 0))

    def begin_prompt(self) -> None:
        """Accept a new turn before its worker starts. A previous cancel must not leak."""
        with self._turn:
            self.cancelled.clear()
            self._prompt_queued = False

    def prompt(self, text: str, emit) -> str:
        assert self.rpc
        with self._turn:
            # Cancel can arrive after accept and before this command is queued.
            # Do not abort first, and do not clear the flag here.
            if self.cancelled.is_set():
                return "cancelled"
            self.rpc.command({"type": "prompt", "message": text})
            self._prompt_queued = True
        while True:
            message = self.rpc.read()
            kind = message.get("type")
            if kind == "message_update":
                content = message.get("assistantMessageEvent") or message.get("message") or {}
                delta = content.get("delta") or content.get("text") or ""
                if isinstance(delta, str) and delta:
                    emit(delta)
            if kind == "agent_end":
                if self.cancelled.is_set():
                    return "cancelled"
                if message.get("error"):
                    return "refusal"
                return "end_turn"
            if kind == "extension_ui_request":
                raise RpcError("pi requested UI input during the prompt")

    def cancel(self) -> None:
        if not self.rpc:
            return
        with self._turn:
            self.cancelled.set()
            # Abort must not precede the prompt command. If the command is not
            # queued yet, prompt() returns cancelled without starting it.
            if self._prompt_queued:
                self.rpc.command({"type": "abort"})


def serve() -> int:
    client = NdjsonRpc(sys.stdout, sys.stdin)
    agent = PiAcp()
    output_lock = threading.Lock()
    prompt_worker = None
    original_send = client.send
    def send(message):
        with output_lock:
            original_send(message)
    client.send = send
    try:
        while True:
            message = client.read()
            method = message.get("method")
            request_id = message.get("id")
            params = message.get("params") or {}
            if prompt_worker is not None and prompt_worker.is_alive() and method != "session/cancel":
                if request_id is not None:
                    client.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": "session prompt is already running"}})
                continue
            if method == "initialize":
                client.send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "protocolVersion": 1,
                            "agentCapabilities": {
                                "loadSession": True,
                                "promptCapabilities": {},
                                "mcpCapabilities": {},
                                "sessionCapabilities": {},
                            },
                            "agentInfo": {"name": "vulnharness-pi-acp", "version": "0.85.1"},
                        },
                    }
                )
                continue
            if method == "session/new":
                agent.start(servers=params.get("mcpServers", []))
                client.send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "sessionId": agent.session_id,
                            "configOptions": config_options(agent.main["id"], agent.effort),
                        },
                    }
                )
                continue
            if method in {"session/load", "session/resume"}:
                session_path = str(params.get("sessionId") or "")
                if not session_path or not Path(session_path).is_file():
                    raise RpcError("pi session file is missing; refusing to open a new session")
                agent.start(session_path, servers=params.get("mcpServers", []))
                client.send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "sessionId": agent.session_id,
                            "configOptions": config_options(agent.main["id"], agent.effort),
                        },
                    }
                )
                continue
            if method == "session/set_config_option":
                value = str(params.get("value") or "")
                expected = agent.main["id"] if params.get("configId") == "model" else agent.effort
                if value != expected:
                    raise RpcError(f"refusing to change {params.get('configId')} to {value!r}")
                client.send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {"configOptions": config_options(agent.main["id"], agent.effort)},
                    }
                )
                continue
            if method == "session/prompt":
                if params.get("sessionId") != agent.session_id:
                    raise RpcError("prompt sessionId does not match the active session")
                text = str((params.get("prompt") or [{}])[0].get("text") or "")

                def emit(chunk: str) -> None:
                    client.notify(
                        "session/update",
                        {
                            "sessionId": agent.session_id,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": chunk},
                            },
                        },
                    )

                def run_prompt(text=text, request_id=request_id):
                    try:
                        reason = agent.prompt(text, emit)
                        client.send({"jsonrpc": "2.0", "id": request_id, "result": {"stopReason": reason}})
                    except (RpcError, OSError) as exc:
                        client.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": str(exc)}})
                agent.begin_prompt()
                prompt_worker = threading.Thread(target=run_prompt, daemon=True)
                prompt_worker.start()
                continue
            if method == "session/cancel":
                if params.get("sessionId") != agent.session_id:
                    raise RpcError("cancel sessionId does not match the active session")
                agent.cancel()
                continue
            if request_id is not None:
                client.send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32601, "message": f"unsupported ACP method {method}"},
                    }
                )
    except (RpcError, McpVerificationError, OSError, json.JSONDecodeError) as exc:
        print(f"pi acp: {exc}", file=sys.stderr)
        return 2
    finally:
        agent.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
