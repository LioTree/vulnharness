#!/usr/bin/env python3
"""Container lifecycle: host the harness TUI in a zmx session, then fall back to bash."""

import fcntl
import importlib
import json
import os
import pty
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
ZMX = "zmx"
ZMX_DIR = "/run/vulnharness/zmx"
SESSION = "vulnharness"
TUI_PID = Path("/run/vulnharness/tui.pid")
BOOTSTRAP_TIMEOUT = 20
SHUTDOWN_TIMEOUT = 10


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


def session_exists():
    return subprocess.run(
        [ZMX, "get", SESSION],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0


def drain(master):
    while True:
        try:
            chunk = os.read(master, 65536)
        except (BlockingIOError, OSError):
            return
        if not chunk:
            return


def start(session, resume):
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "run",
        session or "",
        "resume" if resume else "new",
    ]
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 140, 0, 0))
        client = subprocess.Popen(
            [ZMX, "attach", SESSION, *command],
            stdin=slave,
            stdout=slave,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    finally:
        os.close(slave)
    os.set_blocking(master, False)
    try:
        deadline = time.monotonic() + BOOTSTRAP_TIMEOUT
        while not session_exists():
            drain(master)
            if client.poll() is not None:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("zmx session did not start in time")
            time.sleep(0.05)
        if client.poll() is None:
            os.write(master, b"\x1c")
        deadline = time.monotonic() + 5
        while client.poll() is None and time.monotonic() < deadline:
            drain(master)
            time.sleep(0.02)
        if client.poll() is None:
            client.terminate()
        client.wait()
    finally:
        os.close(master)


def wait_ready():
    status_file = OUTPUT / "status.json"
    deadline = time.monotonic() + DISCOVERY_TIMEOUT + 10
    while True:
        if status_file.is_file():
            status = read(status_file)
            if status.get("phase") == "ready":
                return
            if status.get("phase") == "error":
                raise RuntimeError(status.get("error"))
        if not session_exists():
            time.sleep(0.2)
            if status_file.is_file() and read(status_file).get("phase") == "error":
                raise RuntimeError(read(status_file).get("error"))
            raise RuntimeError("harness session exited before becoming ready")
        if time.monotonic() >= deadline:
            raise RuntimeError("harness did not create a session in time")
        time.sleep(0.2)


def shutdown(signum, frame):
    pid = None
    try:
        pid = int(TUI_PID.read_text())
    except (OSError, ValueError):
        pass
    if pid is not None:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pid = None
        if pid is not None:
            deadline = time.monotonic() + SHUTDOWN_TIMEOUT
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
    try:
        subprocess.run(
            [ZMX, "kill", SESSION],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        launch = read(PRIVATE / "launch.json")
        session = read(OUTPUT / "session.json").get("id") if (OUTPUT / "session.json").is_file() else None
        write(OUTPUT / "status.json", {"phase": "stopped", "mode": launch.get("mode"), "session": session})
    except (OSError, ValueError):
        pass
    fix_access()
    sys.exit(0)


def run(session, resume):
    launch = read(PRIVATE / "launch.json")
    environment = read(PRIVATE / "env.json")
    os.environ.update(environment)
    os.environ.setdefault("TERM", "xterm-256color")

    sys.path.insert(0, "/opt/vulnharness")
    driver = importlib.import_module("driver")
    prompt = None if resume else (INPUT / "prompt.md").read_text()
    ensure_pty()
    try:
        child = subprocess.Popen(
            driver.launch(session, resume, prompt),
            cwd=str(WORKSPACE),
            stdin=sys.stdin,
            stdout=sys.stdout,
            stderr=sys.stderr,
        )
        TUI_PID.parent.mkdir(parents=True, exist_ok=True)
        TUI_PID.write_text(str(child.pid))
        deadline = time.monotonic() + DISCOVERY_TIMEOUT
        while True:
            found = driver.discover(session)
            if found:
                session = found
                break
            if child.poll() is not None:
                raise RuntimeError(f"harness exited with code {child.returncode} before creating a session")
            if time.monotonic() >= deadline:
                raise RuntimeError("harness did not create a session in time")
            time.sleep(0.2)
        write(OUTPUT / "session.json", {"id": session})
        write(OUTPUT / "status.json", {"phase": "ready", "mode": launch.get("mode"), "session": session})
        child.wait()
    except Exception as error:
        fix_access()
        write(OUTPUT / "status.json", {"phase": "error", "error": str(error)})
        print(f"vulnharness: {error}", file=sys.stderr, flush=True)
        return 1
    finally:
        TUI_PID.unlink(missing_ok=True)

    write(OUTPUT / "status.json", {"phase": "shell", "mode": launch.get("mode"), "session": session})
    fix_access()
    reset_terminal()
    os.execvp("bash", ["bash"])


def attach():
    if not session_exists():
        print(f"vulnharness: session {SESSION!r} is not running", file=sys.stderr, flush=True)
        return 1
    try:
        os.execvp(ZMX, [ZMX, "attach", SESSION])
    except OSError as error:
        print(f"vulnharness: cannot attach: {error}", file=sys.stderr, flush=True)
        return 1


def supervise():
    launch = read(PRIVATE / "launch.json")
    environment = read(PRIVATE / "env.json")
    os.environ.update(environment)
    os.environ.setdefault("TERM", "xterm-256color")

    sys.path.insert(0, "/opt/vulnharness")
    driver = importlib.import_module("driver")
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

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
        else:
            session = driver.new_session()

        (OUTPUT / "status.json").unlink(missing_ok=True)
        start(session, resume)
        wait_ready()
    except Exception as error:
        fix_access()
        write(OUTPUT / "status.json", {"phase": "error", "error": str(error)})
        print(f"vulnharness: {error}", file=sys.stderr, flush=True)
        return 1

    while session_exists():
        time.sleep(0.5)
    return 0


def main():
    os.environ["ZMX_DIR"] = ZMX_DIR
    action = sys.argv[1] if len(sys.argv) > 1 else None
    if action == "attach":
        return attach()
    if action == "run":
        return run(sys.argv[2] or None, sys.argv[3] == "resume")
    return supervise()


if __name__ == "__main__":
    sys.exit(main())
