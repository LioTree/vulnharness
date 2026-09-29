#!/usr/bin/env python3
"""Apply harness.json skills and trace links. The host does not know these paths."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path


def _link(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        dest.unlink()
    elif dest.is_dir():
        src.mkdir(parents=True, exist_ok=True)
        for child in list(dest.iterdir()):
            target = src / child.name
            if not target.exists():
                shutil.move(str(child), str(target))
        shutil.rmtree(dest)
    elif dest.exists():
        # A restarted container can have a regular file where the trace link
        # belongs. The trajectory copy is the durable session; link to it.
        if src.exists():
            dest.unlink()
        elif dest.is_file():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dest), str(src))
        else:
            raise SystemExit(f"error: {dest} exists and is not a directory or symlink")
    dest.symlink_to(src)


def apply_contract(
    data: dict,
    *,
    skills_mount: Path,
    trajectory: Path,
) -> None:
    skills = str(data.get("skills_container") or "")
    if skills:
        if not skills_mount.is_dir():
            raise SystemExit(f"error: skills mount is not a directory: {skills_mount}")
        _link(skills_mount, Path(skills))
    for item in data.get("traces") or []:
        name = str(item.get("name") or "")
        path = str(item.get("path") or "")
        kind = str(item.get("kind") or "dir")
        src = trajectory / name
        if kind == "file":
            src.parent.mkdir(parents=True, exist_ok=True)
            _link(src, Path(path))
        else:
            src.mkdir(parents=True, exist_ok=True)
            _link(src, Path(path))


def main() -> int:
    spec = Path("/opt/vulnharness/harness.json")
    if not spec.is_file():
        return 0
    data = json.loads(spec.read_text(encoding="utf-8"))
    apply_contract(
        data,
        skills_mount=Path("/root/.agents/skills"),
        trajectory=Path("/var/lib/vulnharness/trajectory"),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
