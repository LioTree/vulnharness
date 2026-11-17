import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from .docker import ENTRY
from .runs import Runs
from .util import Error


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
            if args.json:
                print(json.dumps(records, indent=2, ensure_ascii=False))
            else:
                for record in records:
                    print(f"{record['run_id']}\t{record['status']}\t{record['image']}\t"
                          f"{record.get('experiment_dir', '-')}\t{record['run_dir']}")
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
