"""Host CLI: resident home runs under ~/.vulnharness.

Never pass docker compose -p.
Never down grok-oauth unless --include-grok-oauth.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from cli.compose_gen import (
    ExtraMount,
    mount_from_record,
    mounts_from_config,
    parse_mount,
    write_compose,
)
from cli.harness import read_manifest
from cli.home import Home, default_home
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
from cli.skills_lock import discover_skills, write_skills_lock

GROK_OAUTH_NAMES = frozenset({"grok-oauth", "vulnharness-grok-oauth"})
DEFAULT_SERVICE = "vulnharness"
DEFAULT_EXEC = ("tmux", "attach", "-t", "vulnharness")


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
    if "-p" in args or "--project-name" in args:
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


def extra_mounts_for_up(home: Home, args: argparse.Namespace, ref: RunRef) -> list[ExtraMount]:
    cfg = mounts_from_config(home)
    cli = [parse_mount(spec) for spec in (getattr(args, "mount", None) or [])]
    if cli:
        extras = cli
    else:
        prev = run_by_id(home, ref.target_id, ref.run_id) or {}
        extras = [mount_from_record(item) for item in (prev.get("extra_mounts") or [])]
    return cfg + extras


def resolve_up_ref(home: Home, args: argparse.Namespace) -> RunRef:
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
            home, target=target, name=args.name, run_id=run_id, fresh=True
        )
    if run_id:
        prev = run_by_id(home, tid, run_id)
        if prev:
            explicit = Path(args.target).resolve() if args.target else None
            return run_ref_from_record(home, prev, target=explicit)
        return resolve_run_ref(
            home, target=target, name=args.name, run_id=run_id, fresh=True
        )
    if last_run(home, tid):
        return resolve_run_ref(
            home, target=target, name=args.name, continue_last=True
        )
    return resolve_run_ref(home, target=target, name=args.name, fresh=True)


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


def cmd_up(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    if home.ensure_for_up():
        print(f"[ok] wrote {home.config_path}", file=sys.stderr)
    ref = resolve_up_ref(home, args)
    running = run_container_names(ref)
    if running:
        print(f"[ok] already up {ref.project} ({', '.join(running)})", file=sys.stderr)
        print(f"[ok] run {ref.run_dir}", file=sys.stderr)
        print(f"[ok] exec: vulnharness exec --target {ref.target}", file=sys.stderr)
        return 0
    prev = run_by_id(home, ref.target_id, ref.run_id) or {}
    harness = home.resolve_harness_name(
        getattr(args, "harness", None),
        previous=str(prev.get("harness") or "") or None,
    )
    cfg = home.load_config()
    image = home.harnesses(cfg)[harness]
    manifest = read_manifest(image)
    model = (args.model or "").strip() or str(prev.get("model") or "").strip() or None
    effort = resolve_effort(args, prev)
    if effort and not manifest.effort:
        raise SystemExit(f"error: harness {harness} does not accept --effort")
    require_secrets(home, manifest.id, manifest.requires)
    skills = home.skills_dir(cfg)
    if not skills.is_dir():
        raise SystemExit(
            f"error: skills directory not found: {skills}\n"
            'Set "skills" in config.json to the skills checkout.'
        )
    task = (args.task or "").strip() or None
    extras = extra_mounts_for_up(home, args, ref)
    cfg_n = len(mounts_from_config(home))
    write_compose(
        home,
        ref,
        image=image,
        profile=home.profile_dir(manifest.id),
        skills=skills,
        files=manifest.files,
        task=task,
        mounts=extras,
        model=model,
        effort=effort,
    )
    record_run(
        home,
        ref,
        extra_mounts=[m.as_record() for m in extras[cfg_n:]],
        model=model,
        effort=effort,
        harness=harness,
        image=image,
    )
    write_skills_lock(
        ref.run_dir / "skills.lock.json",
        discover_skills(home.skills_dir(), kind="runtime"),
    )
    print(f"[ok] project {ref.project}", file=sys.stderr)
    print(f"[ok] target  {ref.target}", file=sys.stderr)
    print(f"[ok] run     {ref.run_dir}", file=sys.stderr)
    if args.no_start:
        return 0
    compose_run(ref, "up", "-d")
    compose_run(ref, "ps", check=False)
    print(f"[ok] up {ref.project} (resident; down with vulnharness down)")
    return 0


def cmd_down(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    ref = resolve_existing_ref(home, args)
    refuse_grok_oauth(ref.project, args.include_grok_oauth)
    if not ref.compose_file.is_file():
        raise SystemExit(f"error: no generated compose for {ref.project}")
    compose_run(ref, "down")
    print(f"[ok] down {ref.project}")
    return 0


def cmd_exec(args: argparse.Namespace) -> int:
    home = home_from_args(args)
    ref = resolve_existing_ref(home, args)
    running = run_container_names(ref)
    if not running:
        raise SystemExit(f"error: no running containers for {ref.project} (vulnharness up first)")
    command = [c for c in (args.command or []) if c != "--"] or list(DEFAULT_EXEC)
    flags = exec_tty_flags(no_tty=args.no_tty)
    proc = compose_run(ref, "exec", *flags, args.service, *command, check=False)
    return proc.returncode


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

    up = sub.add_parser("up", help="start or resume a resident run")
    add_common_opts(up)
    up.add_argument(
        "--harness",
        default=None,
        help="harness name from config.json harnesses (default: the only one, or default_harness)",
    )
    up.add_argument("--fresh", action="store_true", help="start a new run")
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
        "--no-start",
        action="store_true",
        help="prepare run only; do not compose up",
    )
    up.set_defaults(func=cmd_up)

    down = sub.add_parser("down", help="compose down this run only (never grok-oauth)")
    add_common_opts(down)
    add_oauth(down)
    down.add_argument("--run-id", dest="run_id", default=None, help="run id to down")
    down.set_defaults(func=cmd_down)

    ex = sub.add_parser(
        "exec",
        help="compose exec this run (default: tmux attach -t vulnharness)",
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
