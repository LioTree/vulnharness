"""Deterministic identity for a prepared target tree.

The digest covers the bytes and ordinary POSIX metadata that a harness can
see. It deliberately ignores host paths, ownership, inode identity, extended
attributes and timestamps. Callers must publish a tree only after all writers
have stopped.
"""

from __future__ import annotations

import base64
import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

SCHEMA = "vulnharness.target-tree/v1"
_HEADER = SCHEMA.encode("ascii") + b"\0"
_CHUNK = 1024 * 1024


class TargetTreeError(Exception):
    """The target cannot be represented by the v1 tree contract."""


@dataclass(frozen=True)
class TreeEntry:
    path: bytes
    kind: str  # "d", "f", "l"
    mode: int
    size: int | None
    sha256: str | None
    link: bytes | None

    def as_manifest(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "path": base64.b64encode(self.path).decode("ascii"),
            "type": self.kind,
            "mode": f"{self.mode:04o}",
        }
        if self.kind == "f":
            item["size"] = self.size
            item["sha256"] = self.sha256
        elif self.kind == "l":
            item["target"] = base64.b64encode(self.link or b"").decode("ascii")
        return item


@dataclass(frozen=True)
class TargetTree:
    digest: str
    entries: tuple[TreeEntry, ...]
    files: int
    directories: int
    symlinks: int
    bytes: int

    def manifest(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "algorithm": "sha256",
            "digest": self.digest,
            "files": self.files,
            "directories": self.directories,
            "symlinks": self.symlinks,
            "bytes": self.bytes,
            "entries": [entry.as_manifest() for entry in self.entries],
        }


def _length(value: bytes) -> bytes:
    return len(value).to_bytes(8, "big")


def _frame(entry: TreeEntry) -> bytes:
    out = bytearray()
    out += entry.kind.encode("ascii")
    out += _length(entry.path)
    out += entry.path
    if entry.kind == "d":
        out += int(entry.mode & 0o777).to_bytes(4, "big")
    elif entry.kind == "f":
        out += int(entry.mode & 0o777).to_bytes(4, "big")
        out += int(entry.size or 0).to_bytes(8, "big")
        out += bytes.fromhex(entry.sha256 or "")
    elif entry.kind == "l":
        out += _length(entry.link or b"")
        out += entry.link or b""
    else:  # pragma: no cover - scan() only emits the three kinds
        raise TargetTreeError(f"unsupported entry kind: {entry.kind}")
    return bytes(out)


def _safe_link(path: Path, link: bytes, root: Path) -> None:
    """Reject absolute links and relative links that escape the target root."""
    try:
        target = os.fsdecode(link)
    except UnicodeDecodeError as exc:
        raise TargetTreeError(f"symlink target is not decodable: {path}") from exc
    if os.path.isabs(target):
        raise TargetTreeError(f"absolute symlink is not portable: {path} -> {target}")
    normalized = Path(os.path.normpath(os.path.join(os.path.dirname(path), target)))
    try:
        normalized.relative_to(root)
    except ValueError as exc:
        raise TargetTreeError(f"symlink escapes the target root: {path} -> {target}") from exc


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb", buffering=0) as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _iter_files(root: Path) -> Iterator[TreeEntry]:
    root = root.resolve()
    yield TreeEntry(path=b"", kind="d", mode=stat.S_IMODE(root.stat().st_mode), size=None, sha256=None, link=None)
    stack: list[Path] = [root]
    while stack:
        directory = stack.pop()
        try:
            children = sorted(os.scandir(directory), key=lambda item: os.fsencode(item.name))
        except OSError as exc:
            raise TargetTreeError(f"cannot scan {directory}: {exc}") from exc
        for child in children:
            path = Path(child.path)
            relative = os.fsencode(str(path.relative_to(root)))
            try:
                info = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise TargetTreeError(f"cannot stat {path}: {exc}") from exc
            mode = stat.S_IMODE(info.st_mode)
            if mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
                raise TargetTreeError(f"setuid/setgid/sticky mode is not allowed: {path}")
            if stat.S_ISDIR(info.st_mode):
                yield TreeEntry(path=relative, kind="d", mode=mode, size=None, sha256=None, link=None)
                stack.append(path)
            elif stat.S_ISREG(info.st_mode):
                yield TreeEntry(
                    path=relative,
                    kind="f",
                    mode=mode,
                    size=info.st_size,
                    sha256=_hash_file(path),
                    link=None,
                )
            elif stat.S_ISLNK(info.st_mode):
                link = os.fsencode(os.readlink(path))
                _safe_link(path, link, root)
                yield TreeEntry(path=relative, kind="l", mode=mode, size=None, sha256=None, link=link)
            else:
                raise TargetTreeError(f"special file is not allowed: {path}")



def _validate_link_chains(entries: list[TreeEntry]) -> None:
    """Resolve each link in component order, as the filesystem would.

    ``normpath`` alone is unsound here: it removes ``..`` before an
    intervening symlink is expanded, so a lexically-inside path can escape.
    """
    links = {entry.path: (entry.link or b"") for entry in entries if entry.kind == "l"}
    if not links:
        return

    def walk(path: bytes) -> None:
        stack = [part for part in os.path.dirname(path).split(b"/") if part]
        queue = [part for part in links[path].split(b"/") if part != b""]
        seen = {path}
        steps = 0
        while queue:
            steps += 1
            if steps > 4096:
                raise TargetTreeError(f"symlink chain is too deep: {os.fsdecode(path)}")
            part = queue.pop(0)
            if part == b".":
                continue
            if part == b"..":
                if not stack:
                    raise TargetTreeError(
                        f"symlink escapes the target root: {os.fsdecode(path)}"
                    )
                stack.pop()
                continue
            stack.append(part)
            current = b"/".join(stack)
            if current not in links:
                continue
            if current in seen:
                raise TargetTreeError(f"symlink cycle at {os.fsdecode(current)}")
            seen.add(current)
            stack.pop()
            target = links[current]
            if os.path.isabs(target):
                raise TargetTreeError(
                    f"absolute symlink is not portable: {os.fsdecode(current)}"
                )
            queue = [item for item in target.split(b"/") if item != b""] + queue

    for link_path in links:
        if os.path.isabs(links[link_path]):
            raise TargetTreeError(f"absolute symlink is not portable: {os.fsdecode(link_path)}")
        walk(link_path)


def scan(root: Path) -> TargetTree:
    """Hash a quiescent tree. Directory order is by raw pathname bytes."""
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise TargetTreeError(f"target must be a real directory: {root}")
    root_mode = stat.S_IMODE(root.stat().st_mode)
    if root_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
        raise TargetTreeError(f"setuid/setgid/sticky root mode is not allowed: {root}")
    entries = list(_iter_files(root))
    _validate_link_chains(entries)
    entries.sort(key=lambda entry: entry.path)
    digest = hashlib.sha256()
    digest.update(_HEADER)
    for entry in entries:
        digest.update(_frame(entry))
    files = sum(1 for entry in entries if entry.kind == "f")
    directories = sum(1 for entry in entries if entry.kind == "d")
    symlinks = sum(1 for entry in entries if entry.kind == "l")
    total = sum(entry.size or 0 for entry in entries if entry.kind == "f")
    return TargetTree(
        digest=digest.hexdigest(),
        entries=tuple(entries),
        files=files,
        directories=directories,
        symlinks=symlinks,
        bytes=total,
    )


def digest(root: Path) -> str:
    return scan(root).digest
