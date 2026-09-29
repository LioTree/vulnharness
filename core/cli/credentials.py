"""Credential writeback. Only declared OAuth refresh fields may be copied back."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

OAUTH_FIELDS = frozenset({"access", "refresh", "expires"})
BEHAVIOR_CONFIGS = frozenset(
    {"models.json", "config.toml", "opencode.json", "web-search.json", "settings.json"}
)


class CredentialError(ValueError):
    """A credential request would change more than the allowlist permits."""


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
