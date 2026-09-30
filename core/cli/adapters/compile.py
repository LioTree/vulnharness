"""Compile one v2 experiment into native harness config inside a run.

These functions do not read host Pi models.json, Codex config.toml, or
OpenCode opencode.json. Child model routing is native to each harness; ACP
does not manage subagents.
"""

from __future__ import annotations

import json
from typing import Any

from cli.credentials import CredentialError, provider_secret
from cli.experiment import ExperimentError, split_model

GROK_CATALOG = {
    "grok-4.6": {"name": "Grok 4.6", "contextWindow": 500000, "maxTokens": 65536},
    "grok-4.7": {"name": "Grok 4.7", "contextWindow": 500000, "maxTokens": 65536},
}
THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh")
BEHAVIOR_MOUNTS = {
    "pi": ("/root/.pi/agent/models.json", "/root/.pi/web-search.json"),
    "codex": ("/root/.codex/config.toml",),
    "opencode": ("/root/.config/opencode/opencode.json",),
}


class RoleRoutingError(ExperimentError):
    """The harness cannot enforce the declared child-agent model."""


class CompileError(ExperimentError):
    """Native config would not match the experiment."""


def differing_roles(models: dict[str, Any]) -> dict[str, Any]:
    main = models["main"]
    found = {}
    for name, role in (models.get("roles") or {}).items():
        if not role.get("required"):
            raise RoleRoutingError(
                f"cannot ignore role {name}; an undeclared optional role would be a silent fallback"
            )
        if role["id"] != main["id"] or role["effort"] != main["effort"]:
            found[name] = role
    return found


def assert_single_model_roles(models: dict[str, Any], harness: str) -> str:
    different = differing_roles(models)
    if different:
        name, role = next(iter(different.items()))
        raise RoleRoutingError(
            f"{harness} does not have a verified native slot for role {name} "
            f"({role['id']} effort {role['effort']}). "
            "This is unsupported, not an ACP subagent API. Refusing to fall back to the main model."
        )
    return "single-model-catalog"


def assert_not_mounted(mountinfo: str, harness: str) -> None:
    mounted = []
    for line in mountinfo.splitlines():
        parts = line.split()
        target = parts[4] if len(parts) >= 5 and parts[1] == "on" else ""
        if not target:
            # /proc/self/mountinfo: mount point is field 5
            fields = line.split()
            if len(fields) > 4:
                target = fields[4]
        for path in BEHAVIOR_MOUNTS.get(harness, ()):
            if target == path:
                mounted.append(path)
    if mounted:
        raise CompileError(
            "refusing to compile over host-mounted behavior config: " + ", ".join(mounted)
        )


def _pi_catalog(main: dict[str, Any], roles: dict[str, Any]) -> list[dict[str, Any]]:
    catalog = []
    seen = set()
    for item_id, item_effort in _model_efforts(main, roles):
        _, model = split_model(item_id)
        if model in seen:
            continue
        seen.add(model)
        catalog.append(_catalog_model(item_id, item_effort))
    return catalog


def _model_efforts(main: dict[str, Any], roles: dict[str, Any]) -> list[tuple[str, str]]:
    rows = [(main["id"], main["effort"])]
    for role in roles.values():
        pair = (role["id"], role["effort"])
        if pair not in rows:
            rows.append(pair)
    return rows


def _catalog_model(model_id: str, effort: str) -> dict[str, Any]:
    _provider, model = split_model(model_id)
    known = GROK_CATALOG.get(model)
    if known is None:
        raise CompileError(
            f"no pinned model catalog entry for {model_id}; refusing to copy a host catalog"
        )
    if effort not in THINKING_LEVELS:
        raise CompileError(f"effort {effort!r} is not in the pinned thinking map")
    return {
        "id": model,
        "name": known["name"],
        "reasoning": True,
        "input": ["text", "image"],
        "contextWindow": known["contextWindow"],
        "maxTokens": known["maxTokens"],
        "thinkingLevelMap": {level: None if level in {"off", "minimal"} else level for level in THINKING_LEVELS},
    }


