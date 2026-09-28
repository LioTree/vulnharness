"""~/.vulnharness machine profile (pi settings, engine config, run index)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_IMAGE = "vulnharness-docker"
DEFAULT_RUNTIME = "sysbox-runc"
DEFAULT_EXTRA_HOSTS = ("grok-oauth:172.20.0.1",)
PI_FILES = ("settings.json", "models.json", "auth.json", "web-search.json")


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
        "image": DEFAULT_IMAGE,
        "runtime": DEFAULT_RUNTIME,
        "skills": "",
        "extra_hosts": list(DEFAULT_EXTRA_HOSTS),
        "mounts": [],
    }


def default_config_file() -> dict[str, Any]:
    """On-disk defaults. No secrets; omit empty skills."""
    return {
        "image": DEFAULT_IMAGE,
        "runtime": DEFAULT_RUNTIME,
        "extra_hosts": list(DEFAULT_EXTRA_HOSTS),
        "mounts": [],
    }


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

    def pi_path(self, name: str) -> Path:
        if name not in PI_FILES:
            raise ValueError(f"unknown pi file: {name}")
        return self.root / name

    def skills_dir(self, config: dict[str, Any] | None = None) -> Path:
        cfg = config or self.load_config()
        raw = str(cfg.get("skills") or "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
        return (package_root() / "skills").resolve()

    def load_config(self) -> dict[str, Any]:
        cfg = default_config()
        if self.config_path.is_file():
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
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

    def missing_pi_files(self) -> list[str]:
        return [name for name in PI_FILES if not self.pi_path(name).is_file()]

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
