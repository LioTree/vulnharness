"""Experiment identity. Historical four-file readers stay in condition.py."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

LEGACY_SCHEMA = "vulnharness.experiment/v2"
SCHEMA = "vulnharness.experiment/v3"
HASH_LEN = 12
V2_FILES = ("schema", "image", "models", "prompt.md", "skills", "mcp")
# Harness-native system prompts and tool implementations are not independently
# alignable across Pi, Codex, and OpenCode, so they are not a condition factor.
BEHAVIOR_FACTOR = "image-native-not-a-condition-factor"
TOKEN = re.compile(r"^[A-Za-z0-9._-]+$")
EFFORT = re.compile(r"^[A-Za-z0-9._-]+$")
MUTABLE_COMMANDS = frozenset({"npx", "npm", "bunx", "pnpm", "yarn", "pnpx"})
MCP_LOG_ENV = "VULNHARNESS_MCP_LOG"
MCP_LOG_VALUE = re.compile(r"^/[A-Za-z0-9_./-]+$")


class ExperimentError(ValueError):
    """The experiment cannot be represented without changing its contract."""


def canonical_json(value: Any) -> str:
    """Exact condition bytes: sorted keys, no insignificant whitespace, one trailing newline."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"


def _provider_model(value: str, label: str) -> tuple[str, str]:
    text = str(value)
    if not text or text != text.strip() or any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ExperimentError(f"{label} must be a provider/model string")
    provider, separator, model = text.partition("/")
    if not separator or not provider or not model or "/" in model:
        raise ExperimentError(f"{label} must be exactly one provider/model pair")
    if not TOKEN.match(provider) or not TOKEN.match(model):
        raise ExperimentError(f"{label} has an unsupported provider or model token")
    return provider, model


def _effort(value: str, label: str) -> str:
    text = str(value)
    if not EFFORT.match(text):
        raise ExperimentError(f"{label} effort must be a single token")
    return text


def _role(name: str, raw: Any) -> dict[str, Any]:
    if not TOKEN.match(name):
        raise ExperimentError(f"role name must be a token: {name!r}")
    if not isinstance(raw, dict):
        raise ExperimentError(f"role {name} must be an object")
    provider, model = _provider_model(str(raw.get("id") or ""), f"role {name}")
    required = raw.get("required", True)
    if not isinstance(required, bool):
        raise ExperimentError(f"role {name} required must be a boolean")
    return {
        "id": f"{provider}/{model}",
        "effort": _effort(str(raw.get("effort") or ""), f"role {name}"),
        "required": required,
    }


def models_document(main_id: str, main_effort: str, roles: dict[str, Any] | None) -> dict[str, Any]:
    provider, model = _provider_model(main_id, "main model")
    document: dict[str, Any] = {
        "main": {"id": f"{provider}/{model}", "effort": _effort(main_effort, "main")},
        "roles": {},
    }
    for name in sorted((roles or {})):
        document["roles"][name] = _role(name, roles[name])
    return document


