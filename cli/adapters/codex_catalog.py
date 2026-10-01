"""Replace Codex's built-in model catalog with only the experiment models.

The selectable slugs change. base_instructions are copied from the pinned
upstream template and are not replaced with a short prompt.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from cli.adapters.compile import CompileError
from cli.experiment import split_model

TEMPLATE_SLUG = "gpt-5.6-sol"
PINNED_SHA256 = "497d7653bb22358baa29ebd4a70be55ce990b73a64896848a59179485b37db9d"
PINNED_PATH = Path("/opt/vulnharness/codex-upstream-models.json")
CATALOG_PATH = "/root/.codex/vulnharness-models.json"
REQUIRED_FIELDS = ("base_instructions", "shell_type", "priority")
MIN_INSTRUCTIONS = 1000


def template_path() -> Path:
    override = os.environ.get("VULNHARNESS_CODEX_MODEL_TEMPLATE")
    return Path(override) if override else PINNED_PATH


def declared_models(models: dict[str, Any]) -> list[tuple[str, str]]:
    """Return (slug, effort) for main and any required roles, main first."""
    provider, main_slug = split_model(models["main"]["id"])
    rows = [(main_slug, models["main"]["effort"])]
    for role in (models.get("roles") or {}).values():
        role_provider, slug = split_model(role["id"])
        if role_provider != provider:
            raise CompileError(
                f"codex catalog provider {role_provider} differs from main {provider}"
            )
        pair = (slug, role["effort"])
        if pair not in rows and slug not in {item[0] for item in rows}:
            rows.append(pair)
        elif slug in {item[0] for item in rows} and pair not in rows:
            raise CompileError(
                f"codex catalog cannot represent two efforts for {slug} in one model entry"
            )
    return rows


def load_template(path: Path | None = None) -> dict[str, Any]:
    source = path or template_path()
    if not source.is_file():
        raise CompileError(
            f"codex model catalog template {source} is missing; "
            "refusing to fall back to the built-in GPT catalog"
        )
    raw = source.read_bytes()
    if source == PINNED_PATH and hashlib.sha256(raw).hexdigest() != PINNED_SHA256:
        raise CompileError("codex upstream model catalog hash does not match rust-v0.145.0")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CompileError("codex model catalog template is not JSON") from exc
    if not isinstance(document, dict) or not isinstance(document.get("models"), list):
        raise CompileError("codex model catalog template has no models list")
    return document


def render_catalog(template: dict[str, Any], declared: list[tuple[str, str]]) -> dict[str, Any]:
    source = next((item for item in template["models"] if item.get("slug") == TEMPLATE_SLUG), None)
    if not isinstance(source, dict):
        raise CompileError(f"codex template has no {TEMPLATE_SLUG} entry to clone")
    missing = [field for field in REQUIRED_FIELDS if not source.get(field)]
    if missing:
        raise CompileError(f"codex template {TEMPLATE_SLUG} is missing {', '.join(missing)}")
    if source.get("multi_agent_version") != "v2" or source.get("tool_mode") != "code_mode_only":
        raise CompileError(
            f"codex template {TEMPLATE_SLUG} does not advertise multi_agent_version=v2 "
            "and tool_mode=code_mode_only; refusing a catalog that hides spawn_agent"
        )
    instructions = source["base_instructions"]
    if not isinstance(instructions, str) or len(instructions) < MIN_INSTRUCTIONS:
        raise CompileError(
            "refusing a shortened Codex system instruction; "
            f"the {TEMPLATE_SLUG} template must be copied intact"
        )
    supported = {
        row.get("effort")
        for row in source.get("supported_reasoning_levels") or []
        if isinstance(row, dict)
    }
    clones = []
    for slug, effort in declared:
        if effort not in supported:
            raise CompileError(
                f"codex template does not advertise effort {effort} for {slug}; refusing to invent one"
            )
        item = copy.deepcopy(source)
        item["slug"] = slug
        item["display_name"] = slug
        item["description"] = f"Experiment model {slug}; instructions copied from {TEMPLATE_SLUG}"
        if item.get("base_instructions") != instructions:
            raise CompileError("catalog clone changed base_instructions")
        if item.get("multi_agent_version") != "v2" or item.get("tool_mode") != "code_mode_only":
            raise CompileError("catalog clone dropped the spawn_agent metadata")
        clones.append(item)
    slugs = [item["slug"] for item in clones]
    if len(slugs) != len(set(slugs)):
        raise CompileError("codex catalog produced duplicate model slugs")
    if any(slug.startswith("gpt-") or slug == "codex-auto-review" for slug in slugs):
        raise CompileError(f"codex catalog still contains an upstream model: {slugs}")
    return {"models": clones}


def catalog_text(models: dict[str, Any], template: dict[str, Any] | None = None) -> str:
    document = render_catalog(template or load_template(), declared_models(models))
    return json.dumps(document, indent=2) + "\n"
