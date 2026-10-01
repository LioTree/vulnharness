"""Provider-scoped API keys. Native authentication is an image-adapter output.

OAuth belongs to an external gateway, not to concurrent harness containers.
The old helpers below remain read-compatible for historical adapters; official
runs stage the versioned, shared authentication document without writeback.
"""

from __future__ import annotations

import copy
import json
import shutil
import re
from pathlib import Path
from typing import Any

AUTH_SCHEMA = "vulnharness.auth/v1"
PROVIDER = re.compile(r"^[A-Za-z0-9._-]+$")

OAUTH_FIELDS = frozenset({"access", "refresh", "expires"})
BEHAVIOR_CONFIGS = frozenset(
    {"models.json", "config.toml", "opencode.json", "web-search.json", "settings.json"}
)


class CredentialError(ValueError):
    """A credential request would change more than the allowlist permits."""


def validate_auth(document: Any) -> dict[str, Any]:
    """Validate without echoing credential values in errors or logs."""
    if not isinstance(document, dict) or set(document) != {"schema", "providers"}:
        raise CredentialError("auth.json must contain only schema and providers")
    if document["schema"] != AUTH_SCHEMA:
        raise CredentialError(f"auth.json schema must be {AUTH_SCHEMA}")
    providers = document["providers"]
    if not isinstance(providers, dict) or not providers:
        raise CredentialError("auth.json providers must be a non-empty object")
    for name, credential in providers.items():
        if not isinstance(name, str) or not PROVIDER.fullmatch(name):
            raise CredentialError("auth.json has an invalid provider name")
        if not isinstance(credential, dict) or set(credential) != {"type", "key"}:
            raise CredentialError(f"auth provider {name} needs only type and key")
        if credential["type"] != "api_key":
            raise CredentialError(f"auth provider {name} must use api_key; use an external gateway for OAuth")
        key = credential["key"]
        if not isinstance(key, str) or not key or any(char.isspace() or ord(char) < 32 for char in key):
            raise CredentialError(f"auth provider {name} has an empty or invalid API key")
    return document


