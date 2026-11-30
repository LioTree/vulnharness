#!/usr/bin/env python3
"""Docker CLI wrapper that starts a nested daemon when the requested call needs one."""

import os
import subprocess
import sys
import time

DOCKER = "/usr/bin/docker"
LOG = "/vh/output/docker.log"
CLIENT_ONLY = {"help", "completion", "--version", "-v", "--help", "-h"}


def available():
    return subprocess.run([DOCKER, "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def needs_daemon(args):
    if not args or args[0] in CLIENT_ONLY or args[0].startswith("-"):
        return False
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        return False
    return not any(arg in ("--host", "-H", "--context", "-c") or arg.startswith("--host=") or arg.startswith("--context=") for arg in args)


def daemon():
    if available():
        return True
    log = open(LOG, "ab") if os.path.isdir(os.path.dirname(LOG)) else open("/tmp/docker.log", "ab")
    process = subprocess.Popen(
        ["dockerd", "--host=unix:///var/run/docker.sock"],
        stdout=log,
        stderr=log,
        start_new_session=True,
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if available():
            return True
        if process.poll() is not None:
            break
        time.sleep(0.5)
    print("vulnharness: nested Docker daemon is unavailable", file=sys.stderr)
    return False


def main():
    args = sys.argv[1:]
    if needs_daemon(args) and not os.environ.get("DOCKER_HOST") and not daemon():
        return 1
    os.execv(DOCKER, [DOCKER] + args)


if __name__ == "__main__":
    sys.exit(main())
