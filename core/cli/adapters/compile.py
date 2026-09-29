"""Compile one v2 experiment into native harness config inside a run.

These functions do not read Pi models.json, Codex config.toml, or OpenCode
opencode.json. A required role whose model or effort differs from main is
rejected: ACP does not manage subagents, and this subset has no verified
per-role slot that can be aligned across harnesses.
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


def assert_single_model_roles(models: dict[str, Any], harness: str) -> str:
    main = models["main"]
    for name, role in (models.get("roles") or {}).items():
        if not role.get("required"):
            raise RoleRoutingError(
                f"{harness} cannot ignore role {name}; an undeclared optional role would be a silent fallback"
            )
        if role["id"] != main["id"] or role["effort"] != main["effort"]:
            raise RoleRoutingError(
                f"{harness} cannot pin role {name} to {role['id']} effort {role['effort']}; "
                "ACP does not manage subagents and this adapter has no verified per-role slot. "
                "Refuse the run instead of using the main model as a fallback."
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
    policy = assert_single_model_roles(experiment["models"], "pi")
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
                "models": [_catalog_model(main["id"], main["effort"])],
            }
        }
    }
    native_auth = {provider: {"type": "api_key", "key": key}}
    return {
        "policy": policy,
        "models.json": json.dumps(models, indent=2) + "\n",
        "auth.json": json.dumps(native_auth, indent=2) + "\n",
        "paths": {
            "models.json": "/root/.pi/agent/models.json",
            "auth.json": "/root/.pi/agent/auth.json",
        },
    }


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def compile_codex(experiment: dict[str, Any], auth: dict[str, Any]) -> dict[str, str]:
    policy = assert_single_model_roles(experiment["models"], "codex")
    main = experiment["models"]["main"]
    provider, model = split_model(main["id"])
    endpoint = _endpoint(experiment, provider)
    if endpoint["wire"] != "responses":
        raise CompileError(f"codex adapter cannot represent wire {endpoint['wire']!r}")
    key = provider_secret(auth, "OPENAI_API_KEY", f"{provider}.key")
    lines = [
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
    return {
        "policy": policy,
        "config.toml": "\n".join(lines),
        "env": {"OPENAI_API_KEY": key},
        "paths": {"config.toml": "/root/.codex/config.toml"},
    }


def compile_opencode(experiment: dict[str, Any], auth: dict[str, Any]) -> dict[str, str]:
    policy = assert_single_model_roles(experiment["models"], "opencode")
    main = experiment["models"]["main"]
    provider, model = split_model(main["id"])
    endpoint = _endpoint(experiment, provider)
    key = provider_secret(auth, f"{provider}.key")
    config = {
        "$schema": "https://opencode.ai/config.json",
        "model": main["id"],
        "provider": {
            provider: {
                "npm": "@ai-sdk/openai-compatible",
                "name": provider,
                "options": {"baseURL": endpoint["base_url"]},
                "models": {
                    model: {
                        "name": GROK_CATALOG.get(model, {}).get("name", model),
                        "variants": {main["effort"]: {"reasoningEffort": main["effort"]}},
                    }
                },
            }
        },
        "agent": {
            "build": {"model": main["id"]},
            "subagent": {"model": main["id"], "mode": "subagent"},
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


def compile_for(harness: str, experiment: dict[str, Any], auth: dict[str, Any]) -> dict[str, Any]:
    compiler = COMPILERS.get(harness)
    if compiler is None:
        raise CompileError(f"no v2 adapter for harness {harness!r}")
    try:
        return compiler(experiment, auth)
    except CredentialError as exc:
        raise CompileError(str(exc)) from exc
