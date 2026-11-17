import json
import subprocess
import time
from pathlib import Path

from .util import Error, execute, read

ENTRY = "/usr/local/bin/vulnharness-entry"


class Docker:
    def call(self, *args):
        return execute(["docker", *args])

    def image(self, image):
        try:
            return json.loads(self.call("image", "inspect", image))[0]
        except Error:
            self.call("pull", image)
            return json.loads(self.call("image", "inspect", image))[0]

    def inspect(self, name):
        result = subprocess.run(["docker", "inspect", "--type", "container", name], text=True, capture_output=True)
        if result.returncode:
            if "No such" in result.stderr:
                return None
            raise Error(result.stderr.strip())
        return json.loads(result.stdout)[0]

    def snapshot_sqlite(self, container, output, source, destination):
        # Keep the snapshot owned by the host user while SQLite reads the live
        # database with the container's access to its WAL and SHM files.
        destination.touch()
        paths = [str(Path("/vh/output") / path.relative_to(output)) for path in (source, destination)]
        self.call("exec", container, "python3", "-c", """
import sqlite3, sys
from contextlib import closing
from pathlib import Path
try:
    with (closing(sqlite3.connect(Path(sys.argv[1]).as_uri() + '?mode=ro', uri=True)) as source,
          closing(sqlite3.connect(sys.argv[2])) as destination):
        source.backup(destination)
except sqlite3.Error as exc:
    raise SystemExit(str(exc))
""", *paths)

    def create(self, record, run_dir):
        environment = record["environment"]
        args = ["create", "--name", record["container"], "--hostname", "vulnharness", "--workdir", "/workspace",
                "--label", f"io.vulnharness.run={record['run_id']}", "--entrypoint", ENTRY]
        if environment.get("runtime"):
            args += ["--runtime", environment["runtime"]]
        hosts = environment.get("extra_hosts", [])
        if isinstance(hosts, dict):
            hosts = [f"{key}:{value}" for key, value in hosts.items()]
        for host in hosts:
            args += ["--add-host", host]
        for src, dest, readonly in [(run_dir / "input", "/vh/input", True),
                                    (run_dir / "output", "/vh/output", False),
                                    (run_dir / "private", "/vh/private", True),
                                    (record["target"]["path"], "/workspace/target", True),
                                    (run_dir / "output/artifacts", "/workspace/artifacts", False)]:
            args += ["--mount", f"type=bind,src={src},dst={dest}" + (",readonly" if readonly else "")]
        for mount in environment.get("mounts", []):
            args += ["--mount", f"type=bind,src={mount['source']},dst={mount['target']}" + (",readonly" if mount.get("read_only", True) else "")]
        if record.get("agents"):
            args += ["--mount", f"type=bind,src={run_dir / 'input/AGENTS.md'},dst=/workspace/AGENTS.md,readonly"]
        args += [record["image_id"], "serve"]
        self.call(*args)

    def wait_ready(self, record, run_dir, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            path = run_dir / "output/status.json"
            status = read(path) if path.exists() else {}
            if status.get("phase") == "ready":
                return status
            if status.get("phase") == "error":
                raise Error(f"Container preparation failed: {status.get('error')}; see {run_dir / 'output/prepare.log'}")
            container = self.inspect(record["container"])
            if not container or not container["State"]["Running"]:
                logs = self.call("logs", "--tail", "40", record["container"])
                raise Error(f"Container exited during startup.\n{logs}\nSee {run_dir / 'output'}")
            time.sleep(.2)
        raise Error(f"Startup still pending after {timeout}s; container is retained. Inspect {run_dir / 'output/prepare.log'} or docker logs {record['container']}")
