"""Immutable, content-addressed targets shared by read-only runs."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from cli import target_tree

OBJECTS = "objects/sha256"
STAGING = "staging"
LEASES = "leases"
AGENTS = "agents/sha256"


class TargetStoreError(Exception):
    """A target could not be prepared or verified safely."""

    def __init__(self, message: str, exit_code: int | None = None):
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class TargetObject:
    digest: str
    tree: Path
    manifest: dict[str, Any]
    object_dir: Path

    @property
    def files(self) -> int:
        return int(self.manifest.get("files") or 0)

    @property
    def bytes(self) -> int:
        return int(self.manifest.get("bytes") or 0)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _materialize_hardlinks(tree: Path) -> None:
    """Ensure no published file shares an inode with a mutable producer."""
    for directory, _, names in os.walk(tree, followlinks=False):
        base = Path(directory)
        for name in names:
            path = base / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink <= 1:
                continue
            temporary = path.with_name(path.name + ".vh-materialize-" + uuid.uuid4().hex)
            shutil.copyfile(path, temporary)
            os.chmod(temporary, stat.S_IMODE(info.st_mode))
            os.replace(temporary, path)


class TargetStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.objects = self.root / OBJECTS
        self.staging_root = self.root / STAGING
        self.leases_root = self.root / LEASES
        self.agents_root = self.root / AGENTS
        self.locks_root = self.root / "locks"

    def object_dir(self, digest: str) -> Path:
        if len(digest or "") != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise TargetStoreError(f"invalid target digest: {digest!r}")
        return self.objects / digest

    def tree_path(self, digest: str) -> Path:
        return self.object_dir(digest) / "tree"

    @contextmanager
    def _lock(self, name: str) -> Iterator[None]:
        self.locks_root.mkdir(parents=True, exist_ok=True)
        path = self.locks_root / (name + ".lock")
        with path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _new_staging(self) -> Path:
        self.staging_root.mkdir(parents=True, exist_ok=True)
        path = self.staging_root / uuid.uuid4().hex
        path.mkdir()
        return path

    def _load_manifest(self, object_dir: Path) -> dict[str, Any]:
        path = object_dir / "manifest.json"
        if not path.is_file():
            raise TargetStoreError(f"target object has no manifest: {object_dir}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TargetStoreError(f"invalid target manifest: {path}") from exc
        if not isinstance(data, dict) or data.get("schema") != target_tree.SCHEMA:
            raise TargetStoreError(f"unsupported target manifest: {path}")
        if data.get("digest") != object_dir.name:
            raise TargetStoreError(f"target manifest digest does not match its object: {path}")
        return data

    def load(self, digest: str, *, verify: bool = True) -> TargetObject:
        object_dir = self.object_dir(digest)
        tree = object_dir / "tree"
        if not tree.is_dir() or tree.is_symlink():
            raise TargetStoreError(f"target object is missing: {digest}")
        manifest = self._load_manifest(object_dir)
        if verify:
            scanned = target_tree.scan(tree)
            if scanned.digest != digest:
                raise TargetStoreError(
                    f"target object {digest} is corrupt: tree digest is {scanned.digest}"
                )
            expected = scanned.manifest()
            for key in (
                "schema", "algorithm", "digest", "files", "directories",
                "symlinks", "bytes", "entries",
            ):
                if manifest.get(key) != expected.get(key):
                    raise TargetStoreError(
                        f"target object {digest} has inconsistent manifest field {key}"
                    )
        return TargetObject(digest=digest, tree=tree, manifest=manifest, object_dir=object_dir)

    def publish(
        self,
        staging: Path,
        *,
        expected: str | None = None,
        capture: str,
        source: str,
        extra: dict[str, Any] | None = None,
    ) -> TargetObject:
        """Publish a fully written staging directory that contains ``tree``."""
        tree = staging / "tree"
        if not tree.is_dir() or tree.is_symlink():
            raise TargetStoreError(f"staging tree is missing: {tree}")
        _materialize_hardlinks(tree)
        scanned = target_tree.scan(tree)
        if expected is not None and scanned.digest != expected:
            raise TargetStoreError(
                f"target changed before publication: expected {expected}, got {scanned.digest}"
            )
        manifest = scanned.manifest()
        manifest.update({
            "capture": capture,
            "source": source,
            "created": _now(),
        })
        if extra:
            manifest.update(extra)
        _write_json(staging / "manifest.json", manifest)

        object_dir = self.object_dir(scanned.digest)
        with self._lock("publish-" + scanned.digest):
            if object_dir.exists():
                existing = self.load(scanned.digest, verify=True)
                shutil.rmtree(staging, ignore_errors=True)
                return existing
            object_dir.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging, object_dir)
        return TargetObject(
            digest=scanned.digest,
            tree=object_dir / "tree",
            manifest=manifest,
            object_dir=object_dir,
        )

    def _ensure_separate(self, source: Path) -> None:
        source = Path(source).expanduser().resolve()
        store = self.root.resolve()
        if source == store or source in store.parents or store in source.parents:
            raise TargetStoreError(
                "target source and the target store must not contain one another"
            )

    def import_dir(self, source: Path) -> TargetObject:
        source = Path(source).expanduser().resolve()
        self._ensure_separate(source)
        if not source.is_dir() or source.is_symlink():
            raise TargetStoreError(f"target must be a real directory: {source}")
        before = target_tree.scan(source)
        staging = self._new_staging()
        try:
            shutil.copytree(source, staging / "tree", symlinks=True, copy_function=shutil.copy2)
            after = target_tree.scan(staging / "tree")
            if before.digest != after.digest:
                raise TargetStoreError(
                    "source changed while it was being imported; "
                    "use a quiescent directory or a dedicated preparation step"
                )
            return self.publish(
                staging,
                expected=after.digest,
                capture="import",
                source=str(source),
            )
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def prepare_fetch(self, script: Path, *, source: str) -> TargetObject:
        """Run an existing acquisition script in an isolated staging tree.

        This is the Phase A trusted-host path. The script runs with cwd in fresh
        staging, so ordinary relative output does not touch the caller tree or a
        live run. It is not a sandbox: absolute paths, external hardlinks and
        other host tools remain possible. Official cases should move this into
        the vetted builder.
        """
        script = Path(script).expanduser().resolve()
        self._ensure_separate(Path(source))
        if not script.is_file():
            raise TargetStoreError(f"fetch script not found: {script}")
        staging = self._new_staging()
        try:
            tree = staging / "tree"
            tree.mkdir()
            try:
                script.relative_to(tree)
            except ValueError:
                pass
            else:
                raise TargetStoreError("fetch script must live outside the target tree")
            proc = subprocess.Popen(
                ["sh", str(script)], cwd=tree, start_new_session=True,
            )
            code = proc.wait()
            # A fetch script must not leave background writers attached to the
            # inodes that are about to be renamed into the content store.
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    break
                time.sleep(0.2)
            if code:
                raise TargetStoreError(
                    f"fetch script failed with exit code {code}",
                    exit_code=code,
                )
            return self.publish(
                staging,
                capture="fetch",
                source=source,
                extra={"fetch_sha256": hashlib.sha256(script.read_bytes()).hexdigest()},
            )
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def verify(self, digest: str) -> TargetObject:
        return self.load(digest, verify=True)

    def acquire_lease(self, digest: str, lease_id: str) -> Path:
        self.load(digest)
        path = self.leases_root / digest / lease_id
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_now() + "\n", encoding="utf-8")
        return path

    def release_lease(self, digest: str, lease_id: str) -> None:
        path = self.leases_root / digest / lease_id
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        try:
            path.parent.rmdir()
        except OSError:
            pass

    def agents_blob(self, source: Path) -> tuple[str, Path]:
        source = Path(source).expanduser()
        if source.is_symlink() or not source.is_file():
            raise TargetStoreError(f"AGENTS.md must be a regular file: {source}")
        data = source.read_bytes()
        if not data.strip():
            raise TargetStoreError("AGENTS.md must not be empty")
        digest = hashlib.sha256(data).hexdigest()
        path = self.agents_root / digest
        if path.is_symlink():
            raise TargetStoreError(f"AGENTS.md blob must not be a symlink: {path}")
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        if path.read_bytes() != data:
            raise TargetStoreError(f"AGENTS.md blob is corrupt: {path}")
        return digest, path
