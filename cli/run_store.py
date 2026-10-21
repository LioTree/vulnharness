"""Run identity: target-id, run-id, container/project name, index."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cli.home import Home

DOCKER_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")
TAG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def utc_tag() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def utc_tag_precise() -> str:
    """Use a higher-resolution UTC timestamp only when a second is occupied."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")


def validate_tag(tag: str) -> str:
    t = (tag or "").strip()
    if not t or not TAG_RE.match(t):
        raise ValueError(f"invalid run id: {tag!r} (use A-Za-z0-9._-)")
    return t


def sanitize_docker_token(raw: str, *, fallback: str = "target", max_len: int = 40) -> str:
    token = DOCKER_SAFE.sub("-", (raw or "").strip()).strip("-_.")
    token = token or fallback
    return token[:max_len]


def target_id(path: Path, name: str | None = None) -> str:
    if name:
        return sanitize_docker_token(name, fallback="target", max_len=48)
    resolved = path.resolve()
    slug = sanitize_docker_token(resolved.name, fallback="target", max_len=32)
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}"


def display_name(path: Path, name: str | None = None) -> str:
    if name:
        return sanitize_docker_token(name, fallback="target", max_len=40)
    return sanitize_docker_token(path.resolve().name, fallback="target", max_len=40)


def project_name(
    dir_name: str,
    run_id: str,
    target_id: str | None = None,
    condition_id: str | None = None,
) -> str:
    run_id = validate_tag(run_id)
    base = sanitize_docker_token(dir_name, fallback="target", max_len=40)
    suffix = ""
    if target_id:
        seed = f"{target_id}:{condition_id or ''}"
        suffix = "-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
    name = f"vh-{base}-{run_id}{suffix}"
    return name[:128]


@dataclass(frozen=True)
class RunRef:
    target: Path
    target_id: str
    name: str
    run_id: str
    run_dir: Path
    engine_dir: Path
    project: str

    @property
    def compose_file(self) -> Path:
        return self.engine_dir / "docker-compose.yaml"


def default_run_dir(home: Home, tid: str, run_id: str) -> Path:
    return home.runs_root / tid / run_id


def condition_run_dir(home: Home, tid: str, condition: str, run_id: str) -> Path:
    return home.runs_root / tid / "tasks" / condition / "runs" / run_id


def engine_dir_for(home: Home, project: str) -> Path:
    return home.engine_root / project


