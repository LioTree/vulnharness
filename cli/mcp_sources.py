"""Retrievable MCP sources, prepared before inference in the selected image.

Locks are condition data, not a best-effort provenance note. The cache only
avoids re-resolving dependency ranges; archives carry the lock for rebuilding.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import os
from pathlib import Path
from urllib.parse import urlsplit

from cli.experiment import ExperimentError, canonical_json


def source_spec(raw):
    if not isinstance(raw, dict):
        raise ExperimentError("MCP source must be an object")
    kind = raw.get("type")
    required = {"type", "registry", "package", "version", "bin"} if kind == "npm" else {"type", "url", "commit", "entry"}
    if kind not in {"npm", "git"} or set(raw) != required:
        raise ExperimentError("MCP source needs npm registry/package/version/bin or git url/commit/entry")
    if any(not isinstance(v, str) or not v or any(ord(c) < 32 for c in v) for v in raw.values()):
        raise ExperimentError("MCP source fields must be non-empty strings")
    url = urlsplit(raw["registry"] if kind == "npm" else raw["url"])
    if url.username or url.password or url.query or url.fragment:
        raise ExperimentError("MCP source URLs must not contain credentials/query/fragment")
    if kind == "npm":
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ExperimentError("npm registry must be an HTTP(S) URL")
        if not re.fullmatch(r"(?:@[a-z0-9._-]+/)?[a-z0-9._-]+", raw["package"]):
            raise ExperimentError("invalid npm package name")
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?(?:\+[A-Za-z0-9.-]+)?", raw["version"]):
            raise ExperimentError("npm MCP needs an exact version, not a tag or range")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", raw["bin"]):
            raise ExperimentError("npm bin must be a single filename")
    else:
        if url.scheme not in {"https", "http", "file", "ssh"}:
            raise ExperimentError("Git MCP needs a retrievable URL")
        if not re.fullmatch(r"[0-9a-f]{40}", raw["commit"]):
            raise ExperimentError("Git MCP needs a full commit")
        entry = Path(raw["entry"])
        if entry.is_absolute() or ".." in entry.parts:
            raise ExperimentError("Git MCP entry must stay inside the checkout")
    return dict(raw)


_EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?(?:\+[A-Za-z0-9.-]+)?")


def validate_lock(lock):
    if not isinstance(lock, dict) or lock.get("lockfileVersion") not in {2, 3} or not isinstance(lock.get("packages"), dict):
        raise ExperimentError("npm MCP requires a package-lock v2/v3")
    for name, item in lock["packages"].items():
        if not name:
            continue
        if not isinstance(item, dict):
            raise ExperimentError("npm lock dependency is not an object")
        if item.get("link") is True:
            continue
        version = item.get("version")
        integrity = item.get("integrity")
        if not isinstance(version, str) or not _EXACT_VERSION.fullmatch(version) or not isinstance(integrity, str) or not integrity.startswith(("sha512-", "sha384-", "sha256-", "sha1-")):
            raise ExperimentError("npm lock dependency lacks an exact version or integrity")
        parsed = urlsplit(str(item.get("resolved") or ""))
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ExperimentError("npm lock dependency must have a retrievable, credential-free URL")
    return lock


def _run(command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise ExperimentError("MCP preparation failed; no task started: " + result.stderr[-2000:])


def npm_command(directory: Path, image: str, *args: str):
    return [
        "docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
        "-e", "HOME=/tmp", "-e", "npm_config_cache=/tmp/npm-cache",
        "--entrypoint", "npm", "-v", f"{directory}:/prepare", "-w", "/prepare", image, *args,
    ]


def tree_digest(directory: Path) -> str:
    digest = hashlib.sha256()
    root_receipt = Path("receipt.json")
    for path in sorted(directory.rglob("*")):
        # Only this mechanism's root receipt is excluded. A source file with the
        # same name is content and must change the pin if it is modified.
        if path.relative_to(directory) == root_receipt or (path.is_dir() and not path.is_symlink()):
            continue
        digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
        if path.is_symlink():
            if not path.resolve().is_relative_to(directory.resolve()):
                raise ExperimentError("MCP prepared tree has an escaping symlink")
            digest.update(os.readlink(path).encode())
        else:
            digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def cache_key(source, image, lock):
    return hashlib.sha256(canonical_json({"source": source, "image": image, "lock": lock}).encode()).hexdigest()


def reuse_saved_locks(document, previous):
    """Same-condition repeats keep the saved dependency lock instead of re-resolving."""
    saved = {
        item.get("name"): item
        for item in ((previous or {}).get("mcp") or {}).get("servers") or []
        if isinstance(item, dict)
    }
    servers = []
    for raw in document.get("servers") or []:
        item = dict(raw)
        prior = saved.get(item.get("name"))
        if (
            isinstance(prior, dict)
            and "source" in item
            and item.get("source") == prior.get("source")
            and "lock" not in item
            and "lock" in prior
        ):
            item["lock"] = prior["lock"]
            if "prepared_sha256" in prior and "prepared_sha256" not in item:
                item["prepared_sha256"] = prior["prepared_sha256"]
        servers.append(item)
    return {"servers": servers}


def verify_prepared(directory: Path, source, lock, prepared_sha256) -> dict:
    """Fail closed unless this directory's root receipt and tree match the pin.

    Callers must not trust an earlier check: the cache can be edited after
    prepare_sources returns and before stage_mcp copies it.
    """
    source = source_spec(source)
    if lock is not None:
        validate_lock(lock)
    if not isinstance(prepared_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", prepared_sha256):
        raise ExperimentError("MCP prepared tree needs a SHA-256 digest")
    return _verify_cache(directory, source, lock, prepared_sha256)


def _verify_cache(directory: Path, source, lock, prepared_sha256=None):
    receipt_path = directory / "receipt.json"
    if not receipt_path.is_file():
        raise ExperimentError("MCP preparation cache is incomplete; refusing to use it")
    try:
        frozen = json.loads(receipt_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ExperimentError("MCP preparation cache receipt is not JSON; refusing to use it") from exc
    if not isinstance(frozen, dict) or frozen.get("source") != source or frozen.get("lock") != lock:
        raise ExperimentError("MCP preparation cache does not match the requested source and lock")
    actual = tree_digest(directory)
    if actual != frozen.get("prepared_sha256"):
        raise ExperimentError("MCP preparation cache was modified; refusing to use it")
    if prepared_sha256 and prepared_sha256 != actual:
        raise ExperimentError("rebuilt MCP content does not match the saved prepared tree")
    return frozen


def _publish(work: Path, cache: Path, source, image, lock):
    digest = tree_digest(work)
    receipt = {"source": source, "lock": lock, "prepared_sha256": digest}
    (work / "receipt.json").write_text(canonical_json(receipt), encoding="utf-8")
    directory = cache / cache_key(source, image, lock)
    if directory.exists():
        return _verify_cache(directory, source, lock, digest)
    cache.mkdir(parents=True, exist_ok=True)
    shutil.copytree(work, directory, symlinks=True)
    return receipt


def _prepared(raw, source, frozen, directory: Path):
    return {
        **raw,
        "source": source,
        "lock": frozen["lock"],
        "prepared_sha256": frozen["prepared_sha256"],
        "_prepared_dir": str(directory),
    }


def _checkout_git(work: Path, source, requested_lock):
    checkout = work / "repo"
    _run(["git", "clone", "--no-checkout", source["url"], str(checkout)])
    _run(["git", "-C", str(checkout), "checkout", "--detach", source["commit"]])
    actual = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    if actual != source["commit"]:
        raise ExperimentError("Git MCP commit mismatch")
    entry = (checkout / source["entry"]).resolve()
    if not entry.is_relative_to(checkout.resolve()) or not entry.is_file():
        raise ExperimentError("Git MCP entry is missing or escapes checkout")
    shutil.rmtree(checkout / ".git")
    lock = requested_lock
    if (checkout / "package.json").exists():
        if not (checkout / "package-lock.json").is_file():
            raise ExperimentError("Git Node MCP must commit package-lock.json")
        committed = validate_lock(json.loads((checkout / "package-lock.json").read_text(encoding="utf-8")))
        if requested_lock is not None and requested_lock != committed:
            raise ExperimentError("Git MCP lock does not match the committed dependency lock")
        lock = committed
    elif requested_lock is not None:
        raise ExperimentError("Git MCP declares a dependency lock but has no Node package")
    return checkout, lock


def _install_npm(work: Path, source, lock, image: str):
    package = {
        "name": "vulnharness-mcp-locked",
        "version": "1.0.0",
        "private": True,
        "dependencies": {source["package"]: source["version"]},
    }
    if lock["packages"].get("", {}).get("dependencies") != package["dependencies"]:
        raise ExperimentError("npm lock root does not match the declared package version")
    installed = lock["packages"].get("node_modules/" + source["package"], {})
    if installed.get("version") != source["version"]:
        raise ExperimentError("npm lock package does not match the exact declared version")
    (work / "package.json").write_text(canonical_json(package), encoding="utf-8")
    (work / "package-lock.json").write_text(canonical_json(lock), encoding="utf-8")
    _run(npm_command(work, image, "ci", "--no-audit", "--fund=false", "--registry", source["registry"]))
    if not (work / "node_modules" / ".bin" / source["bin"]).is_file():
        raise ExperimentError("declared MCP npm executable is missing")


def _resolve_npm_lock(source, image: str, cache: Path):
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        work = Path(tmp)
        package = {
            "name": "vulnharness-mcp-locked",
            "version": "1.0.0",
            "private": True,
            "dependencies": {source["package"]: source["version"]},
        }
        (work / "package.json").write_text(canonical_json(package), encoding="utf-8")
        _run(npm_command(
            work, image, "install", "--package-lock-only", "--ignore-scripts",
            "--no-audit", "--fund=false", "--registry", source["registry"],
        ))
        lock = validate_lock(json.loads((work / "package-lock.json").read_text(encoding="utf-8")))
    if lock["packages"].get("node_modules/" + source["package"], {}).get("version") != source["version"]:
        raise ExperimentError("npm lock package does not match the exact declared version")
    return lock


def _cache_dir(cache: Path, source, image: str, lock) -> Path:
    return cache / cache_key(source, image, lock)


def _reuse(cache: Path, source, image: str, lock, prepared_sha256):
    directory = _cache_dir(cache, source, image, lock)
    if not directory.exists():
        return None
    return _verify_cache(directory, source, lock, prepared_sha256), directory


def _require_saved_digest(work: Path, prepared_sha256):
    if prepared_sha256 and tree_digest(work) != prepared_sha256:
        raise ExperimentError("rebuilt MCP content does not match the saved prepared tree")


def prepare_sources(document, cache: Path, image: str, *, image_id: str | None = None):
    # Image tags can move; installation caches belong to the actual image.
    cache_image = image_id or image
    result = []
    for raw in document.get("servers", []):
        if "source" not in raw:
            result.append(raw)
            continue
        source = source_spec(raw["source"])
        prepared_sha256 = raw.get("prepared_sha256")
        if source["type"] == "npm":
            had_lock = "lock" in raw
            lock = validate_lock(raw["lock"] if had_lock else _resolve_npm_lock(source, image, cache))
            # A saved lock may reuse a verified cache. A first resolve installs
            # fresh so a pre-seeded cache cannot replace the registry pin.
            hit = _reuse(cache, source, cache_image, lock, prepared_sha256) if had_lock or prepared_sha256 else None
            if hit:
                result.append(_prepared(raw, source, *hit))
                continue
            cache.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=cache) as tmp:
                work = Path(tmp)
                _install_npm(work, source, lock, image)
                _require_saved_digest(work, prepared_sha256)
                if not had_lock and not prepared_sha256 and _cache_dir(cache, source, cache_image, lock).exists():
                    fresh = tree_digest(work)
                    frozen, directory = _verify_cache(_cache_dir(cache, source, cache_image, lock), source, lock, fresh), _cache_dir(cache, source, cache_image, lock)
                    result.append(_prepared(raw, source, frozen, directory))
                    continue
                frozen = _publish(work, cache, source, cache_image, lock)
            result.append(_prepared(raw, source, frozen, _cache_dir(cache, source, cache_image, lock)))
            continue
        lookup = raw["lock"] if "lock" in raw else None
        hit = _reuse(cache, source, cache_image, lookup, prepared_sha256)
        if hit:
            result.append(_prepared(raw, source, *hit))
            continue
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            work = Path(tmp)
            checkout, lock = _checkout_git(work, source, lookup)
            if (checkout / "package.json").exists():
                _run(npm_command(checkout, image, "ci", "--no-audit", "--fund=false"))
            hit = _reuse(cache, source, cache_image, lock, prepared_sha256)
            if hit:
                result.append(_prepared(raw, source, *hit))
                continue
            _require_saved_digest(work, prepared_sha256)
            frozen = _publish(work, cache, source, cache_image, lock)
        result.append(_prepared(raw, source, frozen, _cache_dir(cache, source, cache_image, frozen["lock"])))
    return {"servers": result}