def load_auth(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CredentialError(f"cannot read unified authentication file: {path}") from exc
    return validate_auth(document)


def stage_auth(source: Path, providers: set[str], dest: Path) -> Path:
    """Copy only the declared model providers, never all host credentials."""
    document = load_auth(source)
    missing = providers - document["providers"].keys()
    if missing:
        raise CredentialError("auth.json is missing providers: " + ", ".join(sorted(missing)))
    dest.mkdir(parents=True, exist_ok=True)
    payload = {"schema": AUTH_SCHEMA, "providers": {name: document["providers"][name] for name in sorted(providers)}}
    path = dest / "auth.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return dest


def migrate_auth(home: Path, provider_names: set[str], skipped: list[str] | None = None) -> Path:
    """Explicit, non-destructive migration of old profiles into one shared file.

    Conflicting keys fail before writing anything. Legacy files are not deleted
    here because historical images can still require their original format.
    """
    target = home / "auth.json"
    merged = dict(load_auth(target)["providers"]) if target.is_file() else {}
    for path in sorted((home / "profiles").glob("*/auth.json")):
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CredentialError(f"cannot migrate authentication file: {path}") from exc
        if not isinstance(old, dict):
            raise CredentialError(f"authentication file is not an object: {path}")
        entries = old.get("providers", {}) if old.get("schema") == AUTH_SCHEMA else old
        if "OPENAI_API_KEY" in old:
            if len(provider_names) != 1:
                raise CredentialError("legacy OPENAI_API_KEY needs exactly one configured provider to migrate")
            entries = {**entries, next(iter(provider_names)): {"key": old["OPENAI_API_KEY"]}}
        for name, raw in entries.items():
            if name in {"OPENAI_API_KEY", "auth_mode"}:
                continue
            if isinstance(raw, dict) and (
                raw.get("type") == "oauth" or ("key" not in raw and OAUTH_FIELDS.intersection(raw))
            ):
                # Direct OAuth stays in the legacy profile. The shared file is API keys only.
                if skipped is not None:
                    skipped.append(name)
                continue
            if not isinstance(raw, dict) or "key" not in raw:
                raise CredentialError(f"{path} contains non-API-key credentials; migrate OAuth to a gateway first")
            credential = {"type": "api_key", "key": raw["key"]}
            if name in merged and merged[name] != credential:
                raise CredentialError(f"conflicting API keys for provider {name}; resolve the legacy profiles explicitly")
            merged[name] = credential
    document = validate_auth({"schema": AUTH_SCHEMA, "providers": merged})
    if not target.is_file():
        target.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        target.chmod(0o600)
    elif load_auth(target) != document:
        raise CredentialError("shared auth.json already exists; refusing to overwrite it during migration")
    return target


def _path(path: str) -> list[str]:
    parts = path.split(".")
    if not parts or any(not part or part in {".", ".."} for part in parts):
        raise CredentialError(f"invalid credential path: {path!r}")
    return parts


def assert_allowlist(allowlist: list[str] | tuple[str, ...]) -> None:
    for path in allowlist:
        parts = _path(path)
        if parts[-1] not in OAUTH_FIELDS:
            raise CredentialError(
                f"writeback {path!r} is not an OAuth refresh field "
                "(access, refresh, or expires)"
            )


def _get(document: dict[str, Any], parts: list[str]) -> Any:
    current: Any = document
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _set(document: dict[str, Any], parts: list[str], value: Any) -> None:
    current = document
    for part in parts[:-1]:
        nxt = current.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            current[part] = nxt
        current = nxt
    current[parts[-1]] = value


def apply_writeback(
    profile: dict[str, Any],
    container: dict[str, Any],
    allowlist: list[str] | tuple[str, ...],
) -> dict[str, Any]:
    """Return the profile plus only allowlisted fields that exist in the container copy.

    The container document is not copied wholesale. API keys and behavior fields
    are never written back, even if the harness rewrote the whole file.
    """
    assert_allowlist(allowlist)
    if not isinstance(profile, dict) or not isinstance(container, dict):
        raise CredentialError("credential documents must be objects")
    updated = copy.deepcopy(profile)
    for path in allowlist:
        parts = _path(path)
        value = _get(container, parts)
        if value is None:
            continue
        _set(updated, parts, copy.deepcopy(value))
    return updated


def provider_secret(document: dict[str, Any], *paths: str) -> str:
    """Read one credential field. Do not fall back to another provider."""
    if not isinstance(document, dict):
        raise CredentialError("credential file is not an object")
    if "schema" in document:
        validate_auth(document)
        for path in paths:
            if path.endswith(".key"):
                provider = path[:-4]
                credential = document["providers"].get(provider)
                if credential:
                    return credential["key"]
        raise CredentialError("required provider API key is missing; refusing to use another provider")
    for path in paths:
        value = _get(document, _path(path))
        if isinstance(value, str) and value:
            return value
    raise CredentialError("required credential field is missing; refusing to use another provider")


def stage_run_credentials(profile: Path, names: tuple[str, ...] | list[str], dest: Path) -> Path:
    """Copy only named credential files into a per-run directory. Never copy behavior configs."""
    if not names:
        raise CredentialError("v2 credential stage needs an allowlisted credential file")
    dest.mkdir(parents=True, exist_ok=True)
    for child in list(dest.iterdir()):
        if child.is_file():
            child.unlink()
    staged: list[str] = []
    for name in names:
        if name in BEHAVIOR_CONFIGS or "/" in name or name.startswith("."):
            raise CredentialError(f"refusing to stage {name} as a credential")
        source = profile / name
        if not source.is_file():
            raise CredentialError(f"missing credential {name}")
        target = dest / name
        shutil.copyfile(source, target)
        target.chmod(0o600)
        staged.append(name)
    extra = sorted(child.name for child in dest.iterdir() if child.name not in staged)
    if extra:
        raise CredentialError(f"credential stage contains unexpected files: {extra}")
    return dest


def sync_staged_writeback(profile_file: Path, staged_file: Path, allowlist: list[str] | tuple[str, ...]) -> bool:
    """Copy allowlisted OAuth fields from the per-run file back to the profile. No-op if empty."""
    if not allowlist:
        return False
    if not profile_file.is_file() or not staged_file.is_file():
        raise CredentialError("credential writeback files are missing")
    updated = apply_writeback(
        json.loads(profile_file.read_text(encoding="utf-8")),
        json.loads(staged_file.read_text(encoding="utf-8")),
        list(allowlist),
    )
    profile_file.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    return True
