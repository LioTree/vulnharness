"""Host CLI: resident home runs under ~/.vulnharness.

Never pass docker compose -p.
Never down grok-oauth unless --include-grok-oauth.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from cli.credentials import stage_run_credentials, sync_staged_writeback, stage_auth
from cli.condition import skill_records
from cli.experiment import (
    SCHEMA,
    CAPACITY_SCHEMA,
    STRICT_SCHEMA,
    CURRENT_SCHEMAS,
    LEGACY_SCHEMA,
    SAVED_SCHEMAS,
    ExperimentError,
    canonical_json,
    condition_id_v2,
    derive_v4_models,
    derive_v5_models,
    loads_strict_json,
    mcp_condition,
    read_condition_v2,
    write_condition_v2,
)
from cli.experiment_file import ExperimentFile, load_experiment_file
from cli.target_store import TargetObject, TargetStore, TargetStoreError
from cli.launch import (
    assemble_experiment,
    dump_experiment,
    load_home_providers,
    public_experiment,
    resolve_mcp,
    stage_mcp,
    staged_mcp_matches,
    v2_files,
)
from cli.compose_gen import (
    mount_from_record,
    mounts_from_config,
    parse_mount,
    write_compose,
)
from cli.harness import read_manifest
from cli.mcp_sources import prepare_sources, reuse_saved_locks
from cli.home import Home, default_home
from cli.provenance import run_provenance
from cli.run_store import (
    RunRef,
    iter_runs,
    last_run,
    record_run,
    resolve_run_ref,
    run_by_id,
    run_ref_from_record,
    target_id,
)
from cli.save import save_catalog
from cli.skills_lock import discover_skills, write_skills_lock

GROK_OAUTH_NAMES = frozenset({"grok-oauth", "vulnharness-grok-oauth"})
DEFAULT_SERVICE = "vulnharness"
DEFAULT_EXEC = ("tmux", "attach", "-t", "vulnharness")
COMPOSE_SUBCOMMANDS = frozenset(
    {"build", "config", "cp", "create", "down", "exec", "images", "kill", "logs", "pause", "ps", "pull", "push", "restart", "rm", "run", "start", "stop", "top", "unpause", "up", "wait"}
)


def has_compose_project_flag(args: tuple[str, ...]) -> bool:
    """Check global compose options only, not arguments passed to a container."""
    for arg in args:
        if arg in COMPOSE_SUBCOMMANDS:
            return False
        if arg in {"-p", "--project-name"} or arg.startswith("--project-name="):
            return True
    return False


def home_from_args(args: argparse.Namespace) -> Home:
    raw = getattr(args, "home", None)
    return Home(Path(raw).resolve() if raw else default_home())


def target_from_args(args: argparse.Namespace) -> Path:
    if getattr(args, "target", None):
        return Path(args.target).resolve()
    return Path.cwd().resolve()


def is_grok_oauth_name(name: str) -> bool:
    return name in GROK_OAUTH_NAMES or "grok-oauth" in name


def compose_run(
    ref: RunRef, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    if has_compose_project_flag(args):
        raise SystemExit("error: docker compose -p is forbidden")
    cmd = ["docker", "compose", "-f", str(ref.compose_file), *args]
    proc = subprocess.run(cmd, cwd=ref.engine_dir, text=True)
    if check and proc.returncode != 0:
        raise SystemExit(proc.returncode)
    return proc


def _compose_ps_names(cwd: Path, *extra: str, compose_file: Path | None = None) -> list[str]:
    cmd = ["docker", "compose"]
    if compose_file is not None:
        cmd.extend(["-f", str(compose_file)])
    cmd.extend(["ps", "--format", "{{.Name}}", *extra])
    proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def run_container_names(ref: RunRef, *, all_containers: bool = False) -> list[str]:
    extra = ("-a",) if all_containers else ("--status", "running")
    if not ref.compose_file.is_file():
        return []
    return _compose_ps_names(ref.engine_dir, *extra, compose_file=ref.compose_file)


def exec_tty_flags(*, no_tty: bool, isatty: bool | None = None) -> list[str]:
    if no_tty:
        return ["-T"]
    if isatty is None:
        isatty = sys.stdout.isatty()
    return ["-it"] if isatty else ["-T"]


def refuse_grok_oauth(project: str, include: bool) -> None:
    if include or not is_grok_oauth_name(project):
        return
    raise SystemExit(
        f"error: refusing to touch {project} (grok-oauth). "
        "Pass --include-grok-oauth only if the user named it."
    )


def require_secrets(home: Home, harness: str, requires: tuple[str, ...] | list[str]) -> None:
    missing = home.missing_secrets(harness, requires)
    if not missing:
        return
    profile = home.profile_dir(harness)
    raise SystemExit(
        f"error: missing {', '.join(missing)} in {profile}\n"
        f"The {harness} image expects those files in its profile."
    )


def resolve_effort(args: argparse.Namespace, prev: dict) -> str | None:
    effort = (getattr(args, "effort", None) or "").strip()
    thinking = (getattr(args, "thinking", None) or "").strip()
    if effort and thinking and effort != thinking:
        raise SystemExit("error: --effort and --thinking disagree")
    chosen = effort or thinking
    if not chosen:
        chosen = str(prev.get("effort") or prev.get("thinking") or "").strip()
    return chosen or None


def resolve_run_id(args: argparse.Namespace) -> str | None:
    return getattr(args, "run_id", None)


def resolve_up_ref(
    home: Home, args: argparse.Namespace, *, condition: str | None = None
) -> RunRef:
    target = target_from_args(args)
    run_dir = Path(args.run_dir).resolve() if args.run_dir else None
    fresh = bool(args.fresh)
    run_id = resolve_run_id(args)
    tid = target_id(target, args.name)
    if run_dir is not None:
        return resolve_run_ref(
            home,
            target=target,
            name=args.name,
            run_id=run_id,
            run_dir=run_dir,
        )
    if fresh:
        return resolve_run_ref(
            home,
            target=target,
            name=args.name,
            run_id=run_id,
            fresh=True,
            condition_id=condition,
        )
    if run_id:
        prev = run_by_id(home, tid, run_id)
        if prev:
            explicit = Path(args.target).resolve() if args.target else None
            return run_ref_from_record(home, prev, target=explicit)
        return resolve_run_ref(
            home,
            target=target,
            name=args.name,
            run_id=run_id,
            fresh=True,
            condition_id=condition,
        )
    if condition:
        if not fresh:
            previous = last_run(home, tid)
            if previous and previous.get("condition") == condition:
                explicit = Path(args.target).resolve() if args.target else None
                return run_ref_from_record(home, previous, target=explicit)
        for rec in iter_runs(home, tid):
            if rec.get("condition") == condition:
                explicit = Path(args.target).resolve() if args.target else None
                return run_ref_from_record(home, rec, target=explicit)
        return resolve_run_ref(
            home, target=target, name=args.name, fresh=True, condition_id=condition
        )
    if last_run(home, tid):
        return resolve_run_ref(
            home, target=target, name=args.name, continue_last=True
        )
    return resolve_run_ref(
        home, target=target, name=args.name, fresh=True, condition_id=condition
    )


def resolve_existing_ref(home: Home, args: argparse.Namespace) -> RunRef:
    target = target_from_args(args)
    run_dir = Path(args.run_dir).resolve() if args.run_dir else None
    if run_dir is not None:
        return resolve_run_ref(
            home,
            target=target,
            name=args.name,
            run_id=resolve_run_id(args),
            run_dir=run_dir,
        )
    run_id = resolve_run_id(args)
    tid = target_id(target, args.name)
    if run_id:
        prev = run_by_id(home, tid, run_id)
        if not prev:
            raise FileNotFoundError(f"unknown run id {run_id} for target {tid}")
        explicit = Path(args.target).resolve() if args.target else None
        return run_ref_from_record(home, prev, target=explicit)
    return resolve_run_ref(
        home,
        target=target,
        name=args.name,
        continue_last=True,
    )


def project_file(home: Home, tid: str) -> Path:
    return home.runs_root / tid / "project.json"


def prompt_from_args(args: argparse.Namespace, prev: dict) -> str:
    if getattr(args, "prompt_file", None) and getattr(args, "task", None):
        raise SystemExit("error: pass --prompt-file or --task, not both")
    if getattr(args, "prompt_file", None):
        return Path(args.prompt_file).read_bytes().decode("utf-8")
    if args.task:
        return args.task
    return str(prev.get("prompt") or "")


def refuse_fetch_with_live_run(home: Home, tid: str) -> None:
    """Do not let a host fetch mutate a source tree visible to a live run."""
    live: list[str] = []
    for record in iter_runs(home, tid):
        ref = run_ref_from_record(home, record)
        containers = run_container_names(ref)
        if containers:
            live.extend(containers)
    if live:
        raise SystemExit(
            "error: refusing --fetch while this target has a running container: "
            + ", ".join(live)
            + "; stop the run first"
        )


def image_digest(image: str) -> str:
    proc = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


REAL_PROMPT_PHASES = frozenset({"prompt-started", "resumed", "prompt-finished"})


def prompt_already_running(running: bool, status: dict, *, verify_only: bool, fresh: bool) -> bool:
    """A verify-only status is not a started prompt and must not block the next up."""
    if not running or fresh or verify_only:
        return False
    return status.get("phase") in REAL_PROMPT_PHASES


def check_experiment_file_snapshot(ref: RunRef, source: ExperimentFile) -> bool:
    """Reject accidental reuse of a run with different non-hash inputs.

    The source snapshot lives in the private engine directory, not in the target
    tree or public benchmark archive. The return value says this is an existing
    prepared run.
    """
    snapshot = ref.engine_dir / "experiment-file.json"
    if snapshot.is_file():
        if snapshot.read_bytes() != source.raw:
            raise SystemExit(
                "error: this run was prepared from different experiment-file bytes; "
                "use --new to preserve both provider/provenance configurations"
            )
        return True
    if ref.run_dir.is_dir() and any(ref.run_dir.iterdir()):
        raise SystemExit(
            "error: this run predates --experiment-file; use --new instead of "
            "rewriting its run provenance"
        )
    return False


def _read_json_object(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _explicit_roles(args: argparse.Namespace) -> list[str]:
    return [str(item).strip() for item in (getattr(args, "role", None) or []) if str(item).strip()]


def _load_saved_json(path: Path) -> dict:
    try:
        data = loads_strict_json(path.read_text(encoding="utf-8"))
    except (OSError, ExperimentError) as exc:
        raise SystemExit(f"error: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"error: {path} must be a JSON object")
    return data


def _require_known_schema(saved: dict, path: Path) -> None:
    schema = saved.get("schema")
    if schema not in SAVED_SCHEMAS:
        raise SystemExit(
            f"error: unknown saved experiment schema: {schema!r}; refusing to fall back"
        )


def _require_condition_identity(task_dir: Path, run_dir: Path, saved: dict) -> None:
    """Refuse a resume whose directory, snapshot, provenance, and public record disagree.

    Normalized history uses this same gate. There is no bypass.
    """
    on_disk = read_condition_v2(task_dir)
    on_disk_id = condition_id_v2(on_disk)
    if task_dir.name != on_disk_id:
        raise SystemExit(
            f"error: {task_dir} directory name {task_dir.name} does not match condition hash {on_disk_id}"
        )
    schema = on_disk["schema"].strip()
    image = on_disk["image"].strip()
    models = on_disk["models"]
    if (
        saved.get("schema") != schema
        or saved.get("image") != image
        or canonical_json(saved.get("models")) != models
    ):
        raise SystemExit(f"error: {task_dir} condition files do not match the saved experiment")
    provenance_path = run_dir / "provenance.json"
    public_path = run_dir / "experiment-public.json"
    if not provenance_path.is_file() or not public_path.is_file():
        raise SystemExit(
            f"error: {run_dir} is missing provenance or experiment-public.json; refusing to resume"
        )
    provenance = _load_saved_json(provenance_path)
    public = _load_saved_json(public_path)
    if provenance.get("condition_schema") != schema or canonical_json(provenance.get("models")) != models:
        raise SystemExit(f"error: {provenance_path} does not match the condition files")
    recorded_image = provenance.get("image")
    if isinstance(recorded_image, dict) and recorded_image.get("tag") not in (None, image):
        raise SystemExit(f"error: {provenance_path} image tag does not match the condition")
    if (
        public.get("schema") != schema
        or public.get("image") != image
        or canonical_json(public.get("models")) != models
    ):
        raise SystemExit(f"error: {public_path} does not match the condition files")


def _lineage_record(home: Home, tid: str, args: argparse.Namespace, prev: dict) -> dict:
    """The run whose saved snapshot supplies locks: the named run, else the previous run."""
    if not getattr(args, "fresh", False) and getattr(args, "run_id", None):
        record = run_by_id(home, tid, args.run_id)
        if record and (Path(str(record.get("engine_dir") or "")) / "experiment.json").is_file():
            return record
    if prev.get("engine_dir") and (Path(str(prev.get("engine_dir"))) / "experiment.json").is_file():
        return prev
    return {}


def _load_lineage(record: dict) -> dict:
    if not record:
        return {}
    path = Path(record["engine_dir"]) / "experiment.json"
    saved = _load_saved_json(path)
    _require_known_schema(saved, path)
    run_dir = record.get("run_dir")
    if run_dir:
        task_dir = Path(run_dir).parent.parent
        if (task_dir / "schema").is_file():
            _require_condition_identity(task_dir, Path(run_dir), saved)
    return saved


def _lock_snapshot(home: Home, tid: str, args: argparse.Namespace, prev: dict) -> dict:
    """Dependency locks come from the run being continued, or the previous run on --new."""
    return _load_lineage(_lineage_record(home, tid, args, prev))


def launch_experiment(
    args: argparse.Namespace,
    *,
    home: Home,
    target: Path,
    tid: str,
    cfg: dict,
    frozen: dict,
    harness: str,
    image: str,
    manifest,
    prev: dict,
    experiment_file: ExperimentFile | None = None,
) -> int:
    if manifest.native is None:
        raise SystemExit(f"error: {image} has no native TUI command")
    lock_snapshot = _lock_snapshot(home, tid, args, prev)
    schema = LEGACY_SCHEMA if not getattr(args, "fresh", False) and lock_snapshot.get("schema") == LEGACY_SCHEMA else SCHEMA
    declared_models = None
    if experiment_file is not None:
        # The input version determines the condition version; never upgrade v1.
        schema = experiment_file.condition_schema
        declared_models = experiment_file.models
        main_slot = experiment_file.models["main"]
        if schema == STRICT_SCHEMA:
            model = main_slot["model"]
            effort = main_slot["effort"]
            roles = []
        else:
            model = main_slot["id"]
            effort = main_slot["effort"]
            roles = [
                f"{name}={role['id']}:{role['effort']}"
                for name, role in experiment_file.models["roles"].items()
            ]
        mcp_input = experiment_file.mcp
        providers = experiment_file.providers
        prompt = experiment_file.prompt
        if not prompt.strip():
            raise SystemExit("error: prompt_file must contain a non-empty first prompt")
    else:
        # A v4/v5 lineage keeps its declared windows. Whitespace flags are not
        # changes. A model with no unambiguous window requires an experiment
        # file; the CLI does not guess or downgrade to a capacity-free schema.
        explicit_model = str(getattr(args, "model", None) or "").strip()
        explicit_roles = _explicit_roles(args)
        models_obj = lock_snapshot.get("models") if isinstance(lock_snapshot.get("models"), dict) else {}
        main_slot = models_obj.get("main") if isinstance(models_obj.get("main"), dict) else {}
        baseline = _lineage_record(home, tid, args, prev) or prev
        model = explicit_model or str(main_slot.get("model") or main_slot.get("id") or baseline.get("model") or "").strip()
        baseline_effort = str(main_slot.get("effort") or baseline.get("effort") or baseline.get("thinking") or "").strip()
        effort = resolve_effort(args, {"effort": baseline_effort}) or ""
        if not model or not effort:
            raise SystemExit("error: experiments require --model model and --effort")
        previous_effective = lock_snapshot
        if lock_snapshot.get("schema") == STRICT_SCHEMA:
            schema = STRICT_SCHEMA
            try:
                declared_models = derive_v5_models(
                    models_obj, model=model, effort=effort, role_specs=explicit_roles or None,
                )
            except ExperimentError as exc:
                raise SystemExit(f"error: {exc}") from exc
            model = declared_models["main"]["model"]
            effort = declared_models["main"]["effort"]
            roles = []
        elif lock_snapshot.get("schema") == CAPACITY_SCHEMA:
            schema = CAPACITY_SCHEMA
            try:
                declared_models = derive_v4_models(
                    models_obj, model=model, effort=effort, role_specs=explicit_roles or None,
                )
            except ExperimentError as exc:
                raise SystemExit(f"error: {exc}") from exc
            roles = []
        else:
            roles = list(explicit_roles)
            if not roles:
                roles = [
                    f"{name}={role['id']}:{role['effort']}"
                    for name, role in (models_obj.get("roles") or {}).items()
                    if isinstance(role, dict)
                ]
        if getattr(args, "mcp_file", None):
            mcp_input = json.loads(Path(args.mcp_file).read_text(encoding="utf-8"))
        else:
            mcp_input = previous_effective.get("mcp") or {"servers": []}
        providers = previous_effective.get("providers") or load_home_providers(home)
        prompt_base = lock_snapshot.get("prompt") if isinstance(lock_snapshot.get("prompt"), str) else str(baseline.get("prompt") or "")
        prompt = prompt_from_args(args, {"prompt": prompt_base})
    if effort and not manifest.effort:
        raise SystemExit(f"error: harness {harness} does not accept --effort")
    mcp_input = reuse_saved_locks(mcp_input, lock_snapshot)
    digest = image_digest(image)
    if schema in CURRENT_SCHEMAS:
        mcp_condition(mcp_input)  # Reject unversioned sources before preparation.
        prior_record = (run_by_id(home, tid, args.run_id) if not getattr(args, "fresh", False) and getattr(args, "run_id", None) else prev) or {}
        prior_provenance = _read_json_object(Path(prior_record.get("run_dir", "/nonexistent")) / "provenance.json")
        if lock_snapshot.get("image") != image or (prior_provenance.get("image") or {}).get("id") != digest:
            for server in mcp_input.get("servers", []):
                server.pop("prepared_sha256", None)
    mcp_input = prepare_sources(mcp_input, home.root / "cache" / "mcp", image, image_id=digest if schema in CURRENT_SCHEMAS else None)
    experiment, models = assemble_experiment(
        image=image,
        model=model,
        effort=effort,
        roles=roles,
        mcp=mcp_input,
        providers=providers,
        legacy=schema == LEGACY_SCHEMA,
        declared_models=declared_models,
        schema=schema,
    )
    if not manifest.auth_schema:
        require_secrets(home, manifest.id, manifest.requires)
    skill_config = (
        {"skills": list(experiment_file.skills)}
        if experiment_file is not None
        else {"skills": frozen.get("skills") or []}
    )
    checkouts = home.ensure_skill_checkouts(skill_config)
    skill_text, skill_digest = skill_records(checkouts, strict=schema in CURRENT_SCHEMAS)
    fetch = getattr(args, "fetch", None)
    pinned = resolve_mcp(mcp_input, legacy=schema == LEGACY_SCHEMA) if mcp_input.get("servers") else {"servers": []}
    experiment["mcp"] = pinned
    experiment["schema"] = schema
    if schema in CURRENT_SCHEMAS:
        for server in pinned.get("servers", []):
            server.pop("content_sha256", None)
    files, cond = v2_files(
        image=image, models=models, prompt=prompt, skills=skill_text, mcp=pinned, schema=schema
    )
    ref = resolve_up_ref(home, args, condition=cond)
    extras = mounts_from_config(home, cfg) + [parse_mount(spec) for spec in (args.mount or [])]
    snapshot = ref.engine_dir / "experiment.json"
    effective = {
        **experiment,
        "mcp_recording": manifest.mcp_recording,
        "prompt": prompt,
        "skills": {"sources": skill_config["skills"], "pins": skill_text},
        "environment": {
            "runtime": cfg.get("runtime"),
            "extra_hosts": cfg.get("extra_hosts") or [],
            "mounts": [m.as_record() for m in extras],
        },
    }
    has_file_snapshot = snapshot.is_file()
    explicit_environment = bool(args.mount or getattr(args, "refresh_environment", False) or (experiment_file and experiment_file.environment))
    if not has_file_snapshot and prev.get("condition") == cond and prev.get("engine_dir") and not explicit_environment:
        old_snapshot = Path(prev["engine_dir"]) / "experiment.json"
        if old_snapshot.is_file():
            old_environment = _load_saved_json(old_snapshot).get("environment")
            if old_environment:
                effective["environment"] = old_environment
                cfg = {**cfg, **old_environment}
                extras = [mount_from_record(m) for m in old_environment["mounts"]]
    if has_file_snapshot:
        saved = _load_saved_json(snapshot)
        _require_known_schema(saved, snapshot)
        if "environment" in saved:
            if explicit_environment and effective["environment"] != saved["environment"]:
                raise SystemExit("error: run environment changed; use --new")
            # Environment is frozen per run. Global defaults cannot mutate it.
            effective["environment"] = saved["environment"]
            cfg = {**cfg, **saved["environment"]}
            extras = [mount_from_record(m) for m in saved["environment"]["mounts"]]
            if effective != saved:
                raise SystemExit("error: effective experiment configuration changed; use --new")
        else:
            # Historical snapshots have no environment object. Keep using the
            # recorded runtime/hosts and do not rewrite the snapshot.
            provenance_path = ref.run_dir / "provenance.json"
            if provenance_path.is_file():
                old_provenance = _read_json_object(provenance_path)
                if old_provenance.get("runtime"):
                    cfg = {**cfg, "runtime": old_provenance["runtime"]}
                if "extra_hosts" in old_provenance:
                    cfg = {**cfg, "extra_hosts": old_provenance["extra_hosts"]}
            if experiment_file is not None:
                check_experiment_file_snapshot(ref, experiment_file)
    if has_file_snapshot:
        if fetch and has_file_snapshot:
            raise SystemExit("error: --fetch on an existing run requires --new")
        provenance_path = ref.run_dir / "provenance.json"
        if has_file_snapshot and provenance_path.is_file():
            previous_provenance = _load_saved_json(provenance_path)
            previous_image = previous_provenance.get("image") or {}
            if isinstance(previous_image, dict) and previous_image.get("id") != (digest or None):
                raise SystemExit(
                    "error: the local image digest changed for this condition; use --new "
                    "to retain the original run provenance"
                )
    running = run_container_names(ref)
    from cli.native import status as native_status, wait_ready, send as native_send
    existing_status = native_status(ref.run_dir)
    if prompt_already_running(
        bool(running),
        existing_status,
        verify_only=bool(getattr(args, "verify_only", False)),
        fresh=bool(getattr(args, "fresh", False)),
    ):
        print(f"[ok] already up {ref.project} ({', '.join(running)})", file=sys.stderr)
        print(f"[ok] run {ref.run_dir}", file=sys.stderr)
        return 0
    task_dir = ref.run_dir.parent.parent
    if (task_dir / "schema").is_file():
        if has_file_snapshot:
            _require_condition_identity(task_dir, ref.run_dir, saved)
        if read_condition_v2(task_dir) != files:
            raise SystemExit(f"error: {task_dir} condition files do not match this run")
    target_store = TargetStore(home.root / "targets")
    mount_target: Path | None = None
    target_binding: dict[str, Any] | None = None
    agents_binding: dict[str, Any] | None = None
    agents_path: Path | None = None
    binding_path = ref.run_dir / "target.json"
    recorded_provenance: dict[str, Any] = {}
    if has_file_snapshot:
        provenance_path = ref.run_dir / "provenance.json"
        if provenance_path.is_file():
            recorded_provenance = _load_saved_json(provenance_path)
        if binding_path.is_file():
            target_binding = _load_saved_json(binding_path)
            if not isinstance(recorded_provenance.get("target"), dict):
                raise SystemExit("error: target.json exists without target provenance")
            bound = str(target_binding.get("digest") or "")
            if not bound:
                raise SystemExit(f"error: target binding has no digest: {binding_path}")
            requested_object = getattr(args, "target_object", None)
            if requested_object and str(requested_object) != bound:
                raise SystemExit(
                    "error: this run is bound to a different target; use --new "
                    "to start a separate run"
                )
            recorded_target = recorded_provenance.get("target")
            if isinstance(recorded_target, dict) and recorded_target.get("digest") not in (None, bound):
                raise SystemExit(
                    "error: target.json and provenance disagree on the target digest"
                )
            try:
                mount_target = target_store.load(bound).tree
            except TargetStoreError as exc:
                raise SystemExit(f"error: recorded target is unavailable: {exc}") from exc
        elif isinstance(recorded_provenance.get("target"), dict):
            raise SystemExit(
                "error: this run recorded a target digest but target.json is missing; "
                "restore the binding or use --new"
            )
        else:
            # Historical run: no target object was ever recorded. Keep its
            # original bind, but do not pretend it is reproducible.
            mount_target = target
    else:
        if fetch and getattr(args, "target_object", None):
            raise SystemExit("error: pass --fetch or --target-object, not both")
        try:
            if getattr(args, "target_object", None):
                prepared = target_store.load(str(args.target_object))
            elif fetch:
                refuse_fetch_with_live_run(home, tid)
                prepared = target_store.prepare_fetch(Path(fetch), source=str(target))
            else:
                prepared = target_store.import_dir(target)
        except TargetStoreError as exc:
            if exc.exit_code:
                return exc.exit_code
            raise SystemExit(f"error: cannot prepare target snapshot: {exc}") from exc
        except OSError as exc:
            raise SystemExit(f"error: cannot prepare target snapshot: {exc}") from exc
        mount_target = prepared.tree
        target_binding = {
            "schema": "vulnharness.target-binding/v1",
            "digest": prepared.digest,
            "algorithm": "vulnharness.target-tree/v1",
            "files": prepared.files,
            "bytes": prepared.bytes,
            "source": str(target),
        }
        binding_path.write_text(
            json.dumps({**target_binding, "tree": str(prepared.tree)}, indent=2) + "\n",
            encoding="utf-8",
        )
        target_store.acquire_lease(prepared.digest, ref.project)
    requested_agents = getattr(args, "agents", None)
    agents_record = ref.run_dir / "agents.json"
    recorded_agents = _load_saved_json(agents_record) if agents_record.is_file() else None
    provenance_agents = recorded_provenance.get("agents")
    if has_file_snapshot and isinstance(provenance_agents, dict) and recorded_agents is None:
        raise SystemExit("error: recorded task AGENTS.md receipt is missing; use --new")
    if has_file_snapshot and recorded_agents is not None and not isinstance(provenance_agents, dict):
        raise SystemExit("error: agents.json exists without AGENTS provenance; use --new")
    if requested_agents:
        if has_file_snapshot and recorded_agents is None:
            raise SystemExit(
                "error: this run was created without a task AGENTS.md; use --new "
                "to change the contract"
            )
        try:
            agent_digest, agent_blob = target_store.agents_blob(Path(requested_agents))
        except (TargetStoreError, OSError) as exc:
            raise SystemExit(f"error: cannot prepare task AGENTS.md: {exc}") from exc
        agents_binding = {
            "schema": "vulnharness.agents-binding/v1",
            "sha256": agent_digest,
            "source": str(Path(requested_agents).expanduser().resolve()),
        }
        agents_path = agent_blob
        if recorded_agents is not None:
            if recorded_agents.get("sha256") != agent_digest:
                raise SystemExit(
                    "error: task AGENTS.md changed for this run; use --new "
                    "to keep the old contract"
                )
            agents_binding = recorded_agents
        else:
            agents_record.write_text(json.dumps(agents_binding, indent=2) + "\n", encoding="utf-8")
    elif recorded_agents is not None:
        agent_digest = str(recorded_agents.get("sha256") or "")
        if len(agent_digest) != 64 or any(char not in "0123456789abcdef" for char in agent_digest):
            raise SystemExit("error: recorded task AGENTS.md digest is invalid")
        candidate = target_store.agents_root / agent_digest
        if candidate.is_symlink() or not candidate.is_file():
            raise SystemExit(f"error: recorded task AGENTS.md is unavailable: {agent_digest}")
        if hashlib.sha256(candidate.read_bytes()).hexdigest() != agent_digest:
            raise SystemExit("error: recorded task AGENTS.md is corrupt")
        agents_binding = recorded_agents
        agents_path = candidate
    if isinstance(provenance_agents, dict) and agents_binding is not None:
        if provenance_agents.get("sha256") != agents_binding.get("sha256"):
            raise SystemExit("error: provenance and agents.json disagree on the task contract")
    if agents_path is not None:
        frozen_agents = ref.run_dir / "agents.md"
        data = agents_path.read_bytes()
        if frozen_agents.is_file() and frozen_agents.read_bytes() != data:
            raise SystemExit("error: saved task AGENTS.md differs from the recorded contract")
        if not frozen_agents.is_file():
            frozen_agents.write_bytes(data)
    if not (task_dir / "schema").is_file():
        write_condition_v2(task_dir, files)
    if fetch:
        shutil.copyfile(Path(fetch).expanduser().resolve(), ref.run_dir / "fetch.sh")
    if digest:
        (ref.run_dir / "image.digest").write_text(digest + "\n", encoding="utf-8")
    if skill_digest:
        (ref.run_dir / "skills.digest").write_text(skill_digest, encoding="utf-8")
    ref.engine_dir.mkdir(parents=True, exist_ok=True)
    mcp_dir = None
    if pinned.get("servers"):
        mcp_dir = ref.engine_dir / "mcp"
        # Do not replace a directory that a live container already has mounted.
        if running and not staged_mcp_matches(mcp_dir, pinned):
            raise SystemExit("error: live MCP mount does not match the pinned scripts")
        if not running and not staged_mcp_matches(mcp_dir, pinned):
            if mcp_dir.exists():
                raise SystemExit(
                    "error: existing staged MCP directory differs from the pin; "
                    "preserve it and use --new for a separate run"
                )
            staged = stage_mcp(mcp_input, mcp_dir, legacy=schema == LEGACY_SCHEMA)
            if schema in CURRENT_SCHEMAS:
                for server in staged.get("servers", []):
                    server.pop("content_sha256", None)
            if staged != pinned:
                raise SystemExit("error: staged MCP pin does not match the condition pin")
    if not has_file_snapshot:
        dump_experiment(snapshot, effective)
    public_path = ref.run_dir / "experiment-public.json"
    if not public_path.exists():
        public_path.write_text(json.dumps(public_experiment(effective), indent=2) + "\n", encoding="utf-8")
    provenance = run_provenance(
        target=mount_target or target,
        image=image,
        image_id=digest,
        harness_id=manifest.id,
        harness_version=manifest.version,
        profile=home.profile_dir(manifest.id),
        files=manifest.credentials,
        model=model,
        effort=effort,
        runtime=str(cfg.get("runtime") or ""),
        extra_hosts=[str(item) for item in (cfg.get("extra_hosts") or [])],
        fetch_used=bool(fetch),
        target_binding=target_binding,
        agents=agents_binding,
        provider_transport=experiment.get("providers"),
        experiment_input=(
            {"schema": experiment_file.schema, "path": str(experiment_file.path)}
            if experiment_file is not None
            else None
        ),
    )
    provenance["schema_version"] = 2
    provenance["condition_schema"] = schema
    if schema in CURRENT_SCHEMAS:
        provenance["mcp_preparation"] = [{"name": item["name"], "prepared_sha256": item["prepared_sha256"]} for item in pinned.get("servers", [])]
    provenance["behavior"] = "image-native-not-a-condition-factor"
    provenance["models"] = models
    provenance["environment"] = effective["environment"]
    if manifest.auth_schema:
        provenance["credentials"] = {"schema": manifest.auth_schema, "source": str(home.auth_path), "writeback": False}
    if not (ref.run_dir / "provenance.json").is_file():
        (ref.run_dir / "provenance.json").write_text(
            json.dumps(provenance, indent=2) + "\n", encoding="utf-8"
        )
    cfg_n = len(mounts_from_config(home, cfg))
    if manifest.auth_schema:
        credential_dir = stage_auth(home.auth_path, set(experiment["providers"]), ref.engine_dir / "credentials")
    else:
        credential_dir = stage_run_credentials(
            home.profile_dir(manifest.id),
            tuple(item.name for item in manifest.credentials),
            ref.engine_dir / "credentials",
        )
        writeback = {item.name: list(item.writeback) for item in manifest.credentials if item.writeback}
        if writeback:
            (ref.engine_dir / "credential-writeback.json").write_text(json.dumps(writeback, indent=2) + "\n", encoding="utf-8")
    write_compose(
        home,
        ref,
        image=image,
        profile=home.profile_dir(manifest.id),
        skill_checkouts=checkouts,
        files=(),
        task=prompt.strip() or None,
        mounts=extras,
        config=cfg,
        model=model,
        effort=effort,
        experiment_file=ref.engine_dir / "experiment.json",
        mcp_dir=mcp_dir,
        credential_dir=credential_dir,
        target_mount=mount_target,
        agents_path=agents_path,
    )
    record_run(
        home,
        ref,
        extra_mounts=[m.as_record() for m in extras[cfg_n:]],
        model=model,
        effort=effort,
        harness=harness,
        image=image,
        condition=cond,
        prompt=prompt or None,
        experiment_input=(
            {"schema": experiment_file.schema, "path": str(experiment_file.path)}
            if experiment_file is not None
            else None
        ),
        target_digest=(target_binding or {}).get("digest"),
        agents_digest=(agents_binding or {}).get("sha256"),
    )
    skill_metadata = [item for checkout in checkouts for item in discover_skills(checkout, kind="runtime", include_digest=schema not in CURRENT_SCHEMAS)]
    if schema in CURRENT_SCHEMAS:
        for item in skill_metadata:
            item.pop("digest", None)
    write_skills_lock(
        ref.run_dir / "skills.lock.json",
        skill_metadata,
    )
    print(f"[ok] condition {cond}", file=sys.stderr)
    print(f"[ok] project {ref.project}", file=sys.stderr)
    print(f"[ok] run     {ref.run_dir}", file=sys.stderr)
    if args.no_start:
        return 0
    compose_run(ref, "up", "-d")
    status = wait_ready(ref, previous_token=existing_status.get('token') if not running else None)
    submission = ref.run_dir / 'trajectory' / 'first-prompt.json'
    if not getattr(args, 'verify_only', False) and not submission.exists() and not status.get('has_user_prompt') and status.get('phase') == 'ready':
        native_send(ref, manifest, prompt)
        print('[ok] first prompt sent to native TUI; acceptance/completion is not inferred', file=sys.stderr)
    print(
        f"[ok] native TUI startup={status.get('phase')} mcp_verified={status.get('mcp_verified')}; "
        "continue through attach --write",
        file=sys.stderr,
    )
    return 0


def reject_experiment_file_overrides(args: argparse.Namespace) -> None:
    conflicts = []
    for attr, option in (
        ("harness", "--harness"),
        ("model", "--model"),
        ("effort", "--effort"),
        ("thinking", "--thinking"),
        ("role", "--role"),
        ("mcp_file", "--mcp-file"),
        ("prompt_file", "--prompt-file"),
        ("task", "--task"),
    ):
        value = getattr(args, attr, None)
        if value is not None and value != []:
            conflicts.append(option)
    if conflicts:
        raise SystemExit(
            "error: --experiment-file is authoritative; do not combine it with "
            + ", ".join(conflicts)
        )


def cmd_auth_migrate(args: argparse.Namespace) -> int:
    from cli.credentials import migrate_auth
    home = home_from_args(args)
    providers = set(load_home_providers(home))
    skipped: list[str] = []
    path = migrate_auth(home.root, providers, skipped)
    print(f"[ok] unified authentication saved to {path}; legacy files were preserved", file=sys.stderr)
    if skipped:
        print(
            "[ok] left OAuth providers in legacy profiles: " + ", ".join(sorted(set(skipped))),
            file=sys.stderr,
        )
    return 0


def cmd_up(args: argparse.Namespace) -> int:
    experiment_file = None
    if getattr(args, "experiment_file", None):
        reject_experiment_file_overrides(args)
        experiment_file = load_experiment_file(Path(args.experiment_file))
    home = home_from_args(args)
    if home.ensure_for_up():
        print(f"[ok] wrote {home.config_path}", file=sys.stderr)
    target = target_from_args(args)
    tid = target_id(target, args.name)
    cfg = home.load_config()
    # --new opens another run, not another condition. Keep the previous
    # condition's defaults unless the caller explicitly changes a factor.
    prev = last_run(home, tid) or {}
    configured_harnesses = home.harnesses(cfg)
    if experiment_file is not None:
        if experiment_file.image not in configured_harnesses.values():
            raise SystemExit(
                "error: experiment-file image must be present in ~/.vulnharness/config.json harnesses"
            )
        image = experiment_file.image
        manifest = read_manifest(image)
        harness = manifest.id
        if configured_harnesses.get(harness) != image:
            raise SystemExit(
                f"error: image {image!r} must be configured as harnesses[{harness!r}]"
            )
    else:
        if prev.get("experiment_input") and not (Path(prev.get("engine_dir", "/nonexistent")) / "experiment.json").is_file():
            raise SystemExit(
                "error: the previous run used --experiment-file; pass that file again for up/--new "
                "or use a separate target for legacy CLI factors"
            )
        factor = _lineage_record(home, tid, args, prev) or prev
        harness = home.resolve_harness_name(
            getattr(args, "harness", None),
            previous=str(factor.get("harness") or "") or None,
        )
        image = configured_harnesses[harness]
        manifest = read_manifest(image)
    if manifest.contract != "v3" or manifest.native is None:
        raise SystemExit("error: retired harness image; configure a native TUI image")
    if experiment_file is not None:
        cfg = {**cfg, **experiment_file.environment}
    frozen = cfg
    factor = _lineage_record(home, tid, args, prev) or prev
    previous_path = Path(factor.get("engine_dir", "/nonexistent")) / "experiment.json"
    if experiment_file is None and previous_path.is_file():
        previous_skills = _load_saved_json(previous_path).get("skills")
        if isinstance(previous_skills, dict):
            frozen = {**cfg, "skills": previous_skills.get("sources", [])}
    cfg = {
        **cfg,
        "runtime": frozen.get("runtime", cfg.get("runtime")),
        "extra_hosts": frozen.get("extra_hosts", cfg.get("extra_hosts")),
        "mounts": frozen.get("mounts", cfg.get("mounts")),
    }
    return launch_experiment(
        args,
        home=home,
        target=target,
        tid=tid,
        cfg=cfg,
        frozen=frozen,
        harness=harness,
        image=image,
        manifest=manifest,
        prev=prev,
        experiment_file=experiment_file,
    )


def cmd_down(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    ref = resolve_existing_ref(home, args)
    refuse_grok_oauth(ref.project, args.include_grok_oauth)
    if not ref.compose_file.is_file():
        raise SystemExit(f"error: no generated compose for {ref.project}")
    compose_run(ref, "down")
    _sync_legacy_credentials(home, ref)
    print(f"[ok] down {ref.project}")
    return 0


def _sync_legacy_credentials(home: Home, ref) -> None:
    spec_path = ref.engine_dir / "credential-writeback.json"
    if not spec_path.is_file():
        return
    provenance_path = ref.run_dir / "provenance.json"
    if not provenance_path.is_file():
        return
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    harness_id = str(provenance.get("harness_id") or "")
    if not harness_id or not isinstance(spec, dict):
        return
    profile = home.profile_dir(harness_id)
    for name, allowlist in spec.items():
        if not isinstance(allowlist, list) or not allowlist:
            continue
        sync_staged_writeback(profile / name, ref.engine_dir / "credentials" / name, allowlist)


def cmd_exec(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    ref = resolve_existing_ref(home, args)
    running = run_container_names(ref)
    if not running:
        raise SystemExit(f"error: no running containers for {ref.project} (vulnharness up first)")
    command = [c for c in (args.command or []) if c != "--"]
    if not command:
        record = run_by_id(home, ref.target_id, ref.run_id) or {}
        manifest = read_manifest(record['image'])
        if manifest.native is None:
            raise SystemExit('error: this historical run has no native TUI to attach')
        command = list(manifest.native.attach_write if getattr(args, 'write', False) else manifest.native.attach)
    flags = exec_tty_flags(no_tty=args.no_tty)
    proc = compose_run(ref, "exec", *flags, args.service, *command, check=False)
    return proc.returncode


def cmd_save(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    ref = resolve_existing_ref(home, args)
    readme = Path(args.readme).expanduser().resolve() if args.readme else None
    if readme is not None and not readme.is_file():
        raise SystemExit(f"error: --readme not found: {readme}")
    prev = run_by_id(home, ref.target_id, ref.run_id) or {}
    condition_dir = ref.run_dir.parent.parent
    if not (condition_dir / "image").is_file():
        recorded = prev.get("condition")
        if recorded:
            condition_dir = home.runs_root / ref.target_id / "tasks" / str(recorded)
    catalog = save_catalog(
        ref,
        Path(args.vuln_dir),
        readme=readme,
        condition_dir=condition_dir,
    )
    print(f"[ok] saved {catalog}")
    return 0


def cmd_ls(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    target = target_from_args(args)
    tid = None if args.all else target_id(target, getattr(args, "name", None))
    rows = iter_runs(home, tid)
    if not rows:
        if tid:
            print(f"no runs for {tid}", file=sys.stderr)
        else:
            print("no runs", file=sys.stderr)
        return 0
    print(f"{'TARGET':<28} {'RUN':<22} {'UPDATED':<22} {'CONTAINER':<36} RUN_DIR")
    for rec in rows:
        ref = run_ref_from_record(home, rec)
        running = run_container_names(ref)
        container = ", ".join(running) if running else "-"
        print(
            f"{str(rec.get('target_id') or ref.target_id):<28} "
            f"{str(rec.get('run_id') or ref.run_id):<22} "
            f"{str(rec.get('updated') or '-'):<22} "
            f"{container:<36} "
            f"{rec.get('run_dir') or ref.run_dir}"
        )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    target = target_from_args(args)
    tid = target_id(target, getattr(args, "name", None))
    print(f"home     {home.root}")
    print(f"target   {target}")
    print(f"id       {tid}")
    prev = last_run(home, tid)
    if not prev:
        print("run      (none)")
        return 0
    print(f"project  {prev.get('project')}")
    if prev.get("harness"):
        print(f"harness  {prev.get('harness')}")
    if prev.get("image"):
        print(f"image    {prev.get('image')}")
    print(f"run      {prev.get('run_dir')}")
    print(f"engine   {prev.get('engine_dir')}")
    ref = run_ref_from_record(home, prev)
    running = run_container_names(ref)
    print(f"container {', '.join(running) if running else '(not running)'}")
    return 0


def add_common_opts(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--home", default=None, help="override ~/.vulnharness (or VULNHARNESS_HOME)")
    sp.add_argument(
        "--target",
        default=None,
        help="plugin source dir (default: cwd)",
    )
    sp.add_argument("--run-dir", default=None, help="artifacts/session dir (default: ~/.vulnharness/runs/...)")
    sp.add_argument(
        "--name",
        default=None,
        help="stable target-id (and container name prefix); default is <dirname>-<pathhash>",
    )


def add_oauth(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "--include-grok-oauth",
        action="store_true",
        help="allow down / up on a grok-oauth-named project (only if the user named it)",
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vulnharness",
        description="Start a resident hunt from any source dir. Config and runs live in ~/.vulnharness.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    auth_migrate = sub.add_parser("auth-migrate", help="non-destructively migrate legacy profile API keys into shared auth.json")
    auth_migrate.add_argument("--home")
    auth_migrate.set_defaults(func=cmd_auth_migrate)

    up = sub.add_parser("up", help="start or resume a resident run")
    add_common_opts(up)
    up.add_argument(
        "--harness",
        default=None,
        help="harness name from config.json harnesses (default: the only one, or default_harness)",
    )
    up.add_argument("--fresh", "--new", action="store_true", help="start another session of this condition")
    up.add_argument("--fetch", default=None, help="script that prepares a fresh target snapshot before start")
    up.add_argument("--agents", default=None, help="task-owned AGENTS.md mounted read-only at /workspace/AGENTS.md")
    up.add_argument("--target-object", default=None, help="reuse a prepared target by its sha256 digest")
    up.add_argument(
        "--experiment-file",
        default=None,
        help="JSON experiment input; exclusive with factor flags",
    )
    up.add_argument("--prompt-file", default=None, help="first prompt file; stored as prompt.md")
    up.add_argument(
        "--run-id",
        dest="run_id",
        default=None,
        help="run id for this target (default: UTC stamp)",
    )
    up.add_argument(
        "--mount",
        action="append",
        default=[],
        help="extra bind SOURCE[:TARGET][:ro|:rw] (repeatable; default dest /workspace/<name>, mode ro)",
    )
    up.add_argument(
        "-t",
        "--task",
        default=None,
        help="TASK / prompt for this start (does not open a new run)",
    )
    up.add_argument(
        "--model",
        default=None,
        help="model string passed to the harness; not normalized",
    )
    up.add_argument(
        "--effort",
        default=None,
        help="effort string passed to the harness; not normalized",
    )
    up.add_argument(
        "--thinking",
        default=None,
        help="alias for --effort",
    )
    up.add_argument(
        "--role",
        action="append",
        default=[],
        help="required child role as name=provider/model:effort; rejected if the adapter cannot pin it",
    )
    up.add_argument(
        "--mcp-file",
        default=None,
        help="pinned MCP servers JSON; empty means no servers",
    )
    up.add_argument(
        "--verify-only",
        action="store_true",
        help="prepare native configuration, TUI and MCP without sending the first prompt",
    )
    up.add_argument(
        "--no-start",
        action="store_true",
        help="prepare run only; do not compose up",
    )
    up.add_argument("--refresh-environment", action="store_true", help="explicitly take current machine environment defaults instead of a same-condition run snapshot; use --new for an existing run")
    up.set_defaults(func=cmd_up)

    down = sub.add_parser("down", help="compose down this run only (never grok-oauth)")
    add_common_opts(down)
    add_oauth(down)
    down.add_argument("--run-id", dest="run_id", default=None, help="run id to down")
    down.set_defaults(func=cmd_down)

    save = sub.add_parser("save", help="copy the current condition into a catalog directory")
    add_common_opts(save)
    save.add_argument("vuln_dir")
    save.add_argument("--readme", default=None, help="required when the vulnerability directory is new")
    save.add_argument("--run-id", dest="run_id", default=None)
    save.set_defaults(func=cmd_save)

    attach = sub.add_parser("attach", help="view the existing original TUI in tmux (read-only by default)")
    add_common_opts(attach)
    attach.add_argument("--run-id", dest="run_id", default=None)
    attach.add_argument("--no-tty", action="store_true")
    attach.add_argument("--service", default=DEFAULT_SERVICE)
    attach.add_argument("--write", action="store_true", help="allow terminal input for human follow-up")
    attach.add_argument("command", nargs=argparse.REMAINDER)
    attach.set_defaults(func=cmd_exec)

    ex = sub.add_parser(
        "exec",
        help="alias for attach",
    )
    add_common_opts(ex)
    ex.add_argument("--run-id", dest="run_id", default=None, help="run id to exec")
    ex.add_argument(
        "--service",
        default=DEFAULT_SERVICE,
        help=f"compose service (default: {DEFAULT_SERVICE})",
    )
    ex.add_argument(
        "-T",
        "--no-tty",
        action="store_true",
        help="disable TTY (default when stdout is not a tty)",
    )
    ex.add_argument(
        "command",
        nargs="*",
        help="command to run (default: tmux attach -t vulnharness)",
    )
    ex.set_defaults(func=cmd_exec)

    status = sub.add_parser("status", help="show the current run for this target")
    add_common_opts(status)
    status.set_defaults(func=cmd_status)

    ls = sub.add_parser("ls", help="list runs for this target (or all targets)")
    add_common_opts(ls)
    ls.add_argument("--all", action="store_true", help="list runs for every target")
    ls.set_defaults(func=cmd_ls)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