def compile_pi(experiment: dict[str, Any], auth: dict[str, Any]) -> dict[str, str]:
    different = differing_roles(experiment["models"])
    if len(different) > 1:
        raise RoleRoutingError("pi can pin only one required child role")
    policy = "pi-subagent-extension" if different else "single-model-catalog"
    main = experiment["models"]["main"]
    provider, model = split_model(main["id"])
    endpoint = _endpoint(experiment, provider)
    key = provider_secret(auth, f"{provider}.key")
    if endpoint["wire"] != "responses":
        raise CompileError(f"pi adapter cannot represent wire {endpoint['wire']!r}")
    models = {
        "providers": {
            provider: {
                "baseUrl": endpoint["base_url"],
                "api": "openai-responses",
                "apiKey": key,
                "authHeader": True,
                "models": _pi_catalog(main, different),
            }
        }
    }
    native_auth = {provider: {"type": "api_key", "key": key}}
    files = {
        "policy": policy,
        "models.json": json.dumps(models, indent=2) + "\n",
        "auth.json": json.dumps(native_auth, indent=2) + "\n",
        "paths": {
            "models.json": "/root/.pi/agent/models.json",
            "auth.json": "/root/.pi/agent/auth.json",
        },
    }
    if different:
        name, role = next(iter(different.items()))
        role_provider, _role_model = split_model(role["id"])
        if role_provider != provider:
            raise RoleRoutingError(
                f"pi child role {name} uses provider {role_provider}, not the main provider {provider}"
            )
        files["vulnharness-role.md"] = (
            "---\n"
            f"name: {name}\n"
            "description: Required vulnharness child role. Delegate only to this agent when asked.\n"
            f"model: {role['id']}:{role['effort']}\n"
            "tools: read,bash,edit,write\n"
            "---\n"
            "You are the required child role. Do not change models.\n"
        )
        files["paths"]["vulnharness-role.md"] = "/root/.pi/agent/agents/vulnharness-role.md"
    return files


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def compile_codex(
    experiment: dict[str, Any],
    auth: dict[str, Any],
    *,
    include_mcp: bool = True,
) -> dict[str, str]:
    different = differing_roles(experiment["models"])
    if len(different) > 1 or (different and "subagent" not in different):
        raise RoleRoutingError(
            "codex 0.145.0 can pin one default subagent model; named or multiple "
            "different-model roles are unsupported"
        )
    policy = "codex-default-subagent-model" if different else "single-model-catalog"
    main = experiment["models"]["main"]
    provider, model = split_model(main["id"])
    endpoint = _endpoint(experiment, provider)
    if endpoint["wire"] != "responses":
        raise CompileError(f"codex adapter cannot represent wire {endpoint['wire']!r}")
    key = provider_secret(auth, "OPENAI_API_KEY", f"{provider}.key")
    from cli.adapters.codex_catalog import CATALOG_PATH, TEMPLATE_SLUG, catalog_text

    lines = [
        f"model_catalog_json = {_toml_string(CATALOG_PATH)}",
        f"model_provider = {_toml_string(provider)}",
        f"model = {_toml_string(model)}",
        f"model_reasoning_effort = {_toml_string(main['effort'])}",
        "approval_policy = \"never\"",
        "sandbox_mode = \"danger-full-access\"",
        "",
        f"[model_providers.{provider}]",
        f"name = {_toml_string(provider)}",
        f"base_url = {_toml_string(endpoint['base_url'])}",
        'env_key = "OPENAI_API_KEY"',
        'wire_api = "responses"',
        "",
        "[projects.\"/workspace\"]",
        'trust_level = "trusted"',
        "",
    ]
    if different:
        child = different["subagent"]
        child_provider, child_model = split_model(child["id"])
        if child_provider != provider:
            raise RoleRoutingError(
                f"codex default subagent provider {child_provider} differs from main {provider}"
            )
        lines.extend(
            [
                "[agents]",
                f"default_subagent_model = {_toml_string(child_model)}",
                f"default_subagent_reasoning_effort = {_toml_string(child['effort'])}",
                "",
            ]
        )
    if include_mcp:
        for server in (experiment.get("mcp") or {}).get("servers") or []:
            lines.append(f"[mcp_servers.{server['name']}]")
            lines.append(f"command = {_toml_string(server['command'])}")
            args = ", ".join(_toml_string(arg) for arg in server.get("args") or [])
            lines.append(f"args = [{args}]")
            if server.get("env"):
                lines.append("")
                lines.append(f"[mcp_servers.{server['name']}.env]")
                for item in server["env"]:
                    lines.append(f"{item['name']} = {_toml_string(item['value'])}")
            lines.append("")
    catalog = catalog_text(experiment["models"])
    return {
        "policy": policy,
        "config.toml": "\n".join(lines),
        "vulnharness-models.json": catalog,
        "env": {"OPENAI_API_KEY": key},
        "paths": {
            "config.toml": "/root/.codex/config.toml",
            "vulnharness-models.json": CATALOG_PATH,
        },
        "policy_extra": {"catalog_template": TEMPLATE_SLUG, "catalog": CATALOG_PATH},
    }


