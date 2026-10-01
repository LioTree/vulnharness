"""Condition identity: four files, nothing else."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from cli.skills_lock import SKIP_DIR_NAMES, dir_digest, discover_skills

HASH_LEN = 12
FILE_ORDER = ("image", "model", "prompt.md", "skills")


def condition_bodies(
    *,
    image: str,
    model: str,
    effort: str,
    prompt: str,
    skills: str,
) -> dict[str, str]:
    """The four files, in hash order. model is two lines: name, then effort."""
    prompt_body = prompt if prompt.endswith("\n") or prompt == "" else prompt + "\n"
    skills_body = skills if skills.endswith("\n") or skills == "" else skills + "\n"
    return {
        "image": image.rstrip("\n") + "\n",
        "model": f"{model}\n{effort}\n",
        "prompt.md": prompt_body,
        "skills": skills_body,
    }


def condition_id(files: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for name in FILE_ORDER:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[name].encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()[:HASH_LEN]


def write_condition(directory: Path, files: dict[str, str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in FILE_ORDER:
        (directory / name).write_text(files[name], encoding="utf-8")


def read_condition(directory: Path) -> dict[str, str]:
    return {name: (directory / name).read_text(encoding="utf-8") for name in FILE_ORDER}


def _git(cwd: Path, *args: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def skill_records(roots: Path | list[Path]) -> tuple[str, str]:
    """Return (skills file text, skills.digest text). Digest is empty when every skill is a clean commit."""
    if isinstance(roots, Path):
        roots = [roots]
    lines: list[str] = []
    dirty: list[str] = []
    for root in roots:
        if not root.is_dir():
            continue
        for meta in discover_skills(root, kind="runtime"):
            skill_dir = root / str(meta["path"])
            top = _git(skill_dir, "rev-parse", "--show-toplevel")
            remote = _git(skill_dir, "remote", "get-url", "origin") if top else None
            commit = _git(skill_dir, "rev-parse", "HEAD") if top else None
            rel = skill_dir.relative_to(Path(top)).as_posix() if top else str(meta["path"])
            if remote and commit:
                line = f"{remote}@{commit} {rel}"
            else:
                line = rel
            lines.append(line)
            porcelain = _git(skill_dir, "status", "--porcelain", "--", str(skill_dir)) if top else None
            unclean = bool(porcelain) or not commit
            if unclean:
                dirty.append(f"{line} {meta.get('digest') or dir_digest(skill_dir)}")
    lines.sort()
    dirty.sort()
    skills = "".join(line + "\n" for line in lines)
    digest = "".join(line + "\n" for line in dirty)
    return skills, digest


def tree_has_files(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any(p.is_file() and not any(part in SKIP_DIR_NAMES for part in p.parts) for p in path.rglob("*"))
