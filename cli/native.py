"""Host-side generic native image control; no harness-specific CLI knowledge."""
import json
import subprocess
import time
from pathlib import Path


def status(run_dir):
    path = Path(run_dir) / 'trajectory' / 'native-status.json'
    try: return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError): return {}


def wait_ready(ref, timeout=180, previous_token=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = status(ref.run_dir)
        if previous_token and current.get('token') == previous_token:
            time.sleep(.1)
            continue
        if current.get('phase') == 'error':
            raise SystemExit('error: native TUI failed: ' + current.get('error', 'unknown error'))
        if current.get('phase') in {'ready', 'prompt-started', 'prompt-finished', 'follow-up-started', 'follow-up-finished', 'waiting-for-user', 'interrupted'}:
            return current
        time.sleep(.1)
    raise SystemExit(f'error: native TUI did not become ready; see {ref.run_dir}/trajectory/tui.log')


def send(ref, manifest, text, *, followup=False):
    if manifest.native is None:
        raise SystemExit('error: a native TUI image is required')
    command = ['docker', 'exec', '-i', ref.project, *manifest.native.command, 'follow-up' if followup else 'send']
    proc = subprocess.run(command, input=text, text=True, capture_output=True)
    if proc.returncode:
        raise SystemExit('error: native prompt failed: ' + (proc.stderr or proc.stdout).strip())
    return json.loads(proc.stdout)
