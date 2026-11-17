import copy
import hashlib
import os
import shutil
import sqlite3
import tarfile
import tempfile
import uuid
from contextlib import closing
from pathlib import Path

from . import __version__, config, sources, targets
from .docker import Docker
from .util import Error, now, read, write


class Runs:
    def __init__(self, root, docker=None):
        self.root = Path(root).expanduser().resolve()
        self.docker = docker or Docker()

    def directory(self, ident):
        if Path(ident).name != ident:
            raise Error("Use a run ID, not a directory path")
        directory = self.root / "runs" / ident
        if not (directory / "run.json").is_file():
            raise Error(f"Unknown run ID: {ident}")
        return directory

    def records(self):
        return [read(path) for path in sorted((self.root / "runs").glob("*/run.json"))]

    def active(self, target_id):
        material = str(self.root / "targets" / target_id / "target")
        for record in self.records():
            target = record.get("target", {})
            if target.get("id") != target_id and target.get("path") != material:
                continue
            if record["state"] in ("preparing", "starting", "resuming"):
                return True
            container = self.docker.inspect(record["container"])
            if container and container["State"]["Running"]:
                return True
        return False

    def save(self, directory, record, event=None):
        if event:
            record["events"].append({"event": event, "at": now()})
        write(directory / "run.json", record)

    def new(self, experiment, target=None, fetch=None, refetch=False, auth=None, timeout=600, *, prompt=None, agents=None):
        if bool(target) == bool(fetch):
            raise Error("new requires exactly one of --target or --fetch")
        if refetch and not fetch:
            raise Error("--refetch is only valid with new --fetch")
        condition, prompt_content, agents_content = config.load(experiment, prompt=prompt, agents=agents)
        credentials = config.auth(auth or self.root / "auth.json", condition)
        environment = copy.deepcopy(condition.get("environment", {}))
        experiment_directory = Path(experiment).expanduser().resolve().parent
        for mount in environment.get("mounts", []):
            source = Path(mount["source"]).expanduser()
            mount["source"] = str((source if source.is_absolute() else experiment_directory / source).resolve())
            if not Path(mount["source"]).exists():
                raise Error(f"Extra mount source does not exist: {mount['source']}")
        if target:
            material = Path(target).expanduser().resolve()
            if not material.is_dir():
                raise Error(f"Target directory does not exist: {material}")
        ident = uuid.uuid4().hex[:16]
        directory = self.root / "runs" / ident
        for name in ("input", "output/artifacts", "output/trajectory", "private"):
            (directory / name).mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        os.chmod(directory / "private", 0o700)
        write(directory / "private/auth.json", credentials)
        os.chmod(directory / "private/auth.json", 0o600)
        write(directory / "input/experiment.json", condition)
        (directory / "input/prompt.md").write_bytes(prompt_content)
        record = {"schema": "vulnharness.run/v1", "core_version": __version__, "run_id": ident,
                  "created_at": now(), "container": f"vulnharness-{ident}", "image": condition["image"],
                  "experiment_dir": str(experiment_directory), "environment": environment,
                  "state": "preparing", "events": []}
        if agents_content is not None:
            (directory / "input/AGENTS.md").write_bytes(agents_content)
            record["agents"] = {"source": condition["agents_file"], "sha256": hashlib.sha256(agents_content).hexdigest()}
        self.save(directory, record, "new")
        try:
            # The target lock covers registering/starting the consumer as well as preparation.
            # This implements the requested refetch exclusion and shared preparation only.
            if fetch:
                fetch_path = Path(fetch).expanduser().resolve()
                tid = targets.target_id(fetch_path)
                with targets.lock(self.root / "targets" / tid / "consumers.lock"):
                    tid, material, state, content = targets.prepare(self.root, fetch_path, refetch, self.active)
                    record["target"] = {"type": "fetch", "id": tid, "path": str(material), "preparation": state}
                    (directory / "input/fetch.sh").write_bytes(content)
                    self.save(directory, record)
                    self.start_new(directory, record, condition, timeout)
            else:
                record["target"] = {"type": "target", "path": str(material)}
                self.save(directory, record)
                self.start_new(directory, record, condition, timeout)
        except Exception as exc:
            record["state"] = "error"
            record["error"] = str(exc)
            self.save(directory, record, "startup_failed")
            raise Error(f"{exc}\nRun retained: {ident}\n{directory}") from exc
        return self.inspect(ident)

    def start_new(self, directory, record, condition, timeout):
        resolved = sources.skills(condition, directory / "input")
        write(directory / "input/resolved.json", {"skills": resolved})
        record["skills"] = resolved
        image = self.docker.image(condition["image"])
        record.update(image_id=image["Id"], image_digests=image.get("RepoDigests", []), image_labels=image.get("Config", {}).get("Labels", {}), state="starting")
        self.save(directory, record)
        self.docker.create(record, directory)
        self.docker.call("start", record["container"])
        self.docker.wait_ready(record, directory, timeout)
        record["state"] = "running"
        self.save(directory, record, "started")

    def inspect(self, ident):
        directory = self.directory(ident)
        record = read(directory / "run.json")
        container = self.docker.inspect(record["container"])
        if container:
            state = container["State"]
            status = "running" if state["Running"] else "stopped"
            record["container_state"] = state
        else:
            status = "removed" if record.get("image_id") else record["state"]
        record["status"] = status
        record["run_dir"] = str(directory)
        status_file = directory / "output/status.json"
        if status_file.exists():
            record["harness"] = read(status_file)
        mcp_file = directory / "output/mcp.json"
        if mcp_file.exists():
            record["mcp"] = read(mcp_file)
        return record

    def stop(self, ident, remove=False):
        directory = self.directory(ident)
        record = read(directory / "run.json")
        container = self.docker.inspect(record["container"])
        if container:
            if container["State"]["Running"]:
                self.docker.call("stop", "--time", "30", record["container"])
            if remove:
                self.docker.call("rm", record["container"])
        record["state"] = "removed" if remove else "stopped"
        self.save(directory, record, "down" if remove else "stop")
        return self.inspect(ident)

    def resume(self, ident, timeout=600):
        directory = self.directory(ident)
        record = read(directory / "run.json")
        target = record.get("target", {})
        if not Path(target.get("path", "")).is_dir():
            raise Error("Original target directory is missing; restore it before resume (fetch is not rerun)")
        if not record.get("image_id"):
            raise Error("Run never reached container creation; start a new run")
        target_lock = self.root / "targets" / target["id"] / "consumers.lock" if target.get("id") else directory / "resume.lock"
        with targets.lock(target_lock):
            container = self.docker.inspect(record["container"])
            if container and container["State"]["Running"]:
                current = self.inspect(ident)
                if current.get("harness", {}).get("phase") == "error":
                    raise Error("Harness startup failed and the container is still exiting; wait until the container stops, then retry resume")
                return current
            session = directory / "output/session.json"
            if not session.exists():
                raise Error("No saved native session identity; cannot resume as a new conversation")
            record["state"] = "resuming"
            self.save(directory, record, "resume_requested")
            # serve chooses resume from this marker, not from session-file guessing.
            write(directory / "input/launch.json", {"mode": "resume"})
            status = directory / "output/status.json"
            if status.exists():
                status.unlink()
            try:
                if not container:
                    self.docker.create(record, directory)
                self.docker.call("start", record["container"])
                self.docker.wait_ready(record, directory, timeout)
            except Exception as exc:
                record.update(state="error", error=str(exc))
                self.save(directory, record, "resume_failed")
                raise
            record["state"] = "running"
            record.pop("error", None)
            self.save(directory, record, "resumed")
        return self.inspect(ident)

    def export(self, ident, destination):
        directory = self.directory(ident)
        record = self.inspect(ident)
        if record["status"] == "running":
            from .docker import ENTRY
            self.docker.call("exec", record["container"], ENTRY, "export")
        destination = Path(destination).expanduser().resolve()
        if destination.exists() and any(destination.iterdir()):
            raise Error(f"Export destination must be empty: {destination}")
        destination.mkdir(parents=True, exist_ok=True)
        condition = read(directory / "input/experiment.json")
        condition["prompt_file"] = "./prompt.md"
        if record.get("agents"):
            condition["agents_file"] = "./AGENTS.md"
        write(destination / "condition.json", condition)
        shutil.copyfile(directory / "input/prompt.md", destination / "prompt.md")
        if record.get("agents"):
            shutil.copyfile(directory / "input/AGENTS.md", destination / "AGENTS.md")
        if (directory / "input/fetch.sh").exists():
            shutil.copyfile(directory / "input/fetch.sh", destination / "fetch.sh")
        record["exported_at"] = now()
        record["resumed"] = any(event["event"] == "resumed" for event in record["events"])
        session = directory / "output/session.json"
        if session.exists():
            record["session"] = read(session)
        write(destination / "provenance.json", record)
        policy_path = directory / "output/export-policy.json"
        policy = read(policy_path) if policy_path.exists() else {}
        stopped = record["status"] != "running"
        snapshot_sqlite = None
        if not stopped:
            def snapshot_sqlite(source, snapshot):
                self.docker.snapshot_sqlite(record["container"], directory / "output", source, snapshot)
        self.archive(directory / "output/trajectory", destination / "trajectory.tar.gz", policy,
                     stopped=stopped, snapshot_sqlite=snapshot_sqlite)
        artifacts = directory / "output/artifacts"
        if any(artifacts.iterdir()):
            self.archive(artifacts, destination / "artifacts.tar.gz", stopped=stopped, snapshot_sqlite=snapshot_sqlite)
        return str(destination)

    @staticmethod
    def archive(source, destination, policy=None, *, stopped=False, snapshot_sqlite=None):
        sqlite_policy = (policy or {}).get("sqlite_omit_tables", {})
        # Native SQLite trajectories commonly use WAL while the TUI is open.
        # The backup API captures committed messages in one consistent database.
        databases = {}
        for path in source.rglob("*"):
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as stream:
                    if stream.read(16) == b"SQLite format 3\x00":
                        databases[str(path.relative_to(source))] = path
        def keep(info):
            if set(Path(info.name).parts) & {"private", "auth.json", "mcp-auth.json"}:
                return None
            if info.name in databases or any(info.name == name + suffix for name in databases for suffix in ("-wal", "-shm", "-journal")):
                return None
            return info
        # Live snapshots must be inside the output mount so the container can
        # write them. They stay outside the trajectory/artifact trees being packed.
        with tarfile.open(destination, "w:gz", dereference=False) as archive, \
             tempfile.TemporaryDirectory(dir=source.parent if snapshot_sqlite else None) as temporary:
            for path in sorted(source.iterdir()):
                archive.add(path, arcname=path.name, filter=keep)
            for index, (relative, path) in enumerate(databases.items()):
                if set(Path(relative).parts) & {"private", "auth.json", "mcp-auth.json"}:
                    continue
                snapshot = Path(temporary) / f"{index}.db"
                try:
                    if snapshot_sqlite:
                        snapshot_sqlite(path, snapshot)
                    else:
                        original_path = path
                        if stopped:
                            # Stopped/removed containers have no live writer. Copy
                            # the database and journals to recover WAL in a writable
                            # directory; SQLite rebuilds SHM from the committed WAL.
                            original_path = Path(temporary) / f"{index}-source.db"
                            shutil.copyfile(path, original_path)
                            for suffix in ("-wal", "-journal"):
                                sidecar = Path(str(path) + suffix)
                                if sidecar.exists():
                                    shutil.copyfile(sidecar, Path(str(original_path) + suffix))
                        mode = "rw" if stopped else "ro"
                        with closing(sqlite3.connect(original_path.as_uri() + f"?mode={mode}", uri=True)) as original, \
                             closing(sqlite3.connect(snapshot)) as backup:
                            original.backup(backup)
                    with closing(sqlite3.connect(snapshot)) as backup:
                        backup.execute("PRAGMA journal_mode=DELETE")
                        # The image declares credential tables in its native database;
                        # Core remains independent of Harness-specific schemas.
                        backup.execute("PRAGMA foreign_keys=OFF")
                        tables = {row[0] for row in backup.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        for table in sqlite_policy.get(relative, []):
                            if table in tables:
                                backup.execute('DELETE FROM "' + table.replace('"', '""') + '"')
                        backup.commit()
                        backup.execute("VACUUM")
                except (sqlite3.Error, Error) as exc:
                    raise Error(f"Cannot export SQLite database {path}: {exc}") from exc
                archive.add(snapshot, arcname=relative)
