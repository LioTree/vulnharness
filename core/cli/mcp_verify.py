"""Verify an MCP server actually connected. Agent advertisements are not evidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cli.experiment import ExperimentError, canonical_json


class McpVerificationError(ExperimentError):
    """The pinned MCP server did not connect or did not list the pinned tools."""


def load_log(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise McpVerificationError(f"MCP log is not JSON: {path}") from exc
        if isinstance(item, dict):
            rows.append(item)
    return rows


def probe_log_offset(path: Path) -> int:
    """Byte-stable event count. Verification must ignore events already on disk."""
    return len(load_log(path))


def verify_probe_log(
    path: Path,
    expected_tools: list[dict[str, Any]],
    *,
    offset: int = 0,
    server: str | None = None,
    token: str | None = None,
) -> list[dict[str, Any]]:
    rows = load_log(path)
    if offset < 0 or offset > len(rows):
        raise McpVerificationError(f"MCP log offset {offset} is outside {path}")
    fresh = rows[offset:]
    if server is not None:
        fresh = [row for row in fresh if row.get("server") == server]
    if token is not None:
        fresh = [row for row in fresh if row.get("token") == token]
    if not any(row.get("event") == "initialize" for row in fresh):
        raise McpVerificationError(
            f"MCP server was not initialized in this session; log {path} has no new initialize event after offset {offset}"
        )
    listed = [row for row in fresh if row.get("event") == "tools/list"]
    if not listed:
        raise McpVerificationError(f"MCP server did not serve tools/list in this session; log {path}")
    last = listed[-1]
    if "listed_tools" in last:
        actual = [{"name": item["name"], "inputSchema": item["inputSchema"]} for item in last["listed_tools"]]
        if expected_tools and canonical_json(sorted(actual, key=lambda t: t["name"])) != canonical_json(sorted(expected_tools, key=lambda t: t["name"])):
            raise McpVerificationError("MCP tool schemas do not match the frozen tool list")
        return fresh
    names = last.get("tools")
    expected_names = [item["name"] for item in expected_tools]
    if names != expected_names:
        raise McpVerificationError(
            f"MCP tools/list {names!r} != pinned {expected_names!r}"
        )
    schema = last.get("schema")
    if expected_tools:
        expected = expected_tools[0]["inputSchema"]
        if canonical_json(schema) != canonical_json(expected):
            raise McpVerificationError("MCP tool inputSchema does not match the pinned schema")
    return fresh
