"""Discover skill.json trees and write a per-run skills.lock.json."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

SKIP_DIR_NAMES = {".git", "node_modules", "__pycache__"}


def _skip(path: Path) -> bool:
    return any(part in SKIP_DIR_NAMES for part in path.parts)


def dir_digest(root: Path) -> str:
    digest = hashlib.sha256()
    files = [p for p in root.rglob("*") if p.is_file() and not _skip(p.relative_to(root))]
    for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest()


def load_skill_meta(skill_dir: Path, *, default_kind: str) -> dict[str, Any]:
    rel = skill_dir.name
    meta = {
        "id": f"{default_kind}/{rel}",
        "version": "0.0.0",
        "status": "draft",
        "path": rel,
    }
    spec = skill_dir / "skill.json"
    if spec.is_file():
        data = json.loads(spec.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for key in ("id", "version", "status"):
                if data.get(key):
                    meta[key] = str(data[key])
    return meta


def discover_skills(root: Path, *, kind: str, include_digest: bool = True) -> list[dict[str, Any]]:
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for skill_md in sorted(root.rglob("SKILL.md")):
        if _skip(skill_md.relative_to(root)):
            continue
        skill_dir = skill_md.parent
        meta = load_skill_meta(skill_dir, default_kind=kind)
        meta["path"] = skill_dir.relative_to(root).as_posix()
        if include_digest:
            meta["digest"] = dir_digest(skill_dir)
        found.append(meta)
    return found


def write_skills_lock(path: Path, skills: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"skills": skills}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path
