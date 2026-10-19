"""Strict user-authored input for the experiment contract.

The input file is a convenience layer, not a condition schema. It compiles to
the six condition files and keeps provider transport outside that
hash. Native credentials and cross-harness agent behavior are deliberately not
accepted here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from typing import Any

from cli.experiment import (
    CAPACITY_SCHEMA, SCHEMA, STRICT_SCHEMA, STRICT_MODEL, ExperimentError,
    model_capacity, models_document, pin_mcp, strict_models_document,
)

FILE_SCHEMA = "vulnharness.experiment-file/v1"
CAPACITY_FILE_SCHEMA = "vulnharness.experiment-file/v2"
STRICT_FILE_SCHEMA = "vulnharness.experiment-file/v3"
_TOKEN = re.compile(r"^[A-Za-z0-9._-]+$")
_ROOT_KEYS = {
    "schema",
    "image",
    "models",
    "prompt_file",
    "skills",
    "mcp",
    "providers",
}


@dataclass(frozen=True)
class ExperimentFile:
    path: Path
    raw: bytes
    image: str
    models: dict[str, Any]
    prompt: str
    prompt_path: Path
    skills: tuple[str, ...]
    mcp: dict[str, Any]
    providers: dict[str, dict[str, str]]
    environment: dict[str, Any] = field(default_factory=dict)
    schema: str = FILE_SCHEMA

    @property
    def condition_schema(self) -> str:
        if self.schema == STRICT_FILE_SCHEMA:
            return STRICT_SCHEMA
        return CAPACITY_SCHEMA if self.schema == CAPACITY_FILE_SCHEMA else SCHEMA


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ExperimentError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ExperimentError(f"non-standard JSON numeric constant is not allowed: {value}")


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ExperimentError(f"{label} must be a JSON object")
    return value


def _keys(
    value: dict[str, Any],
    *,
    required: set[str],
    optional: set[str] = frozenset(),
    label: str,
) -> None:
    missing = sorted(required - value.keys())
    extra = sorted(value.keys() - required - optional)
    if missing:
        raise ExperimentError(f"{label} is missing {', '.join(missing)}")
    if extra:
        if "agents" in extra or "behavior" in extra:
            raise ExperimentError(
                "portable agent behavior is not defined by the experiment schemas; "
                "roles only pin the existing required child model/effort slot"
            )
        if "credentials" in extra:
            raise ExperimentError(
                "credentials are not accepted in an experiment file; configure them in the "
                "shared auth.json"
            )
        raise ExperimentError(f"{label} has unsupported keys: {', '.join(extra)}")


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ExperimentError(f"{label} must be a non-empty trimmed string")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ExperimentError(f"{label} contains control characters")
    return value


def _relative_file(raw: Any, *, base: Path, label: str) -> Path:
    text = _text(raw, label)
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = base / path
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ExperimentError(f"{label} does not exist: {path}") from exc
    if not resolved.is_file():
        raise ExperimentError(f"{label} is not a file: {resolved}")
    return resolved


def _skill_source(raw: Any, *, base: Path) -> str:
    text = _text(raw, "skills entry")
    if text.startswith("git@"):
        if any(char in text for char in "?#") or ":" not in text.partition("@")[2]:
            raise ExperimentError("SSH skill URLs must not contain query or fragment data")
        return text
    parsed = urlsplit(text)
    if parsed.scheme in {"http", "https", "ssh", "file"}:
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ExperimentError("skill URLs must not embed credentials, query, or fragment data")
        if parsed.scheme == "file":
            if parsed.netloc not in {"", "localhost"} or not parsed.path.startswith("/"):
                raise ExperimentError("file skill URLs must name an absolute local path")
        elif not parsed.hostname:
            raise ExperimentError("remote skill URL has no host")
        return text
    if parsed.scheme:
        raise ExperimentError(f"unsupported skill source scheme: {parsed.scheme}")
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = base / path
    return str(path.resolve())


def _models(raw: Any, *, capacity_required: bool = False) -> dict[str, Any]:
    data = _object(raw, "models")
    _keys(data, required={"main"}, optional={"roles"}, label="models")
    main = _object(data["main"], "models.main")
    capacity_keys = {"capacity"} if capacity_required else set()
    _keys(main, required={"id", "effort"} | capacity_keys, label="models.main")
    main_id = _text(main["id"], "models.main.id")
    main_effort = _text(main["effort"], "models.main.effort")

    raw_roles = data.get("roles", {})
    roles_obj = _object(raw_roles, "models.roles")
    if set(roles_obj) - {"subagent"}:
        raise ExperimentError(
            "experiment files support only the single 'subagent' model/effort role"
        )
    roles: dict[str, Any] = {}
    if "subagent" in roles_obj:
        role = _object(roles_obj["subagent"], "models.roles.subagent")
        _keys(
            role,
            required={"id", "effort", "required"} | capacity_keys,
            label="models.roles.subagent",
        )
        if role["required"] is not True:
            raise ExperimentError("models.roles.subagent.required must be true")
        roles["subagent"] = {
            "id": _text(role["id"], "models.roles.subagent.id"),
            "effort": _text(role["effort"], "models.roles.subagent.effort"),
            "required": True,
            **({"capacity": role["capacity"]} if capacity_required else {}),
        }

    models = models_document(
        main_id, main_effort, roles,
        main_capacity=main.get("capacity"), capacity_required=capacity_required,
    )
    providers = {models["main"]["id"].partition("/")[0]}
    providers.update(role["id"].partition("/")[0] for role in models["roles"].values())
    if len(providers) != 1:
        raise ExperimentError("image adapters require main and child roles to use one provider")
    return models


def _provider_transport(raw: Any, models: dict[str, Any]) -> dict[str, dict[str, str]]:
    data = _object(raw, "providers")
    model_providers = {
        models["main"]["id"].partition("/")[0],
        *(role["id"].partition("/")[0] for role in models["roles"].values()),
    }
    if set(data) != model_providers:
        missing = sorted(model_providers - data.keys())
        extra = sorted(data.keys() - model_providers)
        details = []
        if missing:
            details.append("missing " + ", ".join(missing))
        if extra:
            details.append("unused " + ", ".join(extra))
        raise ExperimentError("providers must exactly cover model providers (" + "; ".join(details) + ")")
    result: dict[str, dict[str, str]] = {}
    for name, raw_entry in data.items():
        if not _TOKEN.fullmatch(name):
            raise ExperimentError(f"invalid provider name: {name!r}")
        entry = _object(raw_entry, f"providers.{name}")
        _keys(entry, required={"base_url", "wire"}, optional={"gateway"}, label=f"providers.{name}")
        base_url = _text(entry["base_url"], f"providers.{name}.base_url")
        try:
            parsed = urlsplit(base_url)
            parsed.port  # Validate malformed/out-of-range explicit ports.
        except ValueError as exc:
            raise ExperimentError(f"providers.{name}.base_url is not a valid URL") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or any(char.isspace() for char in base_url)
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ExperimentError(
                f"providers.{name}.base_url must be an http(s) URL without credentials, query, or fragment"
            )
        wire = _text(entry["wire"], f"providers.{name}.wire")
        if wire != "responses":
            raise ExperimentError(
                f"provider wire {wire!r} is unsupported by the adapters; expected 'responses'"
            )
        result[name] = {"base_url": base_url, "wire": wire}
        if "gateway" in entry:
            gateway = _object(entry["gateway"], f"providers.{name}.gateway")
            _keys(gateway, required={"name", "version", "routing"}, label=f"providers.{name}.gateway")
            result[name]["gateway"] = {key: _text(value, f"gateway.{key}") for key, value in gateway.items()}
    return result


def _strict_models(raw: Any) -> dict[str, Any]:
    """Parse v5 model slots. Provider identity is parsed separately from providers."""
    data = _object(raw, "models")
    _keys(data, required={"main"}, optional={"roles"}, label="models")
    main = _object(data["main"], "models.main")
    _keys(main, required={"model", "effort", "capacity"}, label="models.main")
    model = _text(main["model"], "models.main.model")
    if not STRICT_MODEL.fullmatch(model):
        raise ExperimentError("models.main.model has an unsupported model character")
    parsed_main = {
        "model": model,
        "effort": _text(main["effort"], "models.main.effort"),
        "capacity": model_capacity(main["capacity"], "models.main"),
    }
    raw_roles = data.get("roles", {})
    roles_obj = _object(raw_roles, "models.roles")
    if set(roles_obj) - {"subagent"}:
        raise ExperimentError("experiment files support only the single 'subagent' model/effort role")
    roles: dict[str, Any] = {}
    if "subagent" in roles_obj:
        role = _object(roles_obj["subagent"], "models.roles.subagent")
        _keys(role, required={"model", "effort", "required", "capacity"}, label="models.roles.subagent")
        if role["required"] is not True:
            raise ExperimentError("models.roles.subagent.required must be true")
        role_model = _text(role["model"], "models.roles.subagent.model")
        if not STRICT_MODEL.fullmatch(role_model):
            raise ExperimentError("models.roles.subagent.model has an unsupported model character")
        roles["subagent"] = {
            "model": role_model,
            "effort": _text(role["effort"], "models.roles.subagent.effort"),
            "required": True,
            "capacity": model_capacity(role["capacity"], "models.roles.subagent"),
        }
    return {"main": parsed_main, "roles": roles}


_PRIVATE_SUFFIXES = (
    "localhost", "local", "internal", "lan", "corp", "home.arpa",
    "test", "example", "invalid", "onion", "arpa", "alt", "intranet", "localdomain",
)


def _public_host(host: str) -> bool:
    """Reject IP literals, shorthand IPv4, private/special-use names and bad labels."""
    host = host.lower().rstrip(".")
    if not host or ":" in host or host.startswith("[") or host.endswith("]"):
        return False
    labels = host.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    for label in labels:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label):
            return False
    # WHATWG parsers treat 127.1, 0x7f.0.0.1 and 0177.0.0.1 as IPv4.
    if all(re.fullmatch(r"(?:0[xX][0-9a-fA-F]+|[0-9]+)", label) for label in labels):
        return False
    if re.fullmatch(r"(?:0[xX][0-9a-fA-F]+|[0-9]+)", labels[-1]):
        return False
    if host in _PRIVATE_SUFFIXES or any(host.endswith("." + suffix) for suffix in _PRIVATE_SUFFIXES):
        return False
    return True


def _endpoint_identity(raw: Any, label: str, *, public_https: bool = False) -> str:
    """Normalize a dial or declared endpoint without DNS or transport inference."""
    text = _text(raw, label)
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError as exc:
        raise ExperimentError(f"{label} is not a valid URL") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "?" in text
        or "#" in text
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in text)
        or port == 0
    ):
        raise ExperimentError(
            f"{label} must be an http(s) URL without credentials, query, fragment, or control characters"
        )
    host = parsed.hostname.lower().rstrip(".")
    if public_https:
        if parsed.scheme != "https":
            raise ExperimentError(f"{label} must use https")
        if not _public_host(host):
            raise ExperimentError(f"{label} must use a public DNS hostname")
    default = {"http": 80, "https": 443}[parsed.scheme]
    netloc = host if port in (None, default) else f"{host}:{port}"
    path = (parsed.path or "").rstrip("/")
    if any(segment in {".", ".."} for segment in path.split("/")):
        raise ExperimentError(f"{label} path must not contain dot segments")
    return urlunsplit((parsed.scheme, netloc, path, "", ""))


def _public_https_url(raw: Any, label: str) -> str:
    return _endpoint_identity(raw, label, public_https=True)

def _strict_provider_transport(raw: Any) -> dict[str, dict[str, Any]]:
    data = _object(raw, "providers")
    if len(data) != 1:
        raise ExperimentError("experiment-file/v3 requires exactly one provider entry")
    alias, raw_entry = next(iter(data.items()))
    if not isinstance(alias, str) or not _TOKEN.fullmatch(alias):
        raise ExperimentError(f"invalid provider name: {alias!r}")
    entry = _object(raw_entry, f"providers.{alias}")
    _keys(entry, required={"base_url", "wire", "upstream_base_url"}, optional={"gateway"}, label=f"providers.{alias}")
    base_url = _text(entry["base_url"], f"providers.{alias}.base_url")
    dial_identity = _endpoint_identity(base_url, f"providers.{alias}.base_url")
    wire = _text(entry["wire"], f"providers.{alias}.wire")
    if wire not in {"responses", "chat_completions"}:
        raise ExperimentError(
            f"provider wire {wire!r} is unsupported; expected 'responses' or 'chat_completions'"
        )
    upstream = _public_https_url(
        entry["upstream_base_url"], f"providers.{alias}.upstream_base_url"
    )
    result: dict[str, Any] = {
        "base_url": base_url,
        "wire": wire,
        "upstream_base_url": upstream,
    }
    gateway = None
    if "gateway" in entry:
        gateway = _object(entry["gateway"], f"providers.{alias}.gateway")
        _keys(gateway, required={"name", "version"}, label=f"providers.{alias}.gateway")
        result["gateway"] = {
            key: _text(gateway[key], f"providers.{alias}.gateway.{key}")
            for key in ("name", "version")
        }
    if dial_identity != upstream and gateway is None:
        raise ExperimentError(
            f"providers.{alias}.gateway is required when base_url differs from upstream_base_url"
        )
    return {alias: result}


def _mcp(raw: Any, *, base: Path) -> dict[str, Any]:
    data = _object(raw, "mcp")
    _keys(data, required=set(), optional={"servers"}, label="mcp")
    servers = data.get("servers", [])
    if not isinstance(servers, list):
        raise ExperimentError("mcp.servers must be a list")
    resolved_servers = []
    for index, raw_server in enumerate(servers):
        label = f"mcp.servers[{index}]"
        server = _object(raw_server, label)
        _keys(
            server,
            required={"name", "source"},
            optional={"transport", "args", "env", "tools", "lock", "command"},
            label=label,
        )
        item = dict(server)
        resolved_servers.append(item)
    # Reuse the condition schema validation, including environment allowlist,
    # pinned content hashes, tool schemas and stdio-only transport.
    pin_mcp({"servers": resolved_servers})
    return {"servers": resolved_servers}


def load_experiment_file(path: Path) -> ExperimentFile:
    source = path.expanduser().resolve()
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise ExperimentError(f"cannot read experiment file {source}: {exc}") from exc
    try:
        text = raw.decode("utf-8")
        data = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExperimentError(f"experiment file must be UTF-8 JSON: {source}") from exc
    data = _object(data, "experiment file")
    _keys(data, required=_ROOT_KEYS, optional={"environment"}, label="experiment file")
    if data["schema"] not in (FILE_SCHEMA, CAPACITY_FILE_SCHEMA, STRICT_FILE_SCHEMA):
        raise ExperimentError(
            "experiment file schema must be "
            f"{FILE_SCHEMA!r}, {CAPACITY_FILE_SCHEMA!r}, or {STRICT_FILE_SCHEMA!r}; "
            f"got {data['schema']!r}"
        )
    image = _text(data["image"], "image")
    if "\n" in image or "\r" in image:
        raise ExperimentError("image must be a single-line local image tag")
    if data["schema"] == STRICT_FILE_SCHEMA:
        slots = _strict_models(data["models"])
        providers = _strict_provider_transport(data["providers"])
        alias, transport = next(iter(providers.items()))
        models = strict_models_document(
            slots["main"]["model"], slots["main"]["effort"], slots["roles"],
            main_capacity=slots["main"]["capacity"], provider=transport,
        )
    else:
        models = _models(data["models"], capacity_required=data["schema"] == CAPACITY_FILE_SCHEMA)
        providers = _provider_transport(data["providers"], models)
    prompt_path = _relative_file(data["prompt_file"], base=source.parent, label="prompt_file")
    try:
        prompt = prompt_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ExperimentError(f"prompt_file is not UTF-8: {prompt_path}") from exc
    raw_skills = data["skills"]
    if not isinstance(raw_skills, list):
        raise ExperimentError("skills must be a list of Git URLs or local checkouts")
    skills = tuple(_skill_source(item, base=source.parent) for item in raw_skills)
    if len(skills) != len(set(skills)):
        raise ExperimentError("skills entries must be unique")
    mcp = _mcp(data["mcp"], base=source.parent)
    environment = _object(data.get("environment", {}), "environment")
    _keys(environment, required=set(), optional={"runtime", "extra_hosts", "mounts"}, label="environment")
    if "runtime" in environment:
        _text(environment["runtime"], "environment.runtime")
    for key in ("extra_hosts", "mounts"):
        if key in environment and (not isinstance(environment[key], list) or any(not isinstance(item, str) for item in environment[key])):
            raise ExperimentError(f"environment.{key} must be a list of strings")
    return ExperimentFile(
        path=source,
        raw=raw,
        image=image,
        models=models,
        prompt=prompt,
        prompt_path=prompt_path,
        skills=skills,
        mcp=mcp,
        providers=providers,
        environment=environment,
        schema=data["schema"],
    )
