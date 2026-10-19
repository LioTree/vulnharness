"""Experiment identity. Historical four-file readers stay in condition.py."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

LEGACY_SCHEMA = "vulnharness.experiment/v2"
SCHEMA = "vulnharness.experiment/v3"  # CLI and experiment-file/v1 default.
CAPACITY_SCHEMA = "vulnharness.experiment/v4"
STRICT_SCHEMA = "vulnharness.experiment/v5"
CURRENT_SCHEMAS = frozenset({SCHEMA, CAPACITY_SCHEMA, STRICT_SCHEMA})
SAVED_SCHEMAS = frozenset({LEGACY_SCHEMA, SCHEMA, CAPACITY_SCHEMA, STRICT_SCHEMA})
V2_FILES = ("schema", "image", "models", "prompt.md", "skills", "mcp")
# Harness-native system prompts and tool implementations are not independently
# alignable across Pi, Codex, and OpenCode, so they are not a condition factor.
BEHAVIOR_FACTOR = "image-native-not-a-condition-factor"
TOKEN = re.compile(r"^[A-Za-z0-9._-]+$")
STRICT_MODEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._:/@+-]*[A-Za-z0-9])?$")
EFFORT = re.compile(r"^[A-Za-z0-9._-]+$")
MUTABLE_COMMANDS = frozenset({"npx", "npm", "bunx", "pnpm", "yarn", "pnpx"})
MCP_LOG_ENV = "VULNHARNESS_MCP_LOG"
MCP_LOG_VALUE = re.compile(r"^/[A-Za-z0-9_./-]+$")


class ExperimentError(ValueError):
    """The experiment cannot be represented without changing its contract."""


def canonical_json(value: Any) -> str:
    """Exact condition bytes: sorted keys, no insignificant whitespace, one trailing newline."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"


def loads_strict_json(text: str) -> Any:
    """Parse JSON and reject duplicate keys. Last-wins is not a saved-record fallback."""
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ExperimentError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        return json.loads(text, object_pairs_hook=pairs)
    except ExperimentError:
        raise
    except json.JSONDecodeError as exc:
        raise ExperimentError(f"invalid JSON: {exc}") from exc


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


def model_capacity(raw: Any, label: str) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise ExperimentError(f"{label}.capacity must be an object")
    keys = {"context_tokens"}
    if set(raw) != keys:
        raise ExperimentError(f"{label}.capacity requires exactly context_tokens; output limits remain harness-native")
    for key in sorted(keys):
        if type(raw[key]) is not int or raw[key] <= 0:
            raise ExperimentError(f"{label}.capacity.{key} must be a positive integer")
    return {key: raw[key] for key in sorted(keys)}


def _role(name: str, raw: Any, *, capacity_required: bool = False) -> dict[str, Any]:
    if not TOKEN.match(name):
        raise ExperimentError(f"role name must be a token: {name!r}")
    if capacity_required and name != "subagent":
        raise ExperimentError("experiment/v4 supports only the subagent role")
    if not isinstance(raw, dict):
        raise ExperimentError(f"role {name} must be an object")
    allowed = {"id", "effort", "required"} | ({"capacity"} if capacity_required else set())
    if set(raw) - allowed:
        raise ExperimentError(f"role {name} has unsupported keys: {', '.join(sorted(set(raw) - allowed))}")
    provider, model = _provider_model(str(raw.get("id") or ""), f"role {name}")
    required = raw.get("required", True)
    if not isinstance(required, bool):
        raise ExperimentError(f"role {name} required must be a boolean")
    if capacity_required and required is not True:
        raise ExperimentError("experiment/v4 subagent.required must be true")
    return {
        "id": f"{provider}/{model}",
        "effort": _effort(str(raw.get("effort") or ""), f"role {name}"),
        "required": required,
        **({"capacity": model_capacity(raw.get("capacity"), f"role {name}")} if capacity_required else {}),
    }


def models_document(
    main_id: str, main_effort: str, roles: dict[str, Any] | None,
    *, main_capacity: Any = None, capacity_required: bool = False,
) -> dict[str, Any]:
    provider, model = _provider_model(main_id, "main model")
    document: dict[str, Any] = {
        "main": {"id": f"{provider}/{model}", "effort": _effort(main_effort, "main")},
        "roles": {},
    }
    if capacity_required:
        document["main"]["capacity"] = model_capacity(main_capacity, "main")
    elif main_capacity is not None:
        raise ExperimentError("main capacity is unsupported without experiment/v4")
    capacities = {document["main"]["id"]: document["main"].get("capacity")}
    for name in sorted((roles or {})):
        role = _role(name, roles[name], capacity_required=capacity_required)
        if capacity_required and role["id"] in capacities and capacities[role["id"]] != role["capacity"]:
            raise ExperimentError(f"conflicting capacity for model {role['id']}")
        capacities[role["id"]] = role.get("capacity")
        document["roles"][name] = role
    return document


