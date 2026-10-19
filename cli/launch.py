"""Prepare a run. The image adapter compiles native config; the host does not mount it."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from cli.experiment import (
    SCHEMA,
    CAPACITY_SCHEMA,
    STRICT_SCHEMA,
    ExperimentError,
    condition_bodies_v2,
    condition_id_v2,
    load_providers,
    models_document,
    parse_role,
    pin_mcp,
    reject_behavior,
    strict_models_document,
)
from cli.home import Home


def assemble_experiment(
    *,
    image: str,
    model: str,
    effort: str,
    roles: list[str],
    mcp: dict[str, Any],
    providers: dict[str, Any],
    behavior: Any = None,
    legacy: bool = False,
    declared_models: dict[str, Any] | None = None,
    schema: str = SCHEMA,
) -> tuple[dict[str, Any], dict[str, Any]]:
    reject_behavior(behavior)
    role_map = {}
    for spec in roles:
        name, role = parse_role(spec)
        if name in role_map:
            raise ExperimentError(f"duplicate role {name}")
        role_map[name] = role
    if schema == STRICT_SCHEMA:
        if declared_models is None:
            raise ExperimentError("experiment/v5 requires a v3 experiment file with provider identity")
        if not isinstance(providers, dict) or len(providers) != 1:
            raise ExperimentError("experiment/v5 requires exactly one provider entry")
        provider_alias, transport = next(iter(providers.items()))
        provider_identity = {
            "upstream_base_url": str(transport.get("upstream_base_url") or ""),
            "wire": str(transport.get("wire") or ""),
        }
        if declared_models.get("provider") != provider_identity:
            raise ExperimentError("declared v5 provider identity does not match the provider transport")
        models = declared_models
        provider = provider_alias
    elif declared_models is not None:
        main = declared_models["main"]
        models = models_document(
            main["id"], main["effort"], declared_models.get("roles"),
            main_capacity=main.get("capacity"), capacity_required=schema == CAPACITY_SCHEMA,
        )
    else:
        if schema == CAPACITY_SCHEMA:
            raise ExperimentError("experiment/v4 requires explicit declared model capacity")
        models = models_document(model, effort, role_map)
    if schema == STRICT_SCHEMA:
        if provider not in providers:
            raise ExperimentError(f"provider {provider!r} is not in the provider transport")
    else:
        provider = models["main"]["id"].partition("/")[0]
        if provider not in providers:
            raise ExperimentError(f"provider {provider!r} is not in the provider transport")
    pinned = pin_mcp(mcp, legacy=legacy)
    experiment = {
        "schema": schema,
        "image": image,
        "models": models,
        "mcp": pinned,
        "providers": {provider: providers[provider]},
    }
    return experiment, models


def resolve_mcp(document: dict[str, Any], *, legacy: bool = False) -> dict[str, Any]:
    """Verify cache receipts and resolve launch pins without copying installation trees."""
    servers = []
    seen: dict[str, Path] = {}
    for server in document.get("servers") or []:
        item = dict(server)
        prepared = item.pop("_prepared_dir", None)
        if "source" in item:
            if not prepared:
                raise ExperimentError("MCP package source has not been prepared")
            from cli.mcp_sources import verify_prepared
            verify_prepared(Path(prepared), item.get("source"), item.get("lock"), item.get("prepared_sha256"))
            source = item["source"]
            root = f"/run/vulnharness/mcp/{item['name']}"
            if source["type"] == "npm":
                item["command"] = f"{root}/node_modules/.bin/{source['bin']}"
            else:
                entry = f"{root}/repo/{source['entry']}"
                args = item.get("args", [])
                item["args"] = args if args[:1] == [entry] else [entry, *args]
            servers.append(item)
            continue
        content = item.pop("content_path", None)
        if content:
            source = Path(content).expanduser().resolve()
            if not source.is_file():
                raise ExperimentError(f"MCP content not found: {source}")
            target_name = source.name
            if target_name in {".", ".."} or "/" in target_name:
                raise ExperimentError(f"MCP content basename is not a file name: {target_name!r}")
            previous = seen.get(target_name)
            if previous is not None and previous != source:
                raise ExperimentError(
                    f"MCP script basename {target_name!r} collides; refusing to overwrite"
                )
            seen[target_name] = source
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            expected = item.get("content_sha256")
            if expected and expected != digest:
                raise ExperimentError(
                    f"MCP content hash mismatch for {source}; refusing to replace the declared pin"
                )
            item["content_sha256"] = digest
            item["args"] = [f"/run/vulnharness/mcp/{target_name}"]
            item["command"] = item.get("command") or "python3"
        servers.append(item)
    return pin_mcp({"servers": servers}, legacy=legacy)


def stage_mcp(document: dict[str, Any], dest: Path, *, legacy: bool = False) -> dict[str, Any]:
    """Materialize one verified MCP installation per new run."""
    pinned = resolve_mcp(document, legacy=legacy)
    dest.mkdir(parents=True, exist_ok=True)
    for server in document.get('servers') or []:
        if 'source' in server:
            shutil.copytree(server['_prepared_dir'], dest / server['name'], symlinks=True, dirs_exist_ok=True)
        elif server.get('content_path'):
            source = Path(server['content_path']).expanduser().resolve()
            shutil.copyfile(source, dest / source.name)
    return pinned


def staged_mcp_matches(directory: Path, pinned: dict[str, Any]) -> bool:
    """True only when every pinned script is present at its container basename with the same digest."""
    servers = pinned.get("servers") or []
    if not servers:
        return True
    if not directory.is_dir():
        return False
    for server in servers:
        if "source" in server:
            receipt = directory / server["name"] / "receipt.json"
            if not receipt.is_file():
                return False
            record = json.loads(receipt.read_text())
            from cli.mcp_sources import tree_digest
            if record != {"source": server["source"], "lock": server.get("lock"), "prepared_sha256": server.get("prepared_sha256")}:
                return False
            if tree_digest(directory / server["name"]) != server.get("prepared_sha256"):
                return False
            continue
        digest = server.get("content_sha256")
        args = server.get("args") or []
        if not isinstance(digest, str) or not args:
            return False
        name = Path(str(args[-1])).name
        if not name or name in {".", ".."} or name != Path(name).name:
            return False
        target = directory / name
        if not target.is_file():
            return False
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            return False
    return True


def provider_path(home: Home) -> Path:
    return home.root / "providers.json"


def load_home_providers(home: Home) -> dict[str, Any]:
    configured = home.load_config().get("providers")
    if configured:
        return configured
    return load_providers(provider_path(home))


def v2_files(
    *,
    image: str,
    models: dict[str, Any],
    prompt: str,
    skills: str,
    mcp: dict[str, Any],
    schema: str = SCHEMA,
) -> tuple[dict[str, str], str]:
    files = condition_bodies_v2(
        image=image, models=models, prompt=prompt, skills=skills, mcp=mcp, schema=schema
    )
    return files, condition_id_v2(files)


def public_experiment(experiment: dict[str, Any]) -> dict[str, Any]:
    """Run record without credential material. Provider endpoint is not a condition factor."""
    return {
        "schema": experiment["schema"],
        "image": experiment["image"],
        "models": experiment["models"],
        "mcp": experiment["mcp"],
        **({key: experiment[key] for key in ("prompt", "skills", "environment", "mcp_recording") if key in experiment}),
        "providers": experiment.get("providers") or {},
        "behavior": "image-native-not-a-condition-factor",
        "condition_note": "provider dial endpoint is recorded on the run; in v5 only the declared upstream identity is part of the condition hash",
    }


def dump_experiment(path: Path, experiment: dict[str, Any]) -> None:
    path.write_text(json.dumps(experiment, indent=2) + "\n", encoding="utf-8")
