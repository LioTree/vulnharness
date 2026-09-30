#!/usr/bin/env python3
"""ACP facade over the pinned Codex app-server. Not a mock: it drives `codex app-server`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from cli.adapters.jsonrpc import NdjsonRpc, RpcError
from cli.experiment import split_model
from cli.mcp_verify import McpVerificationError, verify_probe_log

EXPERIMENT = Path("/run/vulnharness/experiment.json")
LOG = Path("/var/lib/vulnharness/trajectory/mcp-probe.jsonl")
CODEX_ENV = Path("/tmp/vulnharness-codex.env")


class CodexAcp:
    def __init__(self) -> None:
        self.experiment = json.loads(EXPERIMENT.read_text(encoding="utf-8"))
        self.main = self.experiment["models"]["main"]
        self.provider, self.model = split_model(self.main["id"])
        self.effort = self.main["effort"]
        self.mcp = self.experiment.get("mcp") or {"servers": []}
        env = os.environ.copy()
        if CODEX_ENV.is_file():
            for line in CODEX_ENV.read_text(encoding="utf-8").splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    env[key] = value
        self.proc = subprocess.Popen(
            ["codex", "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert self.proc.stdin and self.proc.stdout
        self.rpc = NdjsonRpc(self.proc.stdin, self.proc.stdout)
        self.thread_id = ""
        self.notices: list[dict[str, Any]] = []

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()

    def initialize_codex(self) -> None:
        self.rpc.request(
            "initialize",
            {
                "clientInfo": {"name": "vulnharness", "version": "2"},
                "protocolVersion": 1,
                "capabilities": {"experimentalApi": True},
            },
            on_notice=self.notices.append,
        )

    def assert_model_catalog(self) -> list[str]:
        """Fail before a turn if Codex can still see a model this run did not declare."""
        from cli.adapters.codex_catalog import declared_models

        declared = [slug for slug, _effort in declared_models(self.experiment["models"])]
        found: list[str] = []
        cursor = None
        for _ in range(10):
            params: dict[str, Any] = {"includeHidden": True, "limit": 100}
            if cursor:
                params["cursor"] = cursor
            result = self.rpc.request("model/list", params, on_notice=self.notices.append)
            for item in result.get("data") or []:
                found.append(str(item.get("model") or item.get("id") or ""))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        report = Path("/var/lib/vulnharness/trajectory/model-list.json")
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            json.dumps({"declared": declared, "listed": found}, indent=2) + "\n",
            encoding="utf-8",
        )
        if found != declared and set(found) != set(declared):
            raise RpcError(
                f"model/list {found} != declared {declared}; refusing to start a turn"
            )
        if any(not name or name.startswith("gpt-") or name == "codex-auto-review" for name in found):
            raise RpcError(f"model/list still exposes an upstream model {found}; refusing to start a turn")
        return found

    def start_thread(self) -> dict[str, Any]:
        self.assert_model_catalog()
        result = self.rpc.request(
            "thread/start",
            {
                "cwd": "/workspace",
                "model": self.model,
                "modelProvider": self.provider,
                "approvalPolicy": "never",
                "sandbox": "danger-full-access",
            },
            on_notice=self.notices.append,
        )
        self._verify_thread(result)
        self.thread_id = str(result["thread"]["id"])
        self._verify_mcp()
        return result

    def resume_thread(self, thread_id: str) -> dict[str, Any]:
        sessions = Path("/root/.codex/sessions").resolve()
        matches = [path for path in sessions.rglob(f"*{thread_id}.jsonl") if path.is_file()]
        if len(matches) != 1:
            raise RpcError(
                f"codex rollout for {thread_id} not found in the persisted sessions directory; "
                "refusing to open a new thread"
            )
        self.assert_model_catalog()
        result = self.rpc.request(
            "thread/resume",
            {
                "threadId": thread_id,
                "path": str(matches[0]),
                "cwd": "/workspace",
                "model": self.model,
                "modelProvider": self.provider,
                "approvalPolicy": "never",
                "sandbox": "danger-full-access",
            },
            on_notice=self.notices.append,
        )
        self._verify_thread(result)
        self.thread_id = thread_id
        self._verify_mcp()
        return result

    def _verify_thread(self, result: dict[str, Any]) -> None:
        if result.get("model") != self.model or result.get("modelProvider") != self.provider:
            raise RpcError(
                f"Codex effective model {result.get('modelProvider')}/{result.get('model')} "
                f"!= {self.provider}/{self.model}"
            )
        if result.get("reasoningEffort") != self.effort:
            raise RpcError(
                f"Codex effective effort {result.get('reasoningEffort')!r} != {self.effort}"
            )

    def _verify_mcp(self) -> None:
        expected = self.mcp.get("servers") or []
        if not expected:
            return
        deadline = time.time() + 20
        last = ""
        while time.time() < deadline:
            status = self.rpc.request(
                "mcpServerStatus/list",
                {"threadId": self.thread_id, "detail": "full", "limit": 20},
                on_notice=self.notices.append,
            )
            rows = status.get("data") or []
            by_name = {row.get("name"): row for row in rows if isinstance(row, dict)}
            missing = []
            for server in expected:
                row = by_name.get(server["name"]) or {}
                tools = row.get("tools") or {}
                names = set(tools) if isinstance(tools, dict) else set()
                wanted = {tool["name"] for tool in server.get("tools") or []}
                if not wanted.issubset(names):
                    missing.append(server["name"])
            if not missing:
                for server in expected:
                    if any(item.get("name") == "VULNHARNESS_MCP_LOG" for item in server.get("env") or []):
                        verify_probe_log(LOG, server.get("tools") or [])
                return
            last = f"missing tools for {', '.join(missing)}"
            time.sleep(0.4)
        raise RpcError(f"Codex did not connect pinned MCP servers: {last}")

    def turn(self, text: str, emit) -> str:
        self.rpc.request(
            "turn/start",
            {
                "threadId": self.thread_id,
                "model": self.model,
                "effort": self.effort,
                "input": [{"type": "text", "text": text}],
            },
            on_notice=lambda message: self._forward(message, emit),
        )
        while True:
            message = self.rpc.read()
            reason = self._forward(message, emit)
            if reason:
                return reason

    def interrupt(self) -> None:
        if self.thread_id:
            self.rpc.notify("turn/interrupt", {"threadId": self.thread_id})

    def _forward(self, message: dict[str, Any], emit) -> str:
        method = str(message.get("method") or "")
        params = message.get("params") or {}
        if method == "item/agentMessage/delta":
            delta = params.get("delta") or params.get("text") or ""
            if isinstance(delta, str) and delta:
                emit(delta)
        if method == "turn/completed":
            status = str((params.get("turn") or {}).get("status") or params.get("status") or "")
            if status in {"failed", "error"}:
                return "refusal"
            if status in {"interrupted", "cancelled", "canceled"}:
                return "cancelled"
            return "end_turn"
        if "id" in message and method:
            self.rpc.send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": f"unsupported Codex request {method}"},
                }
            )
            raise RpcError(f"Codex requested unsupported method {method}")
        return ""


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


def serve() -> int:
    # NdjsonRpc writes its first stream and reads its second. The agent writes
    # stdout and reads stdin; do not pass them in process order.
    client = NdjsonRpc(sys.stdout, sys.stdin)
    agent = CodexAcp()
    session_id = ""
    try:
        agent.initialize_codex()
        while True:
            message = client.read()
            method = message.get("method")
            request_id = message.get("id")
            params = message.get("params") or {}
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
                                "sessionCapabilities": {"resume": {}},
                            },
                            "agentInfo": {"name": "vulnharness-codex-acp", "version": "0.145.0"},
                        },
                    }
                )
                continue
            if method == "session/new":
                agent.start_thread()
                session_id = agent.thread_id
                client.send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "sessionId": session_id,
                            "configOptions": config_options(agent.main["id"], agent.effort),
                        },
                    }
                )
                continue
            if method in {"session/load", "session/resume"}:
                agent.resume_thread(str(params.get("sessionId") or ""))
                session_id = agent.thread_id
                client.send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "sessionId": session_id,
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
                chunks: list[str] = []

                def emit(text: str) -> None:
                    chunks.append(text)
                    client.notify(
                        "session/update",
                        {
                            "sessionId": session_id,
                            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}},
                        },
                    )

                reason = agent.turn(str((params.get("prompt") or [{}])[0].get("text") or ""), emit)
                client.send({"jsonrpc": "2.0", "id": request_id, "result": {"stopReason": reason}})
                continue
            if method == "session/cancel":
                agent.interrupt()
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
        print(f"codex acp: {exc}", file=sys.stderr)
        return 2
    finally:
        agent.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