def _mcp_server(raw: Any, *, legacy: bool = False) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ExperimentError("MCP server must be an object")
    name = str(raw.get("name") or "")
    if not TOKEN.match(name):
        raise ExperimentError(f"MCP server name must be a token: {name!r}")
    transport = str(raw.get("transport") or "stdio")
    if transport != "stdio":
        raise ExperimentError(
            f"MCP server {name} transport {transport!r} is not supported; only stdio is accepted"
        )
    command = str(raw.get("command") or ("node" if raw.get("source", {}).get("type") == "npm" else ""))
    if not command or any(ord(char) < 32 for char in command):
        raise ExperimentError(f"MCP server {name} needs a command")
    args = raw.get("args") or []
    if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
        raise ExperimentError(f"MCP server {name} args must be a list of strings")
    env_raw = raw.get("env") or []
    if not isinstance(env_raw, list):
        raise ExperimentError(f"MCP server {name} env must be a list")
    env = []
    for item in env_raw:
        if not isinstance(item, dict):
            raise ExperimentError(f"MCP server {name} env entries must be objects")
        key = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if not TOKEN.match(key) or any(ord(char) < 32 for char in value):
            raise ExperimentError(f"MCP server {name} has an invalid env entry")
        if key != MCP_LOG_ENV:
            raise ExperimentError(
                f"MCP server {name} env {key} is not allowed; secretRef is not implemented, "
                "refusing to hash a credential"
            )
        if not MCP_LOG_VALUE.fullmatch(value) or ".." in Path(value).parts:
            raise ExperimentError(
                f"MCP server {name} log path must be an absolute path without secrets"
            )
        env.append({"name": key, "value": value})
    env.sort(key=lambda item: item["name"])
    tools = []
    for item in raw.get("tools") or []:
        if not isinstance(item, dict) or not TOKEN.match(str(item.get("name") or "")):
            raise ExperimentError(f"MCP server {name} has an invalid tool pin")
        schema = item.get("inputSchema")
        if not isinstance(schema, dict):
            raise ExperimentError(f"MCP server {name} tool {item.get('name')} needs an inputSchema")
        tools.append({"name": str(item["name"]), "inputSchema": schema})
    tools.sort(key=lambda item: item["name"])
    pinned = {
        "name": name,
        "transport": "stdio",
        "command": command,
        "args": list(args),
        "env": env,
        "tools": tools,
    }
    digest = raw.get("content_sha256")
    if "source" in raw:
        from cli.mcp_sources import source_spec, validate_lock
        source = source_spec(raw["source"])
        lock = raw.get("lock")
        if source["type"] == "npm" and lock is None:
            # Input is not resolved yet; stage_mcp freezes the lock before hashing.
            pinned["source"] = source
            return pinned
        if lock is not None:
            validate_lock(lock)
        pinned["source"] = source
        pinned["lock"] = lock
        if "prepared_sha256" in raw:
            if not isinstance(raw["prepared_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", raw["prepared_sha256"]):
                raise ExperimentError("MCP prepared tree needs a SHA-256 digest")
            pinned["prepared_sha256"] = raw["prepared_sha256"]
        if legacy:
            pinned["content_sha256"] = hashlib.sha256(canonical_json({"source": source, "lock": lock}).encode()).hexdigest()
        return pinned
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ExperimentError(
            f"MCP server {name} needs content_sha256; unpinned commands are not reproducible"
        )
    if command in MUTABLE_COMMANDS or any("@latest" in arg or arg in MUTABLE_COMMANDS for arg in args):
        raise ExperimentError(
            f"MCP server {name} uses an unpinned package command; packaged MCP dependencies are not settled"
        )
    pinned["content_sha256"] = digest
    return pinned


def mcp_document(servers: list[Any] | None, *, legacy: bool = False) -> dict[str, Any]:
    pinned = [_mcp_server(item, legacy=legacy) for item in (servers or [])]
    names = [item["name"] for item in pinned]
    if len(names) != len(set(names)):
        raise ExperimentError("MCP server names must be unique")
    pinned.sort(key=lambda item: item["name"])
    return {"servers": pinned}


def reject_behavior(value: Any) -> None:
    if value not in (None, {}, ""):
        raise ExperimentError(
            "agent behavior config is not an independently alignable factor in "
            f"{SCHEMA}; harness-native prompts and tools stay in the image factor"
        )


def condition_bodies_v2(
    *,
    image: str,
    models: dict[str, Any],
    prompt: str,
    skills: str,
    mcp: dict[str, Any],
    schema: str = SCHEMA,
) -> dict[str, str]:
    if not image or image != image.strip() or "\n" in image:
        raise ExperimentError("image must be a single-line tag")
    prompt_body = prompt if prompt.endswith("\n") or prompt == "" else prompt + "\n"
    skills_body = skills if skills.endswith("\n") or skills == "" else skills + "\n"
    if "{{" in prompt_body and "}}" in prompt_body:
        raise ExperimentError(
            "harness task templates are not expanded; put the literal prompt in prompt.md"
        )
    return {
        "schema": schema + "\n",
        "image": image + "\n",
        "models": canonical_json(models),
        "prompt.md": prompt_body,
        "skills": skills_body,
        "mcp": canonical_json(mcp_condition(mcp) if schema == SCHEMA else mcp),
    }


def condition_id_v2(files: dict[str, str]) -> str:
    missing = [name for name in V2_FILES if name not in files]
    if missing:
        raise ExperimentError(f"condition is missing {', '.join(missing)}")
    digest = hashlib.sha256()
    for name in V2_FILES:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[name].encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()[:HASH_LEN]


def acp_mcp_servers(mcp: dict[str, Any]) -> list[dict[str, Any]]:
    """ACP session/new mcpServers. Empty is valid. No extra servers are added."""
    servers = []
    for item in mcp.get("servers") or []:
        servers.append(
            {
                "name": item["name"],
                "command": item["command"],
                "args": list(item.get("args") or []),
                "env": list(item.get("env") or []),
            }
        )
    return servers


def split_model(model_id: str) -> tuple[str, str]:
    provider, _, model = model_id.partition("/")
    return provider, model


def write_condition_v2(directory: Path, files: dict[str, str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in V2_FILES:
        (directory / name).write_text(files[name], encoding="utf-8")


def read_condition_v2(directory: Path) -> dict[str, str]:
    return {name: (directory / name).read_text(encoding="utf-8") for name in V2_FILES}


def is_v2_condition(directory: Path) -> bool:
    schema = directory / "schema"
    return schema.is_file() and schema.read_text(encoding="utf-8").strip() in {SCHEMA, LEGACY_SCHEMA}


def load_providers(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ExperimentError(f"provider transport not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    providers = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(providers, dict) or not providers:
        raise ExperimentError("providers.json needs a providers object")
    cleaned = {}
    for name, raw in providers.items():
        if not TOKEN.match(str(name)) or not isinstance(raw, dict):
            raise ExperimentError(f"invalid provider transport entry: {name!r}")
        base_url = str(raw.get("base_url") or "")
        wire = str(raw.get("wire") or "")
        if not base_url.startswith(("http://", "https://")) or not wire:
            raise ExperimentError(f"provider {name} needs base_url and wire")
        cleaned[str(name)] = {"base_url": base_url, "wire": wire}
    return cleaned


def parse_role(spec: str) -> tuple[str, dict[str, Any]]:
    name, separator, rest = spec.partition("=")
    model, effort_sep, effort = rest.rpartition(":")
    if not separator or not effort_sep or not name or not model or not effort:
        raise ExperimentError("role must be name=provider/model:effort")
    return name, {"id": model, "effort": effort, "required": True}


def pin_mcp(document: dict[str, Any], *, legacy: bool = False) -> dict[str, Any]:
    """Hash MCP server bytes already present. Host paths are not part of the pin."""
    return mcp_document(document.get("servers") or [], legacy=legacy)


def mcp_condition(document: dict[str, Any]) -> dict[str, Any]:
    """Declared MCP identity only; installation receipts stay on the run."""
    servers = []
    for raw in document.get("servers") or []:
        if "source" not in raw:
            raise ExperimentError("new MCP conditions require an npm or Git source; local scripts are historical only")
        item = dict(raw)
        for key in ("content_sha256", "prepared_sha256", "_prepared_dir", "content_path"):
            item.pop(key, None)
        servers.append(item)
    return {"servers": servers}
