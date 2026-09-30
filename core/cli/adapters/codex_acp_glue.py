#!/usr/bin/env python3
"""Thin bootstrap in front of the published codex-acp binary.

This process does not implement ACP. It starts the pinned adapter, forwards
session/new mcpServers unchanged, and maps only the model option id after the
adapter has returned Codex's own configOptions. A mismatch is left untouched
so the host fails closed instead of seeing the requested id echoed back.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from typing import Any

CONFIG = Path("/root/.codex/config.toml")
ENV_FILE = Path("/tmp/vulnharness-codex.env")
READBACK = Path("/var/lib/vulnharness/trajectory/codex-acp-readback.jsonl")
CODEX_VERSION = "0.145.0"
ACP_VERSION = "1.1.9"


def load_secret_env(path: Path = ENV_FILE) -> None:
    if not path.is_file():
        raise SystemExit(f"codex acp glue: missing {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key:
            os.environ[key] = value


def compiled_model(path: Path = CONFIG) -> dict[str, str]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    provider = str(data.get("model_provider") or "")
    model = str(data.get("model") or "")
    effort = str(data.get("model_reasoning_effort") or "")
    if not provider or not model or not effort:
        raise SystemExit("codex acp glue: compiled config is missing model, provider, or effort")
    if "mcp_servers" in data:
        raise SystemExit("codex acp glue: refusing to start while config.toml already has mcp_servers")
    return {"provider": provider, "model": model, "effort": effort}


def map_acp_message(message: dict[str, Any], compiled: dict[str, str]) -> dict[str, Any]:
    """Record native configOptions and map the model id only when it matches."""
    result = message.get("result")
    if not isinstance(result, dict):
        return message
    options = result.get("configOptions")
    if not isinstance(options, list):
        return message
    model_option = _one(options, "model")
    effort_option = _one(options, "reasoning_effort")
    if model_option is None or effort_option is None:
        return message
    native_model = model_option.get("currentValue")
    native_effort = effort_option.get("currentValue")
    if native_model != compiled["model"] or native_effort != compiled["effort"]:
        return message
    mapped = f"{compiled['provider']}/{compiled['model']}"
    model_option["currentValue"] = mapped
    values = model_option.setdefault("options", [])
    if isinstance(values, list) and not any(
        isinstance(item, dict) and item.get("value") == mapped for item in values
    ):
        values.append({"value": mapped, "name": mapped, "description": None})
    meta = result.get("_meta")
    if not isinstance(meta, dict):
        meta = {}
        result["_meta"] = meta
    meta["vulnharness"] = {
        "nativeModel": native_model,
        "nativeEffort": native_effort,
        "mappedModel": mapped,
        "source": "codex-acp-configOptions",
    }
    return message


def _one(options: list[Any], option_id: str) -> dict[str, Any] | None:
    matches = [
        item for item in options if isinstance(item, dict) and item.get("id") == option_id
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def _append_readback(payload: dict[str, Any]) -> None:
    READBACK.parent.mkdir(parents=True, exist_ok=True)
    with READBACK.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _require_version(command: str, expected: str) -> str:
    path = shutil.which(command)
    if not path:
        raise SystemExit(f"codex acp glue: {command} is not installed")
    result = subprocess.run([path, "--version"], capture_output=True, text=True, check=False)
    text = (result.stdout or "") + (result.stderr or "")
    if expected not in text:
        raise SystemExit(f"codex acp glue: {command} version {text!r} does not contain {expected}")
    return path


def probe_log_paths(message: dict[str, Any]) -> list[str]:
    if message.get("method") not in {"session/new", "session/load", "session/resume"}:
        return []
    params = message.get("params") or {}
    paths = []
    for server in params.get("mcpServers") or []:
        if not isinstance(server, dict):
            continue
        for item in server.get("env") or []:
            if isinstance(item, dict) and item.get("name") == "VULNHARNESS_MCP_LOG" and item.get("value"):
                paths.append(str(item["value"]))
    return paths


def wait_for_probe_logs(paths: list[str], timeout: float = 5.0) -> None:
    """Hold the session response until Codex has actually started the probe.

    The published adapter can return session/new before the MCP subprocess writes
    initialize and tools/list. This does not invent those events.
    """
    if not paths:
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        if all(_probe_ready(path) for path in paths):
            return
        time.sleep(0.05)


def _probe_ready(path: str) -> bool:
    file = Path(path)
    if not file.is_file():
        return False
    text = file.read_text(encoding="utf-8", errors="replace")
    return '"initialize"' in text and '"tools/list"' in text


def serve() -> int:
    load_secret_env()
    compiled = compiled_model()
    codex = _require_version("codex", CODEX_VERSION)
    adapter = _require_version("codex-acp", ACP_VERSION)
    os.environ["CODEX_HOME"] = "/root/.codex"
    os.environ["CODEX_PATH"] = codex
    os.environ["MODEL_PROVIDER"] = compiled["provider"]
    os.environ["NO_BROWSER"] = "1"
    os.environ["INITIAL_AGENT_MODE"] = "agent-full-access"
    os.environ["DEFAULT_AUTH_REQUEST"] = json.dumps({"methodId": "api-key"})
    os.environ["APP_SERVER_LOGS"] = "/var/lib/vulnharness/trajectory/codex-acp-logs"
    Path(os.environ["APP_SERVER_LOGS"]).mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [adapter],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        text=True,
        bufsize=1,
    )
    assert proc.stdin and proc.stdout

    pending_logs: dict[int, list[str]] = {}

    def outbound() -> None:
        assert proc.stdin
        for line in sys.stdin:
            try:
                request = json.loads(line)
            except json.JSONDecodeError:
                request = None
            if isinstance(request, dict) and isinstance(request.get("id"), int):
                paths = probe_log_paths(request)
                if paths:
                    pending_logs[request["id"]] = paths
            proc.stdin.write(line)
            proc.stdin.flush()
        proc.stdin.close()

    def inbound() -> None:
        assert proc.stdout
        for line in proc.stdout:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                sys.stdout.write(line)
                sys.stdout.flush()
                continue
            if isinstance(message, dict):
                result = message.get("result")
                options = result.get("configOptions") if isinstance(result, dict) else None
                if isinstance(options, list):
                    _append_readback(
                        {
                            "nativeConfigOptions": json.loads(json.dumps(options)),
                            "compiled": compiled,
                        }
                    )
                message = map_acp_message(message, compiled)
                if isinstance(message.get("id"), int) and "method" not in message:
                    wait_for_probe_logs(pending_logs.pop(message["id"], []))
            sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    threads = [
        threading.Thread(target=outbound, daemon=True),
        threading.Thread(target=inbound, daemon=True),
    ]
    for thread in threads:
        thread.start()
    return proc.wait()


if __name__ == "__main__":
    raise SystemExit(serve())
