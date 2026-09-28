"""~/.vulnharness machine profile (harness images, credentials, run index)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

DEFAULT_PI_IMAGE = "vulnharness-pi:0.85.1"
DEFAULT_HARNESS = "pi"
DEFAULT_RUNTIME = "sysbox-runc"
DEFAULT_EXTRA_HOSTS = ("grok-oauth:172.20.0.1",)
HARNESS_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def core_root() -> Path:
    return Path(__file__).resolve().parent.parent


def repo_root() -> Path:
    return core_root().parent


def package_root() -> Path:
    return repo_root()


def default_home() -> Path:
    raw = os.environ.get("VULNHARNESS_HOME", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".vulnharness").resolve()


def default_config() -> dict[str, Any]:
    return {
        "runtime": DEFAULT_RUNTIME,
        "extra_hosts": list(DEFAULT_EXTRA_HOSTS),
        "harnesses": {DEFAULT_HARNESS: DEFAULT_PI_IMAGE},
        "mounts": [],
    }


def default_config_file() -> dict[str, Any]:
    """On-disk defaults. No secrets; omit empty skills."""
    return default_config()


class Home:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or default_home()).resolve()

    @property
    def config_path(self) -> Path:
        return self.root / "config.json"

    @property
    def index_path(self) -> Path:
        return self.root / "index.json"

    @property
    def runs_root(self) -> Path:
        return self.root / "runs"

    @property
    def engine_root(self) -> Path:
        return self.root / "engine"

    def skills_dir(self, config: dict[str, Any] | None = None) -> Path:
        cfg = config or self.load_config()
        raw = str(cfg.get("skills") or "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
        sibling = repo_root().parent / "vulnharness-skills"
        if sibling.is_dir():
            return sibling.resolve()
        return (package_root() / "skills").resolve()

    def load_config(self) -> dict[str, Any]:
        cfg = default_config()
        if self.config_path.is_file():
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if "image" in data and "harnesses" not in data:
                    raise ValueError(
                        'config.json "image" is no longer used; '
                        'set "harnesses": {"pi": "<image tag>"}'
                    )
                if not str(data.get("skills") or "").strip():
                    data.pop("skills", None)
                cfg.update(data)
        hosts = cfg.get("extra_hosts") or list(DEFAULT_EXTRA_HOSTS)
        cfg["extra_hosts"] = [str(h) for h in hosts]
        mounts = cfg.get("mounts")
        cfg["mounts"] = list(mounts) if isinstance(mounts, list) else []
        return cfg

    def load_index(self) -> dict[str, Any]:
        if not self.index_path.is_file():
            return {"targets": {}, "runs": {}}
        data = json.loads(self.index_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"targets": {}, "runs": {}}
        data.setdefault("targets", {})
        data.setdefault("runs", {})
        return data

    def save_index(self, index: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")

    def harnesses(self, config: dict[str, Any] | None = None) -> dict[str, str]:
        cfg = config or self.load_config()
        raw = cfg.get("harnesses")
        if not isinstance(raw, dict) or not raw:
            raise ValueError("config.json needs harnesses: a map of name to image tag")
        out: dict[str, str] = {}
        for name, image in raw.items():
            key = str(name).strip()
            tag = str(image).strip()
            if not key or not HARNESS_NAME.match(key):
                raise ValueError(f"invalid harness name: {name!r}")
            if not tag:
                raise ValueError(f"harness {key} has an empty image tag")
            out[key] = tag
        return out

    def resolve_harness_name(
        self,
        requested: str | None = None,
        *,
        config: dict[str, Any] | None = None,
        previous: str | None = None,
    ) -> str:
        cfg = config or self.load_config()
        harnesses = self.harnesses(cfg)
        name = (requested or "").strip()
        if name:
            if name not in harnesses:
                known = ", ".join(sorted(harnesses))
                raise ValueError(f"unknown harness {name!r}; configured: {known}")
            return name
        prev = (previous or "").strip()
        if prev and prev in harnesses:
            return prev
        default = str(cfg.get("default_harness") or "").strip()
        if default:
            if default not in harnesses:
                raise ValueError(f"default_harness {default!r} is not in harnesses")
            return default
        if len(harnesses) == 1:
            return next(iter(harnesses))
        known = ", ".join(sorted(harnesses))
        raise ValueError(f"multiple harnesses configured ({known}); pass --harness")

    def profile_dir(self, name: str) -> Path:
        if not HARNESS_NAME.match(name):
            raise ValueError(f"invalid harness name: {name!r}")
        return self.root / "profiles" / name

    def missing_secrets(self, name: str, requires: list[str] | tuple[str, ...]) -> list[str]:
        profile = self.profile_dir(name)
        return [item for item in requires if not (profile / item).is_file()]

    def ensure_for_up(self) -> bool:
        """Create dirs and write config.json if missing. Never overwrite. Returns True if config was created."""
        self.root.mkdir(parents=True, exist_ok=True)
        self.runs_root.mkdir(exist_ok=True)
        self.engine_root.mkdir(exist_ok=True)
        if self.config_path.is_file():
            return False
        self.config_path.write_text(
            json.dumps(default_config_file(), indent=2) + "\n", encoding="utf-8"
        )
        return True
