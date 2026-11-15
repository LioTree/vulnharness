"""Run with VULNHARNESS_TEST_IMAGE set to a locally built Harness image."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


IMAGE = os.environ.get("VULNHARNESS_TEST_IMAGE")
SOURCE = Path(__file__).resolve().parents[1] / "src"


@unittest.skipUnless(IMAGE, "Set VULNHARNESS_TEST_IMAGE to run Docker mount integration tests")
class DockerMounts(unittest.TestCase):
    def test_cli_mount_sources_resolve_from_experiment_directory(self):
        with tempfile.TemporaryDirectory() as temporary, \
             tempfile.TemporaryDirectory(prefix=".vulnharness-mount-test-", dir=Path.home()) as tilde:
            root = Path(temporary)
            project, caller, home = (root / name for name in ("project", "caller", "home"))
            for directory in (project / "materials", project / "target", caller / "materials", home):
                directory.mkdir(parents=True)
            (project / "materials/proof").write_text("EXPERIMENT_DIRECTORY_CONTENT")
            (caller / "materials/proof").write_text("WRONG_CALLER_DIRECTORY_CONTENT")
            absolute = root / "absolute-proof"
            absolute.write_text("ABSOLUTE_SOURCE_CONTENT")
            tilde_file = Path(tilde) / "proof"
            tilde_file.write_text("TILDE_SOURCE_CONTENT")
            (project / "prompt.md").write_text("Reply with OK.")
            experiment = project / "experiment.json"
            experiment.write_text(json.dumps({
                "schema": "vulnharness.experiment-file/v1",
                "image": IMAGE,
                "models": {"main": {"model": "fixture/mount-test", "effort": "off",
                                     "capacity": {"context_tokens": 131072}}},
                "providers": {"fixture": {"base_url": "http://127.0.0.1:9/v1", "wire": "responses"}},
                "prompt_file": "prompt.md",
                "environment": {"runtime": "runc", "mounts": [
                    {"source": "./materials", "target": "/audit-relative", "read_only": False},
                    {"source": str(absolute), "target": "/audit-absolute"},
                    {"source": "~/" + str(tilde_file.relative_to(Path.home())), "target": "/audit-tilde"},
                ]},
            }))
            (home / "auth.json").write_text(json.dumps({
                "schema": "vulnharness.auth/v1",
                "providers": {"fixture": {"type": "api_key", "key": "local-mount-fixture"}},
            }))
            command = [sys.executable, "-m", "vulnharness", "--home", str(home)]
            env = {**os.environ, "PYTHONPATH": str(SOURCE)}

            def cli(*arguments):
                return subprocess.run([*command, *arguments], cwd=caller, env=env,
                                      text=True, capture_output=True, timeout=150)

            try:
                started = cli("new", "--experiment", str(experiment), "--target", str(project / "target"))
                self.assertEqual(started.returncode, 0, started.stderr)
                record = json.loads(started.stdout)
                container = "vulnharness-" + record["run_id"]
                probe = """
import json
from pathlib import Path
values = {name: Path(path).read_text() for name, path in (
    ('relative', '/audit-relative/proof'), ('absolute', '/audit-absolute'), ('tilde', '/audit-tilde'))}
Path('/audit-relative/written-by-container').write_text('CONTAINER_WRITE_CONTENT')
print(json.dumps(values))
"""
                result = subprocess.run(["docker", "exec", container, "python3", "-c", probe],
                                        text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {
                    "relative": "EXPERIMENT_DIRECTORY_CONTENT",
                    "absolute": "ABSOLUTE_SOURCE_CONTENT",
                    "tilde": "TILDE_SOURCE_CONTENT",
                })
                self.assertEqual((project / "materials/written-by-container").read_text(), "CONTAINER_WRITE_CONTENT")
                self.assertFalse((caller / "materials/written-by-container").exists())
                condition = json.loads(experiment.read_text())
                condition["environment"]["mounts"][0]["source"] = "./missing-materials"
                experiment.write_text(json.dumps(condition))
                rejected = cli("new", "--experiment", str(experiment), "--target", str(project / "target"))
                self.assertEqual(rejected.returncode, 1)
                self.assertIn(str(project / "missing-materials"), rejected.stderr)
                self.assertNotIn(str(caller / "missing-materials"), rejected.stderr)
                listed = cli("ls", "--json")
                self.assertEqual(listed.returncode, 0, listed.stderr)
                self.assertEqual([item["run_id"] for item in json.loads(listed.stdout)], [record["run_id"]])
            finally:
                for path in (home / "runs").glob("*/run.json"):
                    run_id = json.loads(path.read_text())["run_id"]
                    stopped = cli("down", run_id)
                    self.assertEqual(stopped.returncode, 0, stopped.stderr)
                cleanup = subprocess.run([
                    "docker", "run", "--rm", "--mount", f"type=bind,src={root},dst=/cleanup",
                    "--entrypoint", "python3", IMAGE, "-c",
                    "import shutil;from pathlib import Path;p=Path('/cleanup/home/runs');"
                    "shutil.rmtree(p) if p.exists() else None",
                ], text=True, capture_output=True, timeout=30)
                self.assertEqual(cleanup.returncode, 0, cleanup.stderr)


if __name__ == "__main__":
    unittest.main()
