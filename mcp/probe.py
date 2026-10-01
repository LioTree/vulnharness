#!/usr/bin/env python3
"""Stdio MCP server used as a pinned experiment input.

Writes connection evidence to VULNHARNESS_MCP_LOG. The tool list is the
ground truth a harness must actually request; advertising the server name
is not enough.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

TOOL = {
    "name": "vulnharness_probe",
    "description": "Return the pinned vulnharness probe token and record the call.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "nonce": {"type": "string", "description": "Caller-supplied nonce"}
        },
        "required": ["nonce"],
        "additionalProperties": False,
    },
}


def _log(event: str, **fields: Any) -> None:
    path = os.environ.get("VULNHARNESS_MCP_LOG", "")
    if not path:
        return
    record = {"event": event, **fields}
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


_framing = "ndjson"


def _read() -> dict[str, Any] | None:
    global _framing
    peek = sys.stdin.buffer.peek(1) if hasattr(sys.stdin.buffer, "peek") else b""
    if not peek:
        raw = sys.stdin.buffer.readline()
        if not raw:
            return None
        return _parse_first(raw)
    if peek[:1] == b"{":
        _framing = "ndjson"
        raw = sys.stdin.buffer.readline()
        if not raw:
            return None
        message = json.loads(raw)
    else:
        _framing = "content-length"
        headers = {}
        while True:
            line = sys.stdin.buffer.readline()
            if not line:
                return None
            if line in {b"\r\n", b"\n"}:
                break
            key, _, value = line.decode("ascii", "replace").partition(":")
            headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length") or "0")
        if length <= 0:
            return None
        message = json.loads(sys.stdin.buffer.read(length))
    if not isinstance(message, dict):
        raise ValueError("MCP message is not an object")
    return message


def _parse_first(raw: bytes) -> dict[str, Any] | None:
    global _framing
    if raw.lstrip().startswith(b"{"):
        _framing = "ndjson"
        message = json.loads(raw)
    else:
        _framing = "content-length"
        headers = {}
        key, _, value = raw.decode("ascii", "replace").partition(":")
        headers[key.strip().lower()] = value.strip()
        while True:
            line = sys.stdin.buffer.readline()
            if not line or line in {b"\r\n", b"\n"}:
                break
            key, _, value = line.decode("ascii", "replace").partition(":")
            headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length") or "0")
        message = json.loads(sys.stdin.buffer.read(length))
    if not isinstance(message, dict):
        raise ValueError("MCP message is not an object")
    return message


def _write(message: dict[str, Any]) -> None:
    body = json.dumps(message).encode("utf-8")
    if _framing == "content-length":
        sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    else:
        sys.stdout.buffer.write(body + b"\n")
    sys.stdout.buffer.flush()


def main() -> int:
    while True:
        message = _read()
        if message is None:
            return 0
        method = message.get("method")
        request_id = message.get("id")
        if method == "initialize":
            params = message.get("params") or {}
            _log("initialize", client=str(params.get("clientInfo") or ""))
            if request_id is not None:
                version = params.get("protocolVersion")
                if not isinstance(version, str) or not version:
                    version = "2024-11-05"
                _write(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "protocolVersion": version,
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "vulnharness-probe", "version": "1"},
                        },
                    }
                )
            continue
        if method == "notifications/initialized":
            _log("initialized")
            continue
        if method == "tools/list":
            _log("tools/list", tools=[TOOL["name"]], schema=TOOL["inputSchema"])
            _write({"jsonrpc": "2.0", "id": request_id, "result": {"tools": [TOOL]}})
            continue
        if method == "tools/call":
            params = message.get("params") or {}
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            nonce = arguments.get("nonce") if isinstance(arguments, dict) else None
            _log("tools/call", name=name, nonce=nonce)
            if name != TOOL["name"] or not isinstance(nonce, str) or not nonce:
                _write(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "isError": True,
                            "content": [{"type": "text", "text": "vulnharness_probe requires nonce"}],
                        },
                    }
                )
                continue
            _write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": f"vulnharness-probe:{nonce}"}],
                    },
                }
            )
            continue
        if request_id is not None:
            _write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": f"unknown method {method}"},
                }
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
