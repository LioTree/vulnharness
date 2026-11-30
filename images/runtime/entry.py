#!/usr/bin/env python3
"""Container lifecycle: prepare the workspace, run the harness TUI, fall back to bash."""

import fcntl
import importlib
import json
import os
import shutil
import signal
import stat
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

INPUT = Path("/vh/input")
OUTPUT = Path("/vh/output")
PRIVATE = Path("/vh/private")
WORKSPACE = Path("/workspace")
TRAJECTORY = OUTPUT / "trajectory"
ARTIFACTS = OUTPUT / "artifacts"
DISCOVERY_TIMEOUT = 120

_child = None


def read(path):
    with open(path) as handle:
        return json.load(handle)


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w") as handle:
        json.dump(value, handle)
    os.replace(temporary, path)


def writable(path):
    path = Path(path)
    paths = [path]
    if path.is_dir():
        paths = [path] + [Path(root) / name for root, dirs, files in os.walk(path) for name in dirs + files]
    for item in paths:
        mode = os.stat(item).st_mode
        extra = stat.S_IRWXU if item.is_dir() else stat.S_IRUSR | stat.S_IWUSR
        os.chmod(item, mode | extra)


def materialize(spec, driver):
    for index, entry in enumerate(spec.get("files", [])):
        source = INPUT / entry["source"]
        target = Path(entry["target"])
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
            writable(target)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            writable(target)
    native = INPUT / "native"
    if native.is_dir() and any(native.iterdir()):
        config = Path(driver.config_target(os.environ)).resolve()
        for mount in spec.get("mounts", []):
            if mount.get("read_only", True):
                continue
            target = Path(mount["target"]).resolve()
            if config.is_relative_to(target) or target.is_relative_to(config):
                raise RuntimeError(f"config target {config} overlaps writable mount {mount['target']}")
        config.mkdir(parents=True, exist_ok=True)
        shutil.copytree(native, config, dirs_exist_ok=True)
        writable(config)
    setup = INPUT / "setup.sh"
    if setup.is_file():
        result = subprocess.run(["bash", str(setup)], cwd=str(WORKSPACE))
        if result.returncode:
            raise RuntimeError(f"setup_script exited with code {result.returncode}")


def ensure_pty():
    try:
        descriptor = sys.stdin.fileno()
        rows, columns, _, _ = struct.unpack("HHHH", fcntl.ioctl(descriptor, termios.TIOCGWINSZ, b"\0" * 8))
    except (OSError, termios.error, ValueError):
        return
    if not rows or not columns:
        fcntl.ioctl(descriptor, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 140, 0, 0))


def fix_access():
    owner = os.stat(OUTPUT)
    for base in (ARTIFACTS, TRAJECTORY):
        for root, dirs, files in os.walk(base):
            paths = [Path(root)] + [Path(root) / name for name in files]
            for path in paths:
                try:
                    os.chown(path, owner.st_uid, owner.st_gid)
                except OSError:
                    pass
            os.chmod(root, os.stat(root).st_mode | 0o555)
            for name in files:
                path = Path(root) / name
                os.chmod(path, os.stat(path).st_mode | 0o444)


def reset_terminal():
    sys.stdout.write("\x1b[0m\x1b[?25h")
    sys.stdout.flush()
    subprocess.run(["stty", "sane"], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr)


def stop(signum, frame):
    if _child is not None and _child.poll() is None:
        _child.terminate()
        try:
            _child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _child.kill()
    try:
        launch = read(PRIVATE / "launch.json")
        session = read(OUTPUT / "session.json").get("id") if (OUTPUT / "session.json").is_file() else None
        write(OUTPUT / "status.json", {"phase": "stopped", "mode": launch.get("mode"), "session": session})
    except (OSError, ValueError):
        pass
    fix_access()
    sys.exit(0)


def main():
    global _child
    launch = read(PRIVATE / "launch.json")
    environment = read(PRIVATE / "env.json")
    os.environ.update(environment)
    os.environ.setdefault("TERM", "xterm-256color")

    sys.path.insert(0, "/opt/vulnharness")
    driver = importlib.import_module("driver")
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    try:
        if launch.get("container_state") == "fresh":
            materialize(read(INPUT / "experiment.json"), driver)
        if hasattr(driver, "prepare"):
            driver.prepare(os.environ)

        resume = launch.get("mode") == "resume"
        if resume:
            session = read(OUTPUT / "session.json")["id"]
            if not driver.discover(session):
                raise RuntimeError(f"session {session} is missing from the trajectory")
            prompt = None
        else:
            session = driver.new_session()
            prompt = (INPUT / "prompt.md").read_text()

        ensure_pty()
        _child = subprocess.Popen(
            driver.launch(session, resume, prompt),
            cwd=str(WORKSPACE),
            stdin=sys.stdin,
            stdout=sys.stdout,
            stderr=sys.stderr,
        )
        deadline = time.monotonic() + DISCOVERY_TIMEOUT
        while True:
            found = driver.discover(session)
            if found:
                session = found
                break
            if _child.poll() is not None:
                raise RuntimeError(f"harness exited with code {_child.returncode} before creating a session")
            if time.monotonic() >= deadline:
                raise RuntimeError("harness did not create a session in time")
            time.sleep(0.2)
        write(OUTPUT / "session.json", {"id": session})
        write(OUTPUT / "status.json", {"phase": "ready", "mode": launch.get("mode"), "session": session})
        _child.wait()
    except Exception as error:
        fix_access()
        write(OUTPUT / "status.json", {"phase": "error", "error": str(error)})
        print(f"vulnharness: {error}", file=sys.stderr, flush=True)
        return 1

    _child = None
    write(OUTPUT / "status.json", {"phase": "shell", "mode": launch.get("mode"), "session": session})
    fix_access()
    reset_terminal()
    os.execvp("bash", ["bash"])


if __name__ == "__main__":
    sys.exit(main())
