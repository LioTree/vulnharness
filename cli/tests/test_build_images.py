import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class ImageBuildTest(unittest.TestCase):
    def run_builder(self, exists):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docker = root / "docker"
            log = root / "calls"
            docker.write_text('#!/bin/sh\nif [ "$1" = image ]; then exit "$EXISTS_STATUS"; fi\nprintf "%s\\n" "$*" >> "$CALL_LOG"\n')
            docker.chmod(0o755)
            env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}",
                   "EXISTS_STATUS": "0" if exists else "1", "CALL_LOG": str(log),
                   "VULNHARNESS_BASE_TAG": "test-base",
                   "VULNHARNESS_PI_TAG": "test-pi:new",
                   "VULNHARNESS_CODEX_TAG": "test-codex:new",
                   "VULNHARNESS_OPENCODE_TAG": "test-opencode:new"}
            script = Path(__file__).resolve().parents[2] / "build-images.sh"
            result = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
            return result, log.read_text() if log.exists() else ""

    def test_existing_tag_refuses_all_builds(self):
        result, calls = self.run_builder(True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(calls, "")

    def test_one_builder_uses_root_context_and_selected_base(self):
        result, calls = self.run_builder(False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls.splitlines()), 4)
        for harness in ("pi", "codex", "opencode"):
            self.assertIn(f"-f harnesses/{harness}/Dockerfile .", calls)
        self.assertEqual(calls.count("--build-arg BASE_IMAGE=test-base"), 3)
