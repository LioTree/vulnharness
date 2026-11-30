"""Docker operations used by the run lifecycle."""

import json
import subprocess
import sys
import termios
import time
from pathlib import Path

from .util import Error, execute, read

ENTRY = "/usr/local/bin/vulnharness-entry"
DETACH_KEYS = "ctrl-],d"


class Docker:
    def image(self, reference):
        image = self.inspect(reference)
        if image is None:
            execute(["docker", "pull", reference])
            image = self.inspect(reference)
        if image is None:
            raise Error(f"Image not found after pull: {reference}")
        return image

    def inspect(self, name):
        result = subprocess.run(
            ["docker", "inspect", name], text=True, capture_output=True
        )
        if result.returncode:
            if "no such" in result.stderr.lower():
                return None
            raise Error(f"Cannot inspect {name}: {result.stderr.strip()}")
        return json.loads(result.stdout)[0]

    def create(self, record, run_dir, private_dir, spec):
        run_dir = Path(run_dir)
        mounts = [
            (record["target"], "/workspace/target", True),
            (run_dir / "output" / "artifacts", "/workspace/artifacts", False),
            (run_dir / "input", "/vh/input", True),
            (run_dir / "output", "/vh/output", False),
            (private_dir, "/vh/private", True),
        ]
        mounts += [(mount["source"], mount["target"], mount["read_only"]) for mount in spec.get("mounts", [])]
        args = [
            "docker", "create",
            "--name", record["container"],
            "--hostname", "vulnharness",
            "--workdir", "/workspace",
            "--label", f"io.vulnharness.run={record['run_id']}",
            "--entrypoint", ENTRY,
            "-i", "-t",
        ]
        for source, target, read_only in mounts:
            value = f"type=bind,src={source},dst={target}"
            args += ["--mount", value + (",readonly" if read_only else "")]
        for key, value in spec.get("env", {}).items():
            args += ["--env", f"{key}={value}"]
        for host in spec.get("extra_hosts", []):
            args += ["--add-host", host]
        if spec.get("runtime"):
            args += ["--runtime", spec["runtime"]]
        args.append(record["image_id"])
        execute(args)

    def start(self, name):
        execute(["docker", "start", name])

    def stop(self, name):
        execute(["docker", "stop", "--time", "30", name])

    def remove(self, name):
        if self.inspect(name) is not None:
            execute(["docker", "rm", "--force", name])

    def logs(self, name, tail=80):
        result = subprocess.run(
            ["docker", "logs", "--tail", str(tail), name], text=True, capture_output=True
        )
        return (result.stdout + result.stderr).strip()

    def wait_ready(self, run_dir, name, timeout):
        status_file = Path(run_dir) / "output" / "status.json"
        deadline = time.monotonic() + timeout
        while True:
            if status_file.is_file():
                status = read(status_file)
                if status.get("phase") == "ready":
                    return status
                if status.get("phase") == "error":
                    raise Error(f"Initialization failed: {status.get('error')}")
            container = self.inspect(name)
            if container is None or not container["State"]["Running"]:
                raise Error(f"Container exited before it became ready.\nLogs:\n{self.logs(name)}")
            if time.monotonic() >= deadline:
                raise Error(f"Timed out after {timeout:g}s waiting for {status_file}")
            time.sleep(0.2)

    def attach(self, name):
        saved = None
        if sys.stdin.isatty():
            try:
                saved = termios.tcgetattr(sys.stdin.fileno())
            except termios.error:
                saved = None
        try:
            result = subprocess.run(
                ["docker", "attach", "--sig-proxy=false", f"--detach-keys={DETACH_KEYS}", name],
                stderr=subprocess.PIPE,
                text=True,
            )
        finally:
            if saved is not None:
                try:
                    termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, saved)
                except termios.error:
                    pass
            sys.stdout.write(
                "\x1b[?1049l"
                "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1004l\x1b[?1006l\x1b[?1015l"
                "\x1b[?2004l\x1b[?2031l"
                "\x1b[?25h\x1b[?7h\x1b[0m"
                "\x1b[<u\x1b[<u\x1b[>4;0m"
                "\x1b]7501;state=clear\x1b\\"
            )
            sys.stdout.flush()
        detached = result.returncode == 1 and "read escape sequence" in (result.stderr or "")
        if not detached and result.returncode:
            raise Error(f"Cannot attach to {name} ({result.returncode}): {result.stderr.strip()}")
        return result.returncode
