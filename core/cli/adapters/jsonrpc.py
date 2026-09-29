"""Newline-delimited JSON-RPC used by ACP and by Codex app-server."""

from __future__ import annotations

import json
from typing import Any, IO


class RpcError(RuntimeError):
    pass


class NdjsonRpc:
    def __init__(self, stdin: IO[str], stdout: IO[str]) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.next_id = 1

    def send(self, message: dict[str, Any]) -> None:
        self.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.stdin.flush()

    def read(self) -> dict[str, Any]:
        line = self.stdout.readline()
        if not line:
            raise RpcError("peer closed stdout")
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RpcError(f"peer sent non-JSON: {line[:200]!r}") from exc
        if not isinstance(message, dict):
            raise RpcError("peer sent a non-object")
        return message

    def request(self, method: str, params: dict[str, Any], *, on_notice: Any = None) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            message = self.read()
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise RpcError(f"{method} failed: {message['error']}")
                result = message.get("result")
                if not isinstance(result, dict):
                    raise RpcError(f"{method} returned a non-object result")
                return result
            if on_notice is not None:
                on_notice(message)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})
