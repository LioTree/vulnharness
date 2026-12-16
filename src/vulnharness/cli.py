import argparse
import json
import os
import sys
from datetime import datetime, timezone

from .runs import Runs, duration_since
from .util import Error


def status_text(row, current):
    state = row["status"]
    if state in ("running", "shell"):
        started = (row.get("container_state") or {}).get("started_at")
        text = f"Up {duration_since(started, current)}" if started else "Up"
        return f"{text} (shell)" if state == "shell" else text
    return {"stopped": "Stopped", "down": "Down", "error": "Error"}.get(state, state.capitalize())


def print_runs(records):
    current = datetime.now(timezone.utc)
    rows = [("RUN ID", "IMAGE", "CREATED", "STATUS", "RUN DIRECTORY")]
    rows += [
        (row["run_id"], row["image"], f"{duration_since(row['created_at'], current)} ago",
         status_text(row, current), row["run_dir"])
        for row in records
    ]
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def main(argv=None):
    parser = argparse.ArgumentParser(prog="vulnharness")
    parser.add_argument(
        "--home",
        default=os.environ.get("VULNHARNESS_HOME", "~/.vulnharness"),
        help="Run index and credential directory",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    new = sub.add_parser("new", help="Freeze inputs and start a run")
    new.add_argument("--experiment", required=True)
    new.add_argument("--target", help="Mount a host directory read-only at /workspace/target (default: writable container directory)")
    new.add_argument("--runs-dir")
    new.add_argument("--prompt", help="Initial prompt file (overrides prompt_file)")
    new.add_argument("--file", action="append", default=[], metavar="SOURCE:TARGET")
    new.add_argument("--env-file")
    new.add_argument("--attach", action="store_true")
    new.add_argument("--timeout", type=float, default=600, help="Startup wait in seconds")

    ls = sub.add_parser("ls", help="List runs")
    ls.add_argument("-a", "--all", action="store_true", help="Show all runs (default: running only)")
    ls.add_argument("--runs-dir")
    ls.add_argument("--json", action="store_true")

    for name, help_text in (
        ("inspect", "Show run metadata and container state"),
        ("attach", "Attach to the run terminal (detach with Ctrl-\\)"),
        ("stop", "Stop the container but keep it for resume"),
        ("down", "Remove the container and keep inputs and outputs"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("run_id")

    resume = sub.add_parser("resume", help="Start the container and continue the session")
    resume.add_argument("run_id")
    resume.add_argument("--env-file")
    resume.add_argument("--attach", action="store_true")
    resume.add_argument("--timeout", type=float, default=600)

    rm = sub.add_parser("rm", help="Remove runs, containers and private state")
    rm.add_argument("run_ids", nargs="*")
    rm.add_argument("--runs-dir")

    args = parser.parse_args(argv)
    runs = Runs(args.home)
    try:
        if args.action == "new":
            result = runs.new(
                args.experiment,
                args.target,
                runs_dir=args.runs_dir,
                prompt=args.prompt,
                files=args.file,
                env_file=args.env_file,
                attach=args.attach,
                timeout=args.timeout,
            )
            print(json.dumps({key: result[key] for key in ("run_id", "run_dir", "status")}, indent=2))
        elif args.action == "ls":
            records = runs.list(all=args.all, runs_dir=args.runs_dir)
            if args.json:
                print(json.dumps(records, indent=2, ensure_ascii=False))
            else:
                print_runs(records)
        elif args.action == "inspect":
            print(json.dumps(runs.inspect(args.run_id), indent=2, ensure_ascii=False))
        elif args.action == "attach":
            runs.attach(args.run_id)
        elif args.action in ("stop", "down"):
            result = getattr(runs, args.action)(args.run_id)
            print(f"{result['run_id']}\t{result['status']}")
        elif args.action == "resume":
            result = runs.resume(
                args.run_id,
                env_file=args.env_file,
                attach=args.attach,
                timeout=args.timeout,
            )
            print(json.dumps({key: result[key] for key in ("run_id", "run_dir", "status")}, indent=2))
        else:
            for run_id in runs.rm(args.run_ids, args.runs_dir):
                print(run_id)
        return 0
    except (Error, OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