def new_run_id(tag: str | None = None) -> str:
    """A fresh run id is globally unique, not just unique within one condition."""
    if tag:
        return validate_tag(tag)
    return validate_tag(f"{utc_tag()}-{secrets.token_hex(3)}")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_run(
    home: Home,
    ref: RunRef,
    *,
    extra_mounts: list[dict[str, Any]] | None = None,
    model: str | None = None,
    effort: str | None = None,
    thinking: str | None = None,
    harness: str | None = None,
    image: str | None = None,
    condition: str | None = None,
    prompt: str | None = None,
    experiment_input: dict[str, str] | None = None,
    target_digest: str | None = None,
    agents_digest: str | None = None,
) -> None:
    with home.index_transaction() as index:
        index["targets"][ref.target_id] = {
            "path": str(ref.target),
            "name": ref.name,
            "last_run_id": ref.run_id,
            "last_project": ref.project,
            "last_run_dir": str(ref.run_dir),
        }
        rec: dict[str, Any] = {
            "run_id": ref.run_id,
            "target_id": ref.target_id,
            "target": str(ref.target),
            "name": ref.name,
            "run_dir": str(ref.run_dir),
            "engine_dir": str(ref.engine_dir),
            "project": ref.project,
            "updated": now_iso(),
        }
        if extra_mounts is not None:
            rec["extra_mounts"] = extra_mounts
        if model:
            rec["model"] = model
        if effort:
            rec["effort"] = effort
        if thinking:
            rec["thinking"] = thinking
        if harness:
            rec["harness"] = harness
        if image:
            rec["image"] = image
        if condition:
            rec["condition"] = condition
        if prompt:
            rec["prompt"] = prompt
        if experiment_input is not None:
            rec["experiment_input"] = dict(experiment_input)
        if target_digest:
            rec["target_digest"] = target_digest
        if agents_digest:
            rec["agents_digest"] = agents_digest
        bucket = index["runs"].setdefault(ref.target_id, {})
        if not isinstance(bucket, dict):
            bucket = {}
            index["runs"][ref.target_id] = bucket
        bucket[ref.run_id] = rec
    meta = {
        "target": str(ref.target),
        "target_id": ref.target_id,
        "name": ref.name,
        "run_id": ref.run_id,
        "project": ref.project,
    }
    if extra_mounts is not None:
        meta["extra_mounts"] = extra_mounts
    if model:
        meta["model"] = model
    if effort:
        meta["effort"] = effort
    if thinking:
        meta["thinking"] = thinking
    if harness:
        meta["harness"] = harness
    if image:
        meta["image"] = image
    if condition:
        meta["condition"] = condition
    if prompt:
        meta["prompt"] = prompt
    if experiment_input is not None:
        meta["experiment_input"] = dict(experiment_input)
    if target_digest:
        meta["target_digest"] = target_digest
    if agents_digest:
        meta["agents_digest"] = agents_digest
    ref.engine_dir.mkdir(parents=True, exist_ok=True)
    (ref.engine_dir / "run.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def run_by_id(home: Home, tid: str, run_id: str) -> dict[str, Any] | None:
    index = home.load_index()
    bucket = index.get("runs", {}).get(tid)
    if not isinstance(bucket, dict):
        return None
    run = bucket.get(run_id)
    if isinstance(run, dict):
        run = dict(run)
        run.setdefault("run_id", run_id)
        return run
    return None


def run_ref_from_record(
    home: Home, record: dict[str, Any], *, target: Path | None = None
) -> RunRef:
    dest = Path(str(record["run_dir"])).resolve()
    rid = validate_tag(str(record.get("run_id") or dest.name))
    stored_target = Path(str(record.get("target") or dest)).resolve()
    path = target.resolve() if target is not None else stored_target
    label = str(record.get("name") or display_name(path))
    tid = str(record.get("target_id") or target_id(path))
    project = str(record.get("project") or project_name(label, rid))
    engine = Path(str(record.get("engine_dir") or engine_dir_for(home, project))).resolve()
    return RunRef(
        target=path,
        target_id=tid,
        name=label,
        run_id=rid,
        run_dir=dest,
        engine_dir=engine,
        project=project,
    )


def iter_runs(home: Home, tid: str | None = None) -> list[dict[str, Any]]:
    index = home.load_index()
    buckets = index.get("runs") or {}
    if not isinstance(buckets, dict):
        return []
    items: list[dict[str, Any]] = []
    keys = [tid] if tid else list(buckets)
    for key in keys:
        bucket = buckets.get(key)
        if not isinstance(bucket, dict):
            continue
        for rid, rec in bucket.items():
            if not isinstance(rec, dict):
                continue
            item = dict(rec)
            item.setdefault("run_id", rid)
            item.setdefault("target_id", key)
            items.append(item)
    items.sort(key=lambda rec: str(rec.get("updated") or rec.get("run_id") or ""), reverse=True)
    return items


def last_run(home: Home, tid: str) -> dict[str, Any] | None:
    index = home.load_index()
    target = index.get("targets", {}).get(tid)
    if not isinstance(target, dict):
        return None
    run_id = target.get("last_run_id")
    if not run_id:
        return None
    return run_by_id(home, tid, str(run_id))


def resolve_run_ref(
    home: Home,
    *,
    target: Path,
    name: str | None = None,
    run_id: str | None = None,
    run_dir: Path | None = None,
    fresh: bool = False,
    continue_last: bool = False,
    condition_id: str | None = None,
) -> RunRef:
    target = target.resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"target is not a directory: {target}")
    tid = target_id(target, name)
    label = display_name(target, name)

    if run_dir is not None:
        run_dir = run_dir.resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        rid = run_id or (run_dir.name if TAG_RE.match(run_dir.name) else utc_tag())
        rid = validate_tag(rid)
        project = project_name(label, rid, tid, condition_id)
        return RunRef(
            target=target,
            target_id=tid,
            name=label,
            run_id=rid,
            run_dir=run_dir,
            engine_dir=engine_dir_for(home, project),
            project=project,
        )

    if continue_last and not fresh:
        prev = run_by_id(home, tid, run_id) if run_id else last_run(home, tid)
        if not prev:
            raise FileNotFoundError(
                f"no previous run for target {tid} ({target})"
                + (f" id {run_id}" if run_id else "")
            )
        return run_ref_from_record(home, prev, target=target)

    rid = new_run_id(run_id)

    def destination(candidate: str) -> Path:
        if condition_id:
            return condition_run_dir(home, tid, condition_id, candidate)
        return default_run_dir(home, tid, candidate)

    if run_id is None:
        # Keep ordinary IDs compact, but use a higher-resolution UTC timestamp
        # on a collision. A numeric suffix is not a timestamp and can make two
        # simultaneous harness starts look like one run.
        bucket = home.load_index().get("runs", {}).get(tid, {})
        if not isinstance(bucket, dict):
            bucket = {}

        while True:
            dest = destination(rid)
            if rid in bucket:
                rid = new_run_id()
                continue
            try:
                # Reserve atomically so parallel `up` calls cannot choose the
                # same run directory between a check and its creation.
                dest.mkdir(parents=True, exist_ok=False)
                break
            except FileExistsError:
                rid = new_run_id()
    else:
        dest = destination(rid)
        if fresh:
            try:
                dest.mkdir(parents=True, exist_ok=False)
            except FileExistsError as exc:
                raise FileExistsError(
                    f"run id {rid!r} already exists for this target; choose a new id or resume it"
                ) from exc
        else:
            dest.mkdir(parents=True, exist_ok=True)
    project = project_name(label, rid, tid, condition_id)
    return RunRef(
        target=target,
        target_id=tid,
        name=label,
        run_id=rid,
        run_dir=dest,
        engine_dir=engine_dir_for(home, project),
        project=project,
    )
