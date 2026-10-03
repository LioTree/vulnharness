"""Shared no-inference fixture defaults for CLI lifecycle tests."""
import json
from pathlib import Path

from cli.main import main as run_cli
from cli.harness import NativeSpec

NATIVE = NativeSpec(
    ('python3', '-m', 'runtime.native'),
    ('tmux', '-L', 'vulnharness', 'attach', '-r', '-t', 'vulnharness'),
    ('tmux', '-L', 'vulnharness', 'attach', '-t', 'vulnharness'),
)


def main(argv):
    argv = list(argv)
    if argv[0] == "up":
        if "--model" not in argv:
            argv += ["--model", "grok-oauth/grok-4.6"]
        if "--effort" not in argv and "--thinking" not in argv:
            argv += ["--effort", "low"]
        root = Path(argv[argv.index("--home") + 1])
        root.mkdir(parents=True, exist_ok=True)
        (root / "providers.json").write_text(json.dumps({"providers": {
            "grok-oauth": {"base_url": "http://offline.invalid/v1", "wire": "responses"}
        }}))
    return run_cli(argv)
