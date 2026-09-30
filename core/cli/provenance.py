"""Run provenance that is useful for comparisons without copying credentials."""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SENSITIVE_NAME = re.compile(r"auth|credential|secret|token|key", re.IGNORECASE)
SAFE_TOML_KEYS = (
    "model",
    "model_provider",
    "model_reasoning_effort",
    "model_verbosity",
    "approval_policy",
    "sandbox_mode",
)


def _git(target: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(target), *args], capture_output=True, text=True
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def source_provenance(target: Path) -> dict[str, Any]:
    """Record a source commit/version when available, never a source digest."""
    commit = _git(target, "rev-parse", "HEAD")
    source: dict[str, Any] = {
        "kind": "git" if commit else "directory",
        "version": package_version(target),
    }
    if commit:
        source["commit"] = commit
        source["branch"] = _git(target, "branch", "--show-current") or None
        source["dirty"] = bool(_git(target, "status", "--porcelain"))
    return source


def package_version(target: Path) -> str | None:
    for path in (
        target / "PKG-INFO",
        target / "pymatgen.egg-info" / "PKG-INFO",
    ):
        if path.is_file():
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Version: "):
                    return line.partition(":")[2].strip()

    for name in ("pyproject.toml", "Cargo.toml"):
        path = target / name
        if path.is_file():
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            version = (data.get("project") or {}).get("version")
            if not version:
                version = (data.get("package") or {}).get("version")
            if version:
                return str(version)
    for name in ("package.json", "composer.json"):
        path = target / name
        if path.is_file():
            try:
                version = json.loads(path.read_text(encoding="utf-8")).get("version")
            except (OSError, json.JSONDecodeError, AttributeError):
                continue
            if version:
                return str(version)
    return None


def _model_names(value: Any) -> list[str]:
    if isinstance(value, dict):
        return sorted(str(name) for name in value if isinstance(name, str))
    if isinstance(value, list):
        names = []
        for item in value:
            if isinstance(item, dict):
                name = item.get("id") or item.get("name")
                if isinstance(name, str):
                    names.append(name)
        return sorted(set(names))
    return []


def _provider_models(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, list[str]] = {}
    for provider, config in sorted(value.items()):
        if not isinstance(provider, str):
            continue
        models = config.get("models") if isinstance(config, dict) else None
        names = _model_names(models)
        if names:
            result[provider] = names
    return result


def _settings_summary(name: str, path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix == ".toml":
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return {"parse": "unavailable"}
        values = {key: data[key] for key in SAFE_TOML_KEYS if key in data}
        providers = data.get("model_providers")
        if isinstance(providers, dict):
            values["model_providers"] = sorted(str(key) for key in providers)
        return values
    if suffix != ".json":
        return {"parse": "unsupported"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"parse": "unavailable"}
    if not isinstance(data, dict):
        return {"parse": "unavailable"}

    summary: dict[str, Any] = {}
    for key in ("model", "small_model", "default_model", "default_provider"):
        value = data.get(key)
        if isinstance(value, (str, int, float, bool)):
            summary[key] = value
    for key in ("providers", "provider"):
        value = data.get(key)
        if isinstance(value, dict):
            summary[f"{key}_names"] = sorted(str(name) for name in value)
            models = _provider_models(value)
            if models:
                summary[f"{key}_models"] = models
    return summary


def profile_summary(profile: Path, files: tuple[Any, ...] | list[Any]) -> dict[str, Any]:
    """Describe non-secret provider/model config; auth files are only stat'ed."""
    result: dict[str, Any] = {"files": {}}
    for item in files:
        name = str(item.name)
        path = profile / name
        entry: dict[str, Any] = {"present": path.is_file()}
        if SENSITIVE_NAME.search(name):
            entry["redacted"] = True
        elif path.is_file():
            entry["settings"] = _settings_summary(name, path)
        result["files"][name] = entry
    return result


def run_provenance(
    *,
    target: Path,
    image: str,
    image_id: str,
    harness_id: str,
    harness_version: str,
    profile: Path,
    files: tuple[Any, ...] | list[Any],
    model: str,
    effort: str,
    runtime: str,
    extra_hosts: list[str],
    fetch_used: bool,
    provider_transport: dict[str, Any] | None = None,
    experiment_input: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = {
        "schema_version": 1,
        "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source_provenance(target),
        "harness": {"id": harness_id, "version": harness_version},
        "image": {"tag": image, "id": image_id or None},
        "model": {"name": model, "effort": effort},
        "runtime": runtime,
        "extra_hosts": list(extra_hosts),
        "fetch_used": fetch_used,
        "profile": profile_summary(profile, files),
    }
    if provider_transport is not None:
        result["provider_transport"] = provider_transport
    if experiment_input is not None:
        result["experiment_input"] = experiment_input
    return result
