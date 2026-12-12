import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

HARNESS_CASES = [
    ("pi", "PI_VERSION", "1.5.2"),
    ("opencode", "OPENCODE_VERSION", "2.2.7"),
    ("codex", "CODEX_VERSION", "0.170.0"),
    ("grok", "GROK_VERSION", "1.0.92"),
]


def run_make(*args):
    return subprocess.run(
        ["make", "-n", *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )


class MakefileTest(unittest.TestCase):
    def test_base_builds_without_harness_versions(self):
        result = run_make("base")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-t vulnharness-base:0.2.0 -f images/base/Dockerfile .", result.stdout)

    def test_harness_targets_require_explicit_non_latest_version(self):
        for target, var, version in HARNESS_CASES:
            with self.subTest(target=target, case="missing"):
                result = run_make(target)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(var, result.stderr)

            with self.subTest(target=target, case="latest"):
                result = run_make(target, f"{var}=latest")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(var, result.stderr)

            with self.subTest(target=target, case="explicit"):
                result = run_make(target, f"{var}={version}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"--build-arg {var}={version}", result.stdout)
                self.assertIn(f"-t vulnharness-{target}:{version}-vh0.2.0", result.stdout)

    def test_all_requires_all_versions_and_tags_every_image(self):
        missing = run_make("all", "PI_VERSION=1.5.2")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("OPENCODE_VERSION", missing.stderr)

        complete = run_make("all", *(f"{var}={version}" for _, var, version in HARNESS_CASES))
        self.assertEqual(complete.returncode, 0, complete.stderr)
        self.assertIn("-t vulnharness-base:0.2.0", complete.stdout)
        for target, _, version in HARNESS_CASES:
            self.assertIn(f"-t vulnharness-{target}:{version}-vh0.2.0", complete.stdout)