def _capacity_index(models: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Map a full model ID to its one declared window. Conflicts fail closed."""
    if not isinstance(models, dict) or not isinstance(models.get("main"), dict):
        raise ExperimentError("saved v4 models are missing main")
    roles = models.get("roles") or {}
    if not isinstance(roles, dict):
        raise ExperimentError("saved v4 roles must be an object")
    found: dict[str, dict[str, int]] = {}
    slots = [("main", models["main"])]
    for name, role in roles.items():
        if not isinstance(role, dict):
            raise ExperimentError(f"saved v4 role {name} must be an object")
        slots.append((str(name), role))
    for label, slot in slots:
        model_id = str(slot.get("id") or "")
        if not model_id:
            raise ExperimentError(f"saved v4 {label} is missing a model id")
        if "capacity" not in slot:
            raise ExperimentError(
                f"model {model_id} has no declared context window in this v4 run; "
                "pass an experiment-file instead of guessing a window"
            )
        capacity = model_capacity(slot.get("capacity"), label)
        previous = found.get(model_id)
        if previous is not None and previous != capacity:
            raise ExperimentError(f"conflicting capacity for model {model_id}")
        found[model_id] = capacity
    return found


def derive_v4_models(
    snapshot_models: dict[str, Any],
    *,
    model: str,
    effort: str,
    role_specs: list[str] | None,
) -> dict[str, Any]:
    """Keep v4 and inherit windows by exact model ID. Never invent a window."""
    found = _capacity_index(snapshot_models)

    def inherit(model_id: str) -> dict[str, int]:
        if model_id not in found:
            raise ExperimentError(
                f"model {model_id} has no declared context window in this v4 run; "
                "pass an experiment-file instead of guessing a window"
            )
        return found[model_id]

    provider, model_name = _provider_model(model, "main model")
    main_id = f"{provider}/{model_name}"
    if role_specs is None:
        roles: dict[str, Any] = {}
        for name, role in (snapshot_models.get("roles") or {}).items():
            role_provider, role_name = _provider_model(str(role.get("id") or ""), f"role {name}")
            role_id = f"{role_provider}/{role_name}"
            copied = {
                "id": role_id,
                "effort": role.get("effort"),
                "capacity": inherit(role_id),
            }
            if "required" in role:
                copied["required"] = role["required"]
            roles[str(name)] = copied
    else:
        roles = {}
        for spec in role_specs:
            name, parsed = parse_role(spec)
            if name in roles:
                raise ExperimentError(f"duplicate role {name}")
            role_provider, role_name = _provider_model(parsed["id"], f"role {name}")
            role_id = f"{role_provider}/{role_name}"
            roles[name] = {
                "id": role_id,
                "effort": parsed["effort"],
                "required": True,
                "capacity": inherit(role_id),
            }
    return models_document(
        main_id, effort, roles, main_capacity=inherit(main_id), capacity_required=True,
    )


def _strict_model(value: Any, label: str) -> str:
    text = str(value)
    if not text or text != text.strip() or any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ExperimentError(f"{label} must be a non-empty model name")
    if not STRICT_MODEL.fullmatch(text):
        raise ExperimentError(f"{label} has an unsupported model character")
    return text


def strict_models_document(
    main_model: str,
    main_effort: str,
    roles: dict[str, Any] | None,
    *,
    main_capacity: Any,
    provider: dict[str, str],
) -> dict[str, Any]:
    """v5 model identity: declared upstream provider + model/effort/context.

    The local route alias and the dial URL are execution transport, not
    condition identity, and are deliberately absent here.
    """
    provider_document = {
        "upstream_base_url": str(provider.get("upstream_base_url") or ""),
        "wire": str(provider.get("wire") or ""),
    }
    if set(provider_document) != {"upstream_base_url", "wire"} or not all(provider_document.values()):
        raise ExperimentError("v5 provider requires upstream_base_url and wire")
    document: dict[str, Any] = {
        "provider": provider_document,
        "main": {
            "model": _strict_model(main_model, "main model"),
            "effort": _effort(main_effort, "main"),
            "capacity": model_capacity(main_capacity, "main"),
        },
        "roles": {},
    }
    capacities = {document["main"]["model"]: document["main"]["capacity"]}
    for name in sorted((roles or {})):
        if not TOKEN.match(name):
            raise ExperimentError(f"role name must be a token: {name!r}")
        if name != "subagent":
            raise ExperimentError("experiment/v5 supports only the subagent role")
        raw = roles[name]
        if not isinstance(raw, dict):
            raise ExperimentError(f"role {name} must be an object")
        allowed = {"model", "effort", "required", "capacity"}
        if set(raw) - allowed:
            raise ExperimentError(f"role {name} has unsupported keys: {', '.join(sorted(set(raw) - allowed))}")
        if raw.get("required") is not True:
            raise ExperimentError("experiment/v5 subagent.required must be true")
        slot = {
            "model": _strict_model(raw.get("model") or "", f"role {name}"),
            "effort": _effort(str(raw.get("effort") or ""), f"role {name}"),
            "required": True,
            "capacity": model_capacity(raw.get("capacity"), f"role {name}"),
        }
        previous = capacities.get(slot["model"])
        if previous is not None and previous != slot["capacity"]:
            raise ExperimentError(f"conflicting capacity for model {slot['model']}")
        capacities[slot["model"]] = slot["capacity"]
        document["roles"][name] = slot
    return document


def _strict_capacity_index(models: dict[str, Any]) -> dict[str, dict[str, int]]:
    provider = models.get("provider") if isinstance(models, dict) else None
    if not isinstance(provider, dict) or provider.get("wire") not in {"responses", "chat_completions"}:
        raise ExperimentError("saved v5 models are missing the provider contract")
    main = models.get("main")
    if not isinstance(main, dict):
        raise ExperimentError("saved v5 models are missing main")
    slots = [("main", main), *((models.get("roles") or {}).items())]
    found: dict[str, dict[str, int]] = {}
    for label, slot in slots:
        if not isinstance(slot, dict):
            raise ExperimentError(f"saved v5 {label} must be an object")
        model = _strict_model(slot.get("model") or "", f"saved v5 {label}")
        capacity = model_capacity(slot.get("capacity"), label)
        previous = found.get(model)
        if previous is not None and previous != capacity:
            raise ExperimentError(f"conflicting capacity for model {model}")
        found[model] = capacity
    return found


def derive_v5_models(
    snapshot_models: dict[str, Any],
    *,
    model: str,
    effort: str,
    role_specs: list[str] | None,
) -> dict[str, Any]:
    """Keep v5 provider identity and inherit windows by exact model name."""
    found = _strict_capacity_index(snapshot_models)
    provider = snapshot_models.get("provider")
    if not isinstance(provider, dict):
        raise ExperimentError("saved v5 models are missing provider identity")

    def inherit(name: str) -> dict[str, int]:
        if name not in found:
            raise ExperimentError(
                f"model {name} has no declared context window in this v5 run; "
                "pass an experiment-file instead of guessing a window"
            )
        return found[name]

    main_model = _strict_model(model, "main model")
    if role_specs is None:
        roles: dict[str, Any] = {}
        for name, role in (snapshot_models.get("roles") or {}).items():
            role_model = _strict_model(role.get("model") or "", f"role {name}")
            roles[str(name)] = {
                "model": role_model,
                "effort": role.get("effort"),
                "required": True,
                "capacity": inherit(role_model),
            }
    else:
        roles = {}
        for spec in role_specs:
            name, parsed = parse_role(spec)
            if name in roles:
                raise ExperimentError(f"duplicate role {name}")
            role_model = _strict_model(parsed["id"], f"role {name}")
            roles[name] = {
                "model": role_model,
                "effort": parsed["effort"],
                "required": True,
                "capacity": inherit(role_model),
            }
    return strict_models_document(
        main_model, effort, roles, main_capacity=inherit(main_model), provider=provider,
    )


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
        "mcp": canonical_json(mcp_condition(mcp) if schema in CURRENT_SCHEMAS else mcp),
    }


def condition_id_v2(files: dict[str, str]) -> str:
    missing = [name for name in V2_FILES if name not in files]
    if missing:
        raise ExperimentError(f"condition is missing {', '.join(missing)}")
    from cli.condition import hash_condition
    return hash_condition(files, V2_FILES)


def write_condition_v2(directory: Path, files: dict[str, str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in V2_FILES:
        (directory / name).write_text(files[name], encoding="utf-8")


def read_condition_v2(directory: Path) -> dict[str, str]:
    from cli.condition import read_condition_files
    return read_condition_files(directory, V2_FILES)


def is_v2_condition(directory: Path) -> bool:
    schema = directory / "schema"
    return schema.is_file() and schema.read_text(encoding="utf-8").strip() in {*CURRENT_SCHEMAS, LEGACY_SCHEMA}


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
        raise ExperimentError("role must be name=model:effort (a v3/v4 model may include provider/)")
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
