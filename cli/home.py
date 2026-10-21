"""~/.vulnharness machine profile (harness images, credentials, run index)."""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

DEFAULT_RUNTIME = "sysbox-runc"
DEFAULT_EXTRA_HOSTS = ()
HARNESS_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
GIT_URL = re.compile(r"^(https?://|ssh://|git@|file://)")


def is_git_url(value: str) -> bool:
    return bool(GIT_URL.match(value))


def repo_name(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    if not name or not HARNESS_NAME.match(name):
        raise ValueError(f"cannot name a skill checkout from {url}")
    return name


def is_tool_agents_skills(path: Path, *, clone_root: Path | None = None) -> bool:
    """Refuse a tool checkout's .agents/skills. The clone root under ~/.agents/skills is allowed."""
    resolved = path.resolve()
    root = (clone_root or (Path.home() / ".agents" / "skills")).resolve()
    try:
        resolved.relative_to(root)
        return False
    except ValueError:
        pass
    parts = resolved.parts
    return any(
        part == ".agents" and i + 1 < len(parts) and parts[i + 1] == "skills"
        for i, part in enumerate(parts)
    )


def core_root() -> Path:
    return Path(__file__).resolve().parent.parent


def repo_root() -> Path:
    return core_root().parent


def default_home() -> Path:
    raw = os.environ.get("VULNHARNESS_HOME", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".vulnharness").resolve()


def default_config() -> dict[str, Any]:
    return {
        "runtime": DEFAULT_RUNTIME,
        "extra_hosts": list(DEFAULT_EXTRA_HOSTS),
        "harnesses": {},
        "mounts": [],
        "providers": {},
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
    def auth_path(self) -> Path:
        return self.root / "auth.json"

    @property
    def runs_root(self) -> Path:
        return self.root / "runs"

    @property
    def engine_root(self) -> Path:
        return self.root / "engine"

    def agents_skills_root(self) -> Path:
        return (Path.home() / ".agents" / "skills").resolve()

    def skill_sources(self, config: dict[str, Any] | None = None) -> list[str]:
        cfg = config or self.load_config()
        raw = cfg.get("skills", [])
        if raw is None or raw == "":
            return []
        if isinstance(raw, str) or not isinstance(raw, list):
            raise ValueError(
                'config.json "skills" must be a list of git URLs or local checkouts'
            )
        return [str(item).strip() for item in raw if str(item).strip()]

    def ensure_skill_checkouts(
        self,
        config: dict[str, Any] | None = None,
        *,
        clone_root: Path | None = None,
    ) -> list[Path]:
        """Clone missing git URLs. Do not pull a checkout that already exists."""
        root = (clone_root or self.agents_skills_root()).resolve()
        found: list[Path] = []
        names: set[str] = set()
        for item in self.skill_sources(config):
            if is_git_url(item):
                dest = root / repo_name(item)
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    proc = subprocess.run(
                        ["git", "clone", "--", item, str(dest)],
                        capture_output=True,
                        text=True,
                    )
                    if proc.returncode != 0:
                        detail = (proc.stderr or proc.stdout).strip()
                        raise SystemExit(f"error: git clone failed for {item}: {detail}")
                elif not (dest / ".git").exists():
                    raise SystemExit(f"error: {dest} exists and is not a git checkout")
            else:
                dest = Path(item).expanduser().resolve()
                if not dest.is_dir():
                    raise SystemExit(f"error: skills checkout not found: {dest}")
            if is_tool_agents_skills(dest, clone_root=root):
                raise SystemExit(
                    f"error: refusing to mount host-only skills: {dest}"
                )
            if dest.name in names:
                raise SystemExit(f"error: two skill checkouts are both named {dest.name}")
            names.add(dest.name)
            found.append(dest)
        return found

    def load_config(self) -> dict[str, Any]:
        cfg = default_config()
        if self.config_path.is_file():
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                # An explicit empty map must not be refilled by in-code defaults.
                cfg.pop("harnesses", None)
                if "image" in data and "harnesses" not in data:
                    raise ValueError(
                        'config.json "image" is no longer used; '
                        'set "harnesses": {"pi": "<image tag>"}'
                    )
                cfg.update(data)
        hosts = cfg.get("extra_hosts", list(DEFAULT_EXTRA_HOSTS))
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
        tmp = self.index_path.with_name(self.index_path.name + f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.index_path)

    @contextmanager
    def index_transaction(self) -> Iterator[dict[str, Any]]:
        """Serialize a full read-modify-write of index.json across processes."""
        self.root.mkdir(parents=True, exist_ok=True)
        lock = self.root / "index.lock"
        with lock.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                index = self.load_index()
                yield index
                self.save_index(index)
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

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
