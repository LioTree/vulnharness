"""Copy one local condition into a catalog directory. Does not write result."""

from __future__ import annotations

import shutil
import subprocess
import tarfile
from pathlib import Path

from cli.followup import (
    FollowUpError,
    LEDGER,
    acquire_follow_up_lock,
    assert_followup_archive_consistent,
    release_follow_up_lock,
)
from cli.condition import FILE_ORDER, read_condition
from cli.experiment import V2_FILES, is_v2_condition, read_condition_v2
from cli.run_store import RunRef

LFS_PATTERNS = (
    "**/trajectory.tar.gz filter=lfs diff=lfs merge=lfs -text",
    "**/artifacts.tar.gz filter=lfs diff=lfs merge=lfs -text",
)


def pack_tree(src: Path, dest: Path) -> bool:
    if not src.is_dir():
        return False
    files = [p for p in src.rglob("*") if p.is_file() and ".git" not in p.parts]
    if not files:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest, "w:gz") as tar:
        for path in files:
            tar.add(path, arcname=path.relative_to(src).as_posix())
    return True


def _git_root(path: Path) -> Path | None:
    proc = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def ensure_lfs_attributes(vuln_dir: Path) -> str | None:
    root = _git_root(vuln_dir)
    if root is None:
        return "catalog is not a git repo; wrote files without Git LFS attributes"
    attr = root / ".gitattributes"
    existing = attr.read_text(encoding="utf-8") if attr.is_file() else ""
    extra = [line for line in LFS_PATTERNS if line not in existing]
    if extra:
        attr.write_text(existing + ("" if existing.endswith("\n") or not existing else "\n") + "\n".join(extra) + "\n", encoding="utf-8")
    return None


def save_catalog(
    ref: RunRef,
    vuln_dir: Path,
    *,
    readme: Path | None,
    condition_dir: Path,
) -> Path:
    vuln_dir = vuln_dir.resolve()
    target = ref.target.resolve()
    if vuln_dir == target or target in vuln_dir.parents:
        raise SystemExit("error: catalog directory must not be the source tree or inside it")
    if not condition_dir.is_dir():
        raise SystemExit(f"error: condition directory not found: {condition_dir}")
    v2 = is_v2_condition(condition_dir)
    files = read_condition_v2(condition_dir) if v2 else read_condition(condition_dir)
    file_order = V2_FILES if v2 else FILE_ORDER
    creating = not vuln_dir.exists()
    if creating:
        if readme is None:
            raise SystemExit("error: --readme is required when the vulnerability directory is new")
        vuln_dir.mkdir(parents=True)
        shutil.copyfile(readme, vuln_dir / "README.md")
    elif not (vuln_dir / "README.md").is_file():
        if readme is None:
            raise SystemExit("error: --readme is required when the vulnerability directory has no README.md")
        shutil.copyfile(readme, vuln_dir / "README.md")

    fetch_src = ref.run_dir / "fetch.sh"
    fetch_dest = vuln_dir / "fetch.sh"
    if fetch_src.is_file():
        if fetch_dest.is_file() and fetch_dest.read_bytes() != fetch_src.read_bytes():
            raise SystemExit(f"error: {fetch_dest} already exists and differs from this run")
        if not fetch_dest.is_file():
            shutil.copyfile(fetch_src, fetch_dest)

    task_dir = vuln_dir / "tasks" / condition_dir.name
    if task_dir.is_dir():
        current = read_condition_v2(task_dir) if v2 else read_condition(task_dir)
        if current != files:
            raise SystemExit(f"error: {task_dir} exists but its condition files differ")
    else:
        task_dir.mkdir(parents=True)
        for name in file_order:
            (task_dir / name).write_text(files[name], encoding="utf-8")

    catalog_run = task_dir / "runs" / ref.run_id
    if catalog_run.exists():
        raise SystemExit(f"error: catalog run already exists: {catalog_run}")
    lock = None
    try:
        lock = acquire_follow_up_lock(ref.run_dir)
        assert_followup_archive_consistent(ref.run_dir)
        catalog_run.mkdir(parents=True)
        digest = ref.run_dir / "image.digest"
        if digest.is_file():
            shutil.copyfile(digest, catalog_run / "image.digest")
        skills_digest = ref.run_dir / "skills.digest"
        if skills_digest.is_file() and skills_digest.stat().st_size:
            shutil.copyfile(skills_digest, catalog_run / "skills.digest")
        provenance = ref.run_dir / "provenance.json"
        if provenance.is_file():
            shutil.copyfile(provenance, catalog_run / "provenance.json")
        for extra in ("experiment-public.json", "acp-status.json", "acp-session.json", "acp.jsonl", LEDGER):
            source = ref.run_dir / extra
            if source.is_file():
                shutil.copyfile(source, catalog_run / extra)
        for extra in ('native-status.json', 'native-session.json', 'native-turns.jsonl', LEDGER):
            source = ref.run_dir / 'trajectory' / extra
            if source.is_file():
                shutil.copyfile(source, catalog_run / extra)
        pack_tree(ref.run_dir / "trajectory", catalog_run / "trajectory.tar.gz")
        pack_tree(ref.run_dir / "artifacts", catalog_run / "artifacts.tar.gz")
        note = ensure_lfs_attributes(vuln_dir)
        if note:
            print(f"[warn] {note}")
        return catalog_run
    except FollowUpError as exc:
        raise SystemExit(f"error: {exc}") from exc
    finally:
        release_follow_up_lock(lock)
