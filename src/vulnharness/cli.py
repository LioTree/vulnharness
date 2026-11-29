import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .docker import ENTRY
from .runs import Runs
from .util import Error


def duration_since(timestamp, now):
    seconds = int((now - datetime.fromisoformat(timestamp)).total_seconds())
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'s' if count != 1 else ''}"
    return "Less than a second"


def print_runs(records):
    now = datetime.now(timezone.utc)
    rows = [("RUN ID", "IMAGE", "EXPERIMENT", "CREATED", "STATUS")]
    for record in records:
        experiment_dir = record.get("experiment_dir")
        experiment = (Path(experiment_dir).name or experiment_dir) if experiment_dir else "-"
        created_at = record.get("created_at")
        created = f"{duration_since(created_at, now)} ago" if created_at else "-"
        status = record["status"].capitalize()
        if record["status"] == "running":
            started_at = record["container_state"].get("StartedAt")
            status = f"Up {duration_since(started_at, now)}" if started_at else "Up"
        rows.append((record["run_id"], record["image"], experiment, created, status))
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def main(argv=None):
    parser = argparse.ArgumentParser(prog="vulnharness")
    parser.add_argument("--home", default=os.environ.get("VULNHARNESS_HOME", "~/.vulnharness"), help="Experiment data and auth directory")
    sub = parser.add_subparsers(dest="action", required=True)
    new = sub.add_parser("new")
    new.add_argument("--experiment", required=True)
    material = new.add_mutually_exclusive_group(required=True)
    material.add_argument("--target")
    material.add_argument("--fetch")
    new.add_argument("--prompt", help="Initial prompt file (overrides prompt_file)")
    new.add_argument("--agents", help="AGENTS.md file (overrides agents_file)")
    new.add_argument("--refetch", action="store_true")
    new.add_argument("--auth", help="Explicit auth/v1 file (default HOME/auth.json)")
    new.add_argument("--timeout", type=float, default=600, help="Startup wait in seconds; a timeout retains the container")
    ls = sub.add_parser("ls")
    ls.add_argument("-a", "--all", action="store_true", help="Show all runs (default: running only)")
    ls.add_argument("--json", action="store_true")
    for name in ("inspect", "attach", "stop", "down", "resume", "export"):
        command = sub.add_parser(name)
        command.add_argument("run_id")
        if name == "resume":
            command.add_argument("--timeout", type=float, default=600)
        if name == "export":
            command.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    runs = Runs(Path(args.home))
    try:
        if args.action == "new":
            result = runs.new(args.experiment, args.target, args.fetch, args.refetch, args.auth, args.timeout, prompt=args.prompt, agents=args.agents)
            print(json.dumps({key: result[key] for key in ("run_id", "run_dir", "status")}, indent=2))
        elif args.action == "ls":
            records = [runs.inspect(record["run_id"]) for record in runs.records()]
            if not args.all:
                records = [record for record in records if record["status"] == "running"]
            records.sort(key=lambda record: record.get("created_at", ""), reverse=True)
            if args.json:
                for record in records:
                    record["last_started_at"] = next(
                        (event["at"] for event in reversed(record.get("events", []))
                         if event["event"] in ("started", "resumed")), None)
                print(json.dumps(records, indent=2, ensure_ascii=False))
            else:
                print_runs(records)
        elif args.action == "attach":
            record = runs.inspect(args.run_id)
            if record["status"] != "running":
                raise Error("Run is not running; use resume first")
            return subprocess.call(["docker", "exec", "-it", record["container"], ENTRY, "attach"])
        elif args.action in ("stop", "down"):
            result = runs.stop(args.run_id, args.action == "down")
            print(f"{result['run_id']}\t{result['status']}")
        elif args.action == "resume":
            print(json.dumps(runs.resume(args.run_id, args.timeout), indent=2, ensure_ascii=False))
        elif args.action == "export":
            print(runs.export(args.run_id, args.output))
        else:
            print(json.dumps(runs.inspect(args.run_id), indent=2, ensure_ascii=False))
        return 0
    except (Error, OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