def compile_opencode(experiment: dict[str, Any], auth: dict[str, Any]) -> dict[str, str]:
    different = differing_roles(experiment["models"])
    if len(different) > 1:
        raise RoleRoutingError("opencode can pin only one required child role")
    policy = "opencode-agent-config" if different else "single-model-catalog"
    main = experiment["models"]["main"]
    provider, model = split_model(main["id"])
    endpoint = _endpoint(experiment, provider)
    key = provider_secret(auth, f"{provider}.key")
    child = next(iter(different.values()), None)
    if child and split_model(child["id"])[0] != provider:
        raise RoleRoutingError(
            f"opencode child role uses a different provider than {provider}; refusing to borrow the main endpoint"
        )
    models: dict[str, Any] = {}
    for item_id, item_effort in _model_efforts(main, different):
        item_provider, item_model = split_model(item_id)
        if item_provider != provider:
            continue
        slot = models.setdefault(
            item_model,
            {
                "name": GROK_CATALOG.get(item_model, {}).get("name", item_model),
                "variants": {},
            },
        )
        slot["variants"][item_effort] = {"reasoningEffort": item_effort}
    subagent = {"model": child["id"] if child else main["id"], "mode": "subagent"}
    if child:
        subagent["variant"] = child["effort"]
    config = {
        "$schema": "https://opencode.ai/config.json",
        "model": main["id"],
        "provider": {
            provider: {
                "npm": "@ai-sdk/openai-compatible",
                "name": provider,
                "options": {"baseURL": endpoint["base_url"]},
                "models": models,
            }
        },
        "agent": {
            "build": {"model": main["id"], "variant": main["effort"]},
            "subagent": subagent,
        },
        "skills": {"paths": ["/root/.agents/skills"]},
    }
    native_auth = {provider: {"type": "api", "key": key}}
    return {
        "policy": policy,
        "opencode.json": json.dumps(config, indent=2) + "\n",
        "auth.json": json.dumps(native_auth, indent=2) + "\n",
        "paths": {
            "opencode.json": "/root/.config/opencode/opencode.json",
            "auth.json": "/root/.local/share/opencode/auth.json",
        },
    }


def _endpoint(experiment: dict[str, Any], provider: str) -> dict[str, str]:
    providers = experiment.get("providers") or {}
    endpoint = providers.get(provider)
    if not isinstance(endpoint, dict):
        raise CompileError(f"provider {provider!r} has no endpoint in the experiment transport")
    base_url = str(endpoint.get("base_url") or "")
    wire = str(endpoint.get("wire") or "")
    if not base_url.startswith("http://") and not base_url.startswith("https://"):
        raise CompileError(f"provider {provider!r} base_url is missing")
    if not wire:
        raise CompileError(f"provider {provider!r} wire is missing")
    return {"base_url": base_url, "wire": wire}


COMPILERS = {
    "pi": compile_pi,
    "codex": compile_codex,
    "opencode": compile_opencode,
}


def compile_for(
    harness: str,
    experiment: dict[str, Any],
    auth: dict[str, Any],
    *,
    include_mcp: bool = True,
) -> dict[str, Any]:
    compiler = COMPILERS.get(harness)
    if compiler is None:
        raise CompileError(f"no v2 adapter for harness {harness!r}")
    try:
        if harness == "codex":
            return compiler(experiment, auth, include_mcp=include_mcp)
        return compiler(experiment, auth)
    except CredentialError as exc:
        raise CompileError(str(exc)) from exc
