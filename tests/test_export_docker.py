"""Run with VULNHARNESS_TEST_IMAGE set to a locally built Harness image."""
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path


IMAGE = os.environ.get("VULNHARNESS_TEST_IMAGE")
SOURCE = Path(__file__).resolve().parents[1] / "src"


@unittest.skipUnless(IMAGE, "Set VULNHARNESS_TEST_IMAGE to run Docker export regressions")
class DockerExport(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, "Filesystem permission checks require an unprivileged user")
    def test_running_export_reads_closed_and_live_container_owned_wal_databases(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home, target = root / "home", root / "target"
            home.mkdir()
            target.mkdir()
            (root / "prompt.md").write_text("Reply with OK.")
            experiment = root / "experiment.json"
            experiment.write_text(json.dumps({
                "schema": "vulnharness.experiment-file/v1", "image": IMAGE,
                "models": {"main": {"model": "fixture/export-test", "effort": "off",
                                     "capacity": {"context_tokens": 131072}}},
                "providers": {"fixture": {"base_url": "http://127.0.0.1:9/v1", "wire": "responses"}},
                "prompt_file": "prompt.md", "environment": {"runtime": "runc"},
            }))
            (home / "auth.json").write_text(json.dumps({
                "schema": "vulnharness.auth/v1",
                "providers": {"fixture": {"type": "api_key", "key": "local-export-fixture"}},
            }))

            def command(*arguments):
                result = subprocess.run(arguments, env={**os.environ, "PYTHONPATH": str(SOURCE)},
                                        text=True, capture_output=True, timeout=180)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            def cli(*arguments):
                return command(sys.executable, "-m", "vulnharness", "--home", str(home), *arguments)

            def wait_for(path):
                deadline = time.monotonic() + 15
                while not path.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(path.exists(), f"Database writer did not produce {path.name}")

            def rows_from_archive(destination, archive_name, member):
                with tarfile.open(destination / archive_name) as archive:
                    self.assertNotIn(member + "-wal", archive.getnames())
                    self.assertNotIn(member + "-shm", archive.getnames())
                    content = archive.extractfile(member).read()
                self.assertNotIn(b"EXPORT_CREDENTIAL_SENTINEL", content)
                restored = root / "restored.db"
                restored.write_bytes(content)
                with closing(sqlite3.connect(restored)) as connection:
                    self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    return connection.execute("SELECT value FROM messages ORDER BY rowid").fetchall()

            try:
                run = json.loads(cli("new", "--experiment", str(experiment), "--target", str(target)))
                container = "vulnharness-" + run["run_id"]
                output = Path(run["run_dir"]) / "output"
                # The live writer keeps a committed row in WAL and an uncommitted row
                # in its transaction, then accepts a second write after the export.
                program = """
import json, sqlite3, time
from pathlib import Path
output = Path('/vh/output')
closed_dir = output / 'artifacts/sqlite proof'
closed_dir.mkdir()
closed = sqlite3.connect(closed_dir / 'closed #1.db')
closed.execute('PRAGMA journal_mode=WAL')
closed.execute('CREATE TABLE messages (value TEXT)')
closed.execute("INSERT INTO messages VALUES ('closed committed')")
closed.commit()
closed.close()
live_dir = output / 'trajectory/sqlite proof'
live_dir.mkdir()
policy_path = output / 'export-policy.json'
policy = json.loads(policy_path.read_text()) if policy_path.exists() else {}
policy.setdefault('sqlite_omit_tables', {})['sqlite proof/live.db'] = ['credentials']
policy_path.write_text(json.dumps(policy))
live = sqlite3.connect(live_dir / 'live.db')
live.execute('PRAGMA journal_mode=WAL')
live.execute('PRAGMA wal_autocheckpoint=0')
live.execute('CREATE TABLE messages (value TEXT)')
live.execute('CREATE TABLE credentials (key TEXT)')
live.commit()
live.execute('PRAGMA wal_checkpoint(TRUNCATE)')
live.execute("INSERT INTO messages VALUES ('live committed')")
live.execute("INSERT INTO credentials VALUES ('EXPORT_CREDENTIAL_SENTINEL')")
live.commit()
live.execute("INSERT INTO messages VALUES ('uncommitted')")
(output / 'writer-ready').touch()
while not (output / 'continue-writer').exists():
    time.sleep(.05)
live.rollback()
live.execute("INSERT INTO messages VALUES ('after export')")
live.commit()
live.close()
(output / 'writer-finished').touch()
"""
                command("docker", "exec", "-d", container, "python3", "-c", program)
                wait_for(output / "writer-ready")
                closed = output / "artifacts/sqlite proof/closed #1.db"
                self.assertEqual(closed.stat().st_uid, 0)
                self.assertFalse(os.access(closed.parent, os.W_OK))
                self.assertFalse(Path(str(closed) + "-wal").exists())
                self.assertFalse(Path(str(closed) + "-shm").exists())
                original = closed.read_bytes()
                first = root / "export-live"
                cli("export", run["run_id"], "--output", str(first))
                self.assertEqual(rows_from_archive(first, "artifacts.tar.gz", "sqlite proof/closed #1.db"),
                                 [("closed committed",)])
                self.assertEqual(rows_from_archive(first, "trajectory.tar.gz", "sqlite proof/live.db"),
                                 [("live committed",)])
                self.assertEqual(closed.read_bytes(), original)
                self.assertEqual(json.loads(cli("inspect", run["run_id"]))["status"], "running")
                (output / "continue-writer").touch()
                wait_for(output / "writer-finished")
                second = root / "export-live-again"
                cli("export", run["run_id"], "--output", str(second))
                self.assertEqual(rows_from_archive(second, "trajectory.tar.gz", "sqlite proof/live.db"),
                                 [("live committed",), ("after export",)])
            finally:
                for path in (home / "runs").glob("*/run.json"):
                    cli("down", json.loads(path.read_text())["run_id"])
                command("docker", "run", "--rm", "--mount", f"type=bind,src={root},dst=/cleanup",
                        "--entrypoint", "python3", IMAGE, "-c",
                        "import shutil; from pathlib import Path; p=Path('/cleanup/home/runs'); "
                        "shutil.rmtree(p) if p.exists() else None")


if __name__ == "__main__":
    unittest.main()
