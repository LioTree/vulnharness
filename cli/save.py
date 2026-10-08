"""Copy one local condition into a catalog directory. Does not write result."""

from __future__ import annotations

import shutil
import json
import os
import re
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from cli.followup import (
    FollowUpError,
    LEDGER,
    acquire_follow_up_lock,
    assert_followup_archive_consistent,
    release_follow_up_lock,
)
from cli.condition import FILE_ORDER
from cli.experiment import V2_FILES, is_v2_condition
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


def docker(*args: str) -> str:
    proc = subprocess.run(['docker', *args], capture_output=True, text=True)
    if proc.returncode:
        raise SystemExit('error: snapshot Docker operation failed (' + ' '.join(args) + '): ' + proc.stderr.strip())
    return proc.stdout.strip()


@contextmanager
def frozen_run(ref: RunRef):
    """Freeze only our running container; never resume somebody else's pause."""
    ids = docker('container', 'ls', '--all', '--filter', f'name=^/{re.escape(ref.project)}$', '--format', '{{.ID}}').splitlines()
    if not ids:
        yield None, False
        return
    if len(ids) != 1:
        raise SystemExit('error: snapshot container identity is ambiguous')
    ident = ids[0]
    state = json.loads(docker('inspect', '--format', '{{json .State}}', ident))
    if state.get('Paused'):
        raise SystemExit('error: container is already paused; refusing to take over its pause')
    if not state.get('Running'):
        yield ident, False
        return
    docker('pause', ident)
    try:
        yield ident, True
    finally:
        # A failed restore is a visible error, never silently leave the TUI frozen.
        docker('unpause', ident)


def assert_observer_caught_up(run_dir: Path, *, running: bool) -> None:
    """Frozen files must include no lifecycle events ahead of the saved status."""
    root = run_dir / 'trajectory'
    state_path = root / 'native-status.json'
    if not state_path.is_file(): return  # Historical ACP reader compatibility.
    state = json.loads(state_path.read_text())
    offsets = state.get('observer_files')
    if offsets is None and not running: return  # Immutable historical exports.
    if not isinstance(offsets, dict) or not offsets:
        raise FollowUpError('native image lacks an observer checkpoint; update the image for new runs, or stop this old container before saving')
    for name, offset in offsets.items():
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()) or not isinstance(offset, int) or not path.is_file() or path.stat().st_size != offset:
            raise FollowUpError('native observer has not caught up with its frozen input; retry save after it processes the new events')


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
    file_order = V2_FILES if v2 else FILE_ORDER
    files = {name: (condition_dir / name).read_bytes() for name in file_order}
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
        current = {name: (task_dir / name).read_bytes() for name in file_order}
        if current != files:
            raise SystemExit(f"error: {task_dir} exists but its condition files differ")
    else:
        task_dir.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.condition-', dir=task_dir.parent) as tmp:
            condition = Path(tmp) / 'condition'
            condition.mkdir()
            for name in file_order:
                (condition / name).write_bytes(files[name])
            try:
                os.rename(condition, task_dir)
            except OSError:
                if not task_dir.is_dir() or any(not (task_dir / name).is_file() or (task_dir / name).read_bytes() != files[name] for name in file_order):
                    raise

    catalog_run = task_dir / "runs" / ref.run_id
    if catalog_run.exists():
        raise SystemExit(f"error: catalog run already exists: {catalog_run}")
    lock = None
    try:
        lock = acquire_follow_up_lock(ref.run_dir)
        assert_followup_archive_consistent(ref.run_dir)
        catalog_run.parent.mkdir(parents=True, exist_ok=True)
        # Same filesystem as the destination makes publication one rename.
        with tempfile.TemporaryDirectory(prefix='.save-', dir=catalog_run.parent) as tmp:
            staging = Path(tmp)
            snapshot = staging / 'snapshot'
            output = staging / 'run'
            snapshot.mkdir()
            output.mkdir()
            with frozen_run(ref) as (container, running):
                assert_followup_archive_consistent(ref.run_dir)
                for name in ('trajectory', 'artifacts'):
                    source = ref.run_dir / name
                    if source.is_dir():
                        dest = snapshot / name
                        if container:
                            # Docker can read native root-private files; without -a,
                            # extracted files belong to this host user. No chmod/sudo.
                            dest.mkdir()
                            fixed = '/var/lib/vulnharness/trajectory' if name == 'trajectory' else '/workspace/artifacts'
                            docker('cp', f'{container}:{fixed}/.', str(dest))
                        else:
                            shutil.copytree(source, dest, symlinks=True)
                for name in ('image.digest', 'skills.digest', 'provenance.json', 'experiment-public.json', 'acp-status.json', 'acp-session.json', 'acp.jsonl', LEDGER):
                    source = ref.run_dir / name
                    if source.is_file():
                        shutil.copyfile(source, snapshot / name)
                assert_followup_archive_consistent(snapshot)
                assert_observer_caught_up(snapshot, running=running)
            # No compression or Git work while the original TUI is paused.
            for source in snapshot.iterdir():
                if source.is_file() and (source.name != 'skills.digest' or source.stat().st_size):
                    shutil.copyfile(source, output / source.name)
            for name in ('native-status.json', 'native-session.json', 'native-turns.jsonl', LEDGER):
                source = snapshot / 'trajectory' / name
                if source.is_file():
                    shutil.copyfile(source, output / name)
            pack_tree(snapshot / 'trajectory', output / 'trajectory.tar.gz')
            pack_tree(snapshot / 'artifacts', output / 'artifacts.tar.gz')
            note = ensure_lfs_attributes(vuln_dir)
            if note:
                print(f"[warn] {note}")
            if catalog_run.exists():
                raise SystemExit(f'error: catalog run already exists: {catalog_run}')
            os.rename(output, catalog_run)
        return catalog_run
    except FollowUpError as exc:
        raise SystemExit(f"error: {exc}") from exc
    finally:
        release_follow_up_lock(lock)
