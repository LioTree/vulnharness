"""Run directories, private state, the global index and the run lifecycle."""

import fcntl
import os
import shutil
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_hex

from . import config
from .docker import Docker
from .util import Error, now, read, write


class Runs:
    def __init__(self, home, docker=None):
        self.home = Path(home).expanduser().resolve()
        self.docker = docker or Docker()
        self.private_root = self.home / "private"
        self.index_path = self.home / "index.json"

    def new(self, experiment_path, target=None, runs_dir=None, prompt=None, files=(), env_file=None, attach=False, timeout=600):
        experiment = config.load(experiment_path, prompt=prompt, files=files)
        base = Path(runs_dir).expanduser().resolve() if runs_dir else experiment.directory / "runs"
        if target is not None:
            target = Path(target).expanduser().resolve()
            if not target.is_dir():
                raise Error(f"Target is not a directory: {target}")
            if _inside(base, target):
                raise Error(f"Run directory {base} is inside the target {target}")
        secrets = config.resolve_secrets(experiment.secrets, env_file)

        created = not base.exists()
        base.mkdir(parents=True, exist_ok=True)
        if created and not (base / ".gitignore").exists():
            (base / ".gitignore").write_text("*\n")

        with self._locked_index() as index:
            run_id = self._unique_id(base, experiment.directory.name, index)
            run_dir = base / run_id
            try:
                config.freeze(experiment, run_dir / "input")
            except Exception:
                shutil.rmtree(run_dir, ignore_errors=True)
                raise
            (run_dir / "output" / "artifacts").mkdir(parents=True)
            (run_dir / "output" / "trajectory").mkdir()
            private = self._private(run_id)
            self._write_env(private, secrets)
            write(private / "launch.json", {"container_state": "fresh", "mode": "new"})

            record = {
                "run_id": run_id,
                "image": experiment.image,
                "image_id": None,
                "experiment_dir": str(experiment.directory),
                "target": str(target) if target is not None else None,
                "container": f"vulnharness-{run_id}",
                "created_at": now(),
                "error": None,
                "events": [],
            }
            self._event(record, "created")
            write(run_dir / "run.json", record)
            index[run_id] = str(run_dir)
            self._save_index(index)

        try:
            image = self.docker.image(experiment.image)
            record["image_id"] = image["Id"]
            self._event(record, "image", image_id=image["Id"])
            write(run_dir / "run.json", record)
            spec = read(run_dir / "input" / "experiment.json")
            self.docker.create(record, run_dir, private, spec)
            self.docker.start(record["container"])
            self.docker.wait_ready(run_dir, record["container"], timeout)
        except (Error, OSError) as exc:
            record["error"] = str(exc)
            self._event(record, "failed", error=str(exc))
            write(run_dir / "run.json", record)
            raise Error(
                f"Run {run_id} failed: {exc}\n"
                f"Run directory: {run_dir}\n"
                f"Container logs: docker logs {record['container']}"
            ) from exc
        self._event(record, "started")
        write(run_dir / "run.json", record)
        if attach:
            self.docker.attach(record["container"])
        return self.inspect(run_id)

    def list(self, all=False, runs_dir=None):
        directory = Path(runs_dir).expanduser().resolve() if runs_dir else None
        rows = []
        for run_id, path in self._index().items():
            run_dir = Path(path)
            if directory is not None and run_dir.parent != directory:
                continue
            if not (run_dir / "run.json").is_file():
                continue
            info = self.inspect(run_id)
            if not all and info["status"] not in ("running", "shell"):
                continue
            rows.append(info)
        rows.sort(key=lambda row: row.get("created_at") or "", reverse=True)
        return rows

    def inspect(self, run_id):
        run_dir = self._lookup(run_id)
        record = read(run_dir / "run.json")
        container = self.docker.inspect(record["container"])
        status = self._status(run_dir)
        info = dict(record)
        info["run_dir"] = str(run_dir)
        info["status"] = self._state(record, container, status)
        info["container_state"] = None if container is None else {
            "id": container["Id"],
            "running": container["State"]["Running"],
            "started_at": container["State"].get("StartedAt"),
            "exit_code": container["State"].get("ExitCode"),
            "ports": _published_ports(container),
        }
        info["output"] = {"status": status or None, "session": self._session(run_dir)}
        return info

    def attach(self, run_id):
        run_dir = self._lookup(run_id)
        record = read(run_dir / "run.json")
        container = self.docker.inspect(record["container"])
        if container is None or not container["State"]["Running"]:
            raise Error(f"Run {run_id} is not running; use resume first")
        self.docker.attach(record["container"])

    def stop(self, run_id):
        run_dir = self._lookup(run_id)
        record = read(run_dir / "run.json")
        if self.docker.inspect(record["container"]) is not None:
            self.docker.stop(record["container"])
            self._event(record, "stopped")
            write(run_dir / "run.json", record)
        return self.inspect(run_id)

    def down(self, run_id):
        run_dir = self._lookup(run_id)
        record = read(run_dir / "run.json")
        self._stop(record["container"])
        self.docker.remove(record["container"])
        self._event(record, "down")
        write(run_dir / "run.json", record)
        return self.inspect(run_id)

    def resume(self, run_id, env_file=None, attach=False, timeout=600):
        run_dir = self._lookup(run_id)
        record = read(run_dir / "run.json")
        status = self._status(run_dir)
        if status.get("phase") == "error":
            raise Error(
                f"Run {run_id} failed during initialization and cannot be resumed: {status.get('error')}"
            )
        session = self._session(run_dir)
        if not session or not isinstance(session.get("id"), str) or not session["id"]:
            raise Error(f"Run {run_id} has no valid session; start a new run instead")
        private = self._private(run_id)
        if env_file is not None:
            spec = read(run_dir / "input" / "experiment.json")
            self._write_env(private, config.resolve_secrets(spec.get("secrets", []), env_file))

        container = self.docker.inspect(record["container"])
        if container is not None and container["State"]["Running"]:
            if status.get("phase") != "shell":
                if attach:
                    self.docker.attach(record["container"])
                return self.inspect(run_id)
            self.docker.stop(record["container"])
            container = self.docker.inspect(record["container"])

        state = "reused" if container is not None else "fresh"
        write(private / "launch.json", {"container_state": state, "mode": "resume"})
        (run_dir / "output" / "status.json").unlink(missing_ok=True)
        try:
            if state == "fresh":
                spec = read(run_dir / "input" / "experiment.json")
                self.docker.create(record, run_dir, private, spec)
            self.docker.start(record["container"])
            self.docker.wait_ready(run_dir, record["container"], timeout)
        except (Error, OSError) as exc:
            record["error"] = str(exc)
            self._event(record, "failed", error=str(exc))
            write(run_dir / "run.json", record)
            raise Error(
                f"Run {run_id} failed to resume: {exc}\n"
                f"Run directory: {run_dir}\n"
                f"Container logs: docker logs {record['container']}"
            ) from exc
        record["error"] = None
        self._event(record, "resumed", container_state=state)
        write(run_dir / "run.json", record)
        if attach:
            self.docker.attach(record["container"])
        return self.inspect(run_id)

    def rm(self, run_ids=(), runs_dir=None):
        if runs_dir is not None and run_ids:
            raise Error("Give run IDs or --runs-dir, not both")
        if runs_dir is None and not run_ids:
            raise Error("Give at least one run ID or --runs-dir")
        with self._locked_index() as index:
            if runs_dir is not None:
                directory = Path(runs_dir).expanduser().resolve()
                run_ids = [run_id for run_id, path in index.items() if Path(path).parent == directory]
            removed = []
            targets = []
            for run_id in run_ids:
                path = index.get(run_id)
                if path is None:
                    raise Error(f"Unknown run: {run_id}")
                targets.append((run_id, Path(path)))
            for run_id, run_dir in targets:
                metadata = run_dir / "run.json"
                if metadata.is_file():
                    name = read(metadata)["container"]
                else:
                    name = f"vulnharness-{run_id}"
                    container = self.docker.inspect(name) or {}
                    labels = container.get("Config", {}).get("Labels") or {}
                    if "State" not in container or labels.get("io.vulnharness.run") != run_id:
                        name = None
                if name is not None:
                    self._stop(name)
                    self.docker.remove(name)
                _remove_tree(run_dir)
                shutil.rmtree(self.private_root / run_id, ignore_errors=True)
                del index[run_id]
                self._save_index(index)
                removed.append(run_id)
        return removed

    def _stop(self, name):
        container = self.docker.inspect(name)
        if container is not None and container["State"]["Running"]:
            self.docker.stop(name)

    def _unique_id(self, base, name, index):
        taken = set(index)
        if base.is_dir():
            taken |= {path.name for path in base.iterdir() if path.is_dir()}
        cleaned = "".join(character if character.isalnum() or character in "-_." else "-" for character in name).strip("-._") or "run"
        while True:
            candidate = f"{cleaned}-{token_hex(2)}"
            if candidate not in taken:
                return candidate

    def _state(self, record, container, status):
        if status.get("phase") == "error":
            return "error"
        if container is not None and container["State"]["Running"]:
            return "shell" if status.get("phase") == "shell" else "running"
        if container is not None:
            return "stopped"
        return "error" if record.get("error") else "down"

    def _lookup(self, run_id):
        path = self._index().get(run_id)
        if path is None:
            raise Error(f"Unknown run: {run_id}")
        run_dir = Path(path)
        if not (run_dir / "run.json").is_file():
            raise Error(f"Run {run_id} is missing its run directory: {run_dir}")
        return run_dir

    def _index(self):
        if not self.index_path.is_file():
            return {}
        index = read(self.index_path)
        if not isinstance(index, dict) or not all(isinstance(value, str) for value in index.values()):
            raise Error(f"Corrupt run index: {self.index_path}")
        return index

    @contextmanager
    def _locked_index(self):
        self.home.mkdir(parents=True, exist_ok=True)
        with (self.home / "index.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield self._index()

    def _save_index(self, index):
        write(self.index_path, index)

    def _status(self, run_dir):
        path = Path(run_dir) / "output" / "status.json"
        return read(path) if path.is_file() else {}

    def _session(self, run_dir):
        path = Path(run_dir) / "output" / "session.json"
        return read(path) if path.is_file() else None

    def _private(self, run_id):
        self.private_root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.private_root, 0o700)
        path = self.private_root / run_id
        path.mkdir(exist_ok=True)
        os.chmod(path, 0o700)
        return path

    def _write_env(self, private, values):
        path = Path(private) / "env.json"
        write(path, values)
        os.chmod(path, 0o600)

    def _event(self, record, action, **extra):
        record["events"].append({"at": now(), "event": action, **extra})


def _published_ports(container):
    ports = (container.get("NetworkSettings") or {}).get("Ports") or {}
    result = {}
    for port, bindings in ports.items():
        addresses = []
        for binding in bindings or []:
            ip, host_port = binding["HostIp"], binding["HostPort"]
            if host_port:
                ip = f"[{ip}]" if ":" in ip else ip
                addresses.append(f"{ip}:{host_port}")
        if addresses:
            result[port] = addresses
    return result


def duration_since(timestamp, current):
    value = timestamp.replace("Z", "+00:00")
    if "." in value:
        head, _, tail = value.partition(".")
        digits = ""
        while tail and tail[0].isdigit():
            digits += tail[0]
            tail = tail[1:]
        value = f"{head}.{digits[:6]}{tail}"
    seconds = int((current - datetime.fromisoformat(value)).total_seconds())
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'s' if count != 1 else ''}"
    return "Less than a second"


def _inside(path, parent):
    return path == parent or parent in path.parents


def _remove_tree(path):
    path = Path(path)
    for _ in range(20):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.1)
    raise Error(f"Cannot remove run directory: {path}")
