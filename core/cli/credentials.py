"""Credential writeback. Only declared OAuth refresh fields may be copied back."""

from __future__ import annotations

import copy
from typing import Any

OAUTH_FIELDS = frozenset({"access", "refresh", "expires"})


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
