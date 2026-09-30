"""Strict user-authored input for the already-defined v2 experiment contract.

The input file is a convenience layer, not a condition schema. It compiles to
the existing six v2 condition files and keeps provider transport outside that
hash. Native credentials and cross-harness agent behavior are deliberately not
accepted here.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

from cli.experiment import ExperimentError, models_document, pin_mcp

FILE_SCHEMA = "vulnharness.experiment-file/v1"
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
    sha256: str
    image: str
    models: dict[str, Any]
    prompt: str
    prompt_path: Path
    skills: tuple[str, ...]
    mcp: dict[str, Any]
    providers: dict[str, dict[str, str]]
    environment: dict[str, Any] = field(default_factory=dict)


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
                "portable agent behavior is not defined by experiment-file/v1 or "
                "experiment/v2; roles only pin the existing required child model/effort slot"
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


def _models(raw: Any) -> dict[str, Any]:
    data = _object(raw, "models")
    _keys(data, required={"main"}, optional={"roles"}, label="models")
    main = _object(data["main"], "models.main")
    _keys(main, required={"id", "effort"}, label="models.main")
    main_id = _text(main["id"], "models.main.id")
    main_effort = _text(main["effort"], "models.main.effort")

    raw_roles = data.get("roles", {})
    roles_obj = _object(raw_roles, "models.roles")
    if set(roles_obj) - {"subagent"}:
        raise ExperimentError(
            "experiment-file/v1 supports only the single V2 'subagent' model/effort role"
        )
    roles: dict[str, Any] = {}
    if "subagent" in roles_obj:
        role = _object(roles_obj["subagent"], "models.roles.subagent")
        _keys(
            role,
            required={"id", "effort", "required"},
            label="models.roles.subagent",
        )
        if role["required"] is not True:
            raise ExperimentError("models.roles.subagent.required must be true")
        roles["subagent"] = {
            "id": _text(role["id"], "models.roles.subagent.id"),
            "effort": _text(role["effort"], "models.roles.subagent.effort"),
            "required": True,
        }

    models = models_document(main_id, main_effort, roles)
    providers = {models["main"]["id"].partition("/")[0]}
    providers.update(role["id"].partition("/")[0] for role in models["roles"].values())
    if len(providers) != 1:
        raise ExperimentError("V2 image adapters require main and child roles to use one provider")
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
                f"provider wire {wire!r} is unsupported by the current V2 adapters; expected 'responses'"
            )
        result[name] = {"base_url": base_url, "wire": wire}
        if "gateway" in entry:
            gateway = _object(entry["gateway"], f"providers.{name}.gateway")
            _keys(gateway, required={"name", "version", "routing"}, label=f"providers.{name}.gateway")
            result[name]["gateway"] = {key: _text(value, f"gateway.{key}") for key, value in gateway.items()}
    return result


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
            required={"name"} if "source" in server else {"name", "command", "content_sha256"},
            optional={"transport", "args", "env", "tools", "content_path", "source", "lock", "command", "content_sha256", "prepared_sha256"} if "source" in server else {"transport", "args", "env", "tools", "content_path"},
            label=label,
        )
        item = dict(server)
        content_path = item.get("content_path")
        if content_path is not None:
            path = _relative_file(content_path, base=base, label=f"{label}.content_path")
            expected = item.get("content_sha256")
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if expected != actual:
                raise ExperimentError(
                    f"{label}.content_sha256 does not match {path}; refusing to stage different MCP bytes"
                )
            item["content_path"] = str(path)
        resolved_servers.append(item)
    # Reuse the existing v2 schema validation, including environment allowlist,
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
    if data["schema"] != FILE_SCHEMA:
        raise ExperimentError(
            f"experiment file schema must be {FILE_SCHEMA!r}; got {data['schema']!r}"
        )
    image = _text(data["image"], "image")
    if "\n" in image or "\r" in image:
        raise ExperimentError("image must be a single-line local image tag")
    models = _models(data["models"])
    prompt_path = _relative_file(data["prompt_file"], base=source.parent, label="prompt_file")
    try:
        prompt = prompt_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ExperimentError(f"prompt_file is not UTF-8: {prompt_path}") from exc
    raw_skills = data["skills"]
    if not isinstance(raw_skills, list):
        raise ExperimentError("skills must be a list of Git URLs or local checkouts")
    skills = tuple(_skill_source(item, base=source.parent) for item in raw_skills)
    if len(skills) != len(set(skills)):
        raise ExperimentError("skills entries must be unique")
    mcp = _mcp(data["mcp"], base=source.parent)
    providers = _provider_transport(data["providers"], models)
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
        sha256=hashlib.sha256(raw).hexdigest(),
        image=image,
        models=models,
        prompt=prompt,
        prompt_path=prompt_path,
        skills=skills,
        mcp=mcp,
        providers=providers,
        environment=environment,
    )
