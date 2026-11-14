import json
import multiprocessing
import os
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

from vulnharness import config, sources, targets
from vulnharness.runs import Runs
from vulnharness.docker import Docker, ENTRY
from vulnharness.util import Error, read, write


class FakeDocker:
    def __init__(self):
        self.containers = {}
        self.created = []

    def image(self, image):
        return {"Id": "sha256:original", "RepoDigests": ["image@sha256:original"], "Config": {"Labels": {}}}

    def inspect(self, name):
        return self.containers.get(name)

    def create(self, record, directory):
        self.created.append((record["image_id"], directory))
        self.containers[record["container"]] = {"State": {"Running": False}}

    def call(self, action, *args):
        if action in ("start", "stop"):
            self.containers[args[-1]]["State"]["Running"] = action == "start"
        elif action == "rm":
            del self.containers[args[-1]]
        return ""

    def wait_ready(self, record, directory, timeout):
        if not (directory / "output/session.json").exists():
            write(directory / "output/session.json", {"id": "original-session"})
            (directory / "output/trajectory/native.jsonl").write_text("original trajectory\n")


def prepare_worker(root, script, queue):
    try:
        queue.put(targets.prepare(Path(root), script, False, lambda _: False)[0])
    except Exception as exc:
        queue.put(str(exc))


class Behavior(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.root = self.directory / "vh"
        self.task = self.directory / "experiment"
        self.task.mkdir()
        (self.task / "prompt.md").write_text("Original task\n")
        self.condition = {"schema": "vulnharness.experiment-file/v1", "image": "custom:tag", "models": {"main": {"model": "deepseek/deepseek-flash", "effort": "low", "capacity": {"context_tokens": 100000}}},
                          "providers": {"deepseek": {"base_url": "https://example.test", "wire": "chat_completions"}}, "prompt_file": "prompt.md"}
        self.experiment = self.task / "experiment.json"
        write(self.experiment, self.condition)
        write(self.root / "auth.json", {"schema": "vulnharness.auth/v1", "providers": {"deepseek": {"type": "api_key", "key": "secret-test-only"}}})
        self.target = self.directory / "target"
        self.target.mkdir()
        self.docker = FakeDocker()
        self.runs = Runs(self.root, self.docker)

    def tearDown(self):
        self.temp.cleanup()

    def new(self, **kwargs):
        return self.runs.new(self.experiment, **({"target": self.target} if not kwargs else kwargs))

    def test_prompt_relative_to_experiment_and_independent_runs(self):
        first = self.new()
        second = self.new()
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(read(Path(first["run_dir"]) / "input/experiment.json"), self.condition)
        self.assertEqual(first["target"]["path"], str(self.target))
        self.assertEqual((Path(first["run_dir"]) / "input/prompt.md").read_text(), "Original task\n")

    def test_exclusive_target_and_fetch(self):
        for kwargs in ({}, {"target": self.target, "fetch": "fetch.sh"}, {"target": self.target, "refetch": True}):
            with self.assertRaises(Error):
                self.runs.new(self.experiment, **kwargs)

    def test_stop_down_resume_keeps_identity_image_and_prompt(self):
        first = self.new()
        ident = first["run_id"]
        run = Path(first["run_dir"])
        self.assertEqual(self.runs.stop(ident)["status"], "stopped")
        self.runs.resume(ident)
        self.assertEqual(len(self.docker.created), 1)
        self.assertEqual(self.runs.stop(ident, True)["status"], "removed")
        resumed = self.runs.resume(ident)
        self.assertEqual(self.docker.created[-1][0], "sha256:original")
        self.assertEqual(read(run / "output/session.json")["id"], "original-session")
        self.assertEqual(read(run / "input/launch.json"), {"mode": "resume"})
        self.assertEqual(len([x for x in resumed["events"] if x["event"] == "resumed"]), 2)
        self.assertEqual((run / "input/prompt.md").read_text(), "Original task\n")

    def test_resume_requires_session_and_original_target(self):
        first = self.new()
        self.runs.stop(first["run_id"])
        (Path(first["run_dir"]) / "output/session.json").unlink()
        with self.assertRaisesRegex(Error, "identity"):
            self.runs.resume(first["run_id"])

    def test_resume_rejects_running_container_with_harness_error(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from vulnharness.cli import main
        first = self.new()
        run = Path(first["run_dir"])
        write(run / "output/status.json", {"phase": "error", "error": "original session missing"})
        for state in ("running", "error"):
            with self.subTest(record_state=state):
                record = read(run / "run.json")
                record["state"] = state
                write(run / "run.json", record)
                with patch.object(self.docker, "call", wraps=self.docker.call) as call:
                    with self.assertRaisesRegex(Error, "still exiting.*wait.*retry resume"):
                        self.runs.resume(first["run_id"])
                    call.assert_not_called()
                self.assertEqual(read(run / "run.json"), record)
                self.assertEqual(read(run / "output/session.json")["id"], "original-session")
                errors = io.StringIO()
                with patch("vulnharness.cli.Runs", return_value=self.runs), redirect_stderr(errors), redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["resume", first["run_id"]]), 1)
                self.assertIn("wait until the container stops", errors.getvalue())

    def test_resume_is_idempotent_for_ready_running_container(self):
        from unittest.mock import patch
        first = self.new()
        run = Path(first["run_dir"])
        write(run / "output/status.json", {"phase": "ready", "session": {"id": "original-session"}})
        # A prior startup wait can have failed even though the Harness is ready now.
        record = read(run / "run.json")
        record["state"] = "error"
        write(run / "run.json", record)
        with patch.object(self.docker, "call", wraps=self.docker.call) as call:
            result = self.runs.resume(first["run_id"])
            call.assert_not_called()
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["harness"]["phase"], "ready")
        self.assertEqual(read(run / "run.json"), record)

    def test_export_frozen_inputs_no_credentials_or_sources(self):
        first = self.new()
        run = Path(first["run_dir"])
        (self.task / "prompt.md").write_text("Changed")
        (run / "output/trajectory/auth.json").write_text("secret-test-only")
        (run / "output/trajectory/private").mkdir()
        (run / "output/trajectory/private/key").write_text("secret-test-only")
        (run / "output/artifacts/result.txt").write_text("result")
        out = self.directory / "export"
        self.runs.export(first["run_id"], out)
        self.assertEqual(read(out / "condition.json")["prompt_file"], "./prompt.md")
        self.assertEqual((out / "prompt.md").read_text(), "Original task\n")
        with tarfile.open(out / "trajectory.tar.gz") as tar:
            self.assertEqual(tar.getnames(), ["native.jsonl"])
        self.assertNotIn("secret-test-only", (out / "provenance.json").read_text())
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["artifacts.tar.gz", "condition.json", "prompt.md", "provenance.json", "trajectory.tar.gz"])

    def test_fetch_reuse_refetch_active_and_old_script_export(self):
        script = self.directory / "fetch.sh"
        script.write_text("printf old > material\n")
        first = self.new(fetch=script)
        script.write_text("printf new > material\n")
        reused = self.new(fetch=script)
        self.assertEqual((Path(reused["target"]["path"]) / "material").read_text(), "old")
        with self.assertRaisesRegex(Error, "active run"):
            self.new(fetch=script, refetch=True)
        for record in self.runs.records():
            self.runs.stop(record["run_id"], True)
        refreshed = self.new(fetch=script, refetch=True)
        self.assertEqual((Path(refreshed["target"]["path"]) / "material").read_text(), "new")
        for record, content in [(first, "old"), (refreshed, "new")]:
            out = self.directory / record["run_id"]
            self.runs.export(record["run_id"], out)
            self.assertEqual((out / "fetch.sh").read_text(), f"printf {content} > material\n")

    def test_fetch_failure_and_missing_directory_retry(self):
        script = self.directory / "fetch.sh"
        script.write_text("printf partial > material\nexit 7\n")
        with self.assertRaisesRegex(Error, "exit 7"):
            targets.prepare(self.root, script, False, lambda _: False)
        script.write_text("printf good > material\n")
        _, target, _, content = targets.prepare(self.root, script, False, lambda _: False)
        self.assertEqual((target / "material").read_text(), "good")
        import shutil
        shutil.rmtree(target)
        targets.prepare(self.root, script, False, lambda _: False)
        self.assertEqual((target / "material").read_text(), "good")

    def test_concurrent_fetch_runs_once_in_target_cwd(self):
        script = self.directory / "fetch.sh"
        script.write_text(f"sleep 0.2\nprintf ran >> '{self.directory / 'calls'}'\npwd > cwd\n")
        queue = multiprocessing.Queue()
        processes = [multiprocessing.Process(target=prepare_worker, args=(str(self.root), str(script), queue)) for _ in range(3)]
        for process in processes:
            process.start()
        for process in processes:
            process.join(5)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(len({queue.get(timeout=1) for _ in processes}), 1)
        self.assertEqual((self.directory / "calls").read_text(), "ran")
        target = self.root / "targets" / targets.target_id(script) / "target"
        self.assertEqual((target / "cwd").read_text().strip(), str(target))

    def test_source_pin_and_package_relative_path_validation(self):
        self.condition["skills"] = [{"source": {"type": "git", "url": "example", "commit": "main"}, "path": "skills/a"}]
        write(self.experiment, self.condition)
        with self.assertRaisesRegex(Error, "40-character"):
            config.load(self.experiment)
        self.condition["skills"][0]["source"]["commit"] = "a" * 40
        self.condition["skills"][0]["path"] = "../outside"
        write(self.experiment, self.condition)
        with self.assertRaisesRegex(Error, "inside the source"):
            config.load(self.experiment)

    def test_export_sqlite_wal_snapshot_omits_native_credential_tables(self):
        import sqlite3
        first = self.new()
        run = Path(first["run_dir"])
        database = run / "output/trajectory/native.db"
        with sqlite3.connect(database) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE messages (content TEXT)")
            connection.execute("INSERT INTO messages VALUES ('saved in WAL')")
            connection.execute("CREATE TABLE credentials (key TEXT)")
            connection.execute("INSERT INTO credentials VALUES ('must-not-export')")
            connection.commit()
            write(run / "output/export-policy.json", {"sqlite_omit_tables": {"native.db": ["credentials"]}})
            out = self.directory / "export"
            self.runs.export(first["run_id"], out)
            with tarfile.open(out / "trajectory.tar.gz") as archive:
                self.assertNotIn("native.db-wal", archive.getnames())
                content = archive.extractfile("native.db").read()
            self.assertFalse(b"must-not-export" in content)
            exported = self.directory / "exported.db"
            exported.write_bytes(content)
            with sqlite3.connect(exported) as restored:
                self.assertEqual(restored.execute("SELECT * FROM messages").fetchall(), [("saved in WAL",)])
                self.assertEqual(restored.execute("SELECT * FROM credentials").fetchall(), [])

    @unittest.skipIf(os.geteuid() == 0, "Filesystem permission checks require an unprivileged user")
    def test_stopped_and_removed_sqlite_export_from_readonly_directory_with_or_without_wal(self):
        import hashlib
        import sqlite3
        import subprocess
        import sys
        from contextlib import closing
        for remove in (False, True):
            for leave_wal in (False, True):
                with self.subTest(removed=remove, wal=leave_wal):
                    first = self.new()
                    run = Path(first["run_dir"])
                    directory = run / "output/trajectory/native"
                    directory.mkdir()
                    database = directory / "native.db"
                    # A terminated writer leaves committed messages only in WAL.
                    # A cleanly closed writer checkpoints them but retains WAL mode.
                    program = """
import os,sqlite3,sys
connection=sqlite3.connect(sys.argv[1])
connection.execute('PRAGMA journal_mode=WAL')
connection.execute('PRAGMA wal_autocheckpoint=0')
connection.execute('CREATE TABLE messages (content TEXT)')
connection.execute('CREATE TABLE credentials (key TEXT)')
connection.commit()
connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()
connection.execute("INSERT INTO messages VALUES ('latest committed message')")
connection.execute("INSERT INTO credentials VALUES ('must-not-export')")
connection.commit()
connection.execute("INSERT INTO messages VALUES ('uncommitted message')")
if sys.argv[2]=='wal': os._exit(0)
connection.close()
"""
                    subprocess.run([sys.executable, "-c", program, str(database), "wal" if leave_wal else "closed"], check=True)
                    wal = Path(str(database) + "-wal")
                    self.assertEqual(wal.exists(), leave_wal)
                    Path(str(database) + "-shm").unlink(missing_ok=True)
                    write(run / "output/export-policy.json", {"sqlite_omit_tables": {"native/native.db": ["credentials"]}})
                    self.runs.stop(first["run_id"], remove=remove)
                    files = [database, *([wal] if leave_wal else [])]
                    for path in files:
                        path.chmod(0o444)
                    directory.chmod(0o555)
                    before = {path.name: (path.stat().st_mode, hashlib.sha256(path.read_bytes()).digest()) for path in files}
                    try:
                        self.assertFalse(os.access(directory, os.W_OK))
                        self.assertFalse(os.access(database, os.W_OK))
                        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
                            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly|unable to open"):
                                connection.execute("SELECT * FROM messages").fetchall()
                        out = self.directory / f"export-{first['run_id']}"
                        self.runs.export(first["run_id"], out)
                        with tarfile.open(out / "trajectory.tar.gz") as archive:
                            self.assertNotIn("native/native.db-wal", archive.getnames())
                            self.assertNotIn("native/native.db-shm", archive.getnames())
                            content = archive.extractfile("native/native.db").read()
                        self.assertFalse(b"must-not-export" in content)
                        exported = self.directory / f"{first['run_id']}.db"
                        exported.write_bytes(content)
                        with closing(sqlite3.connect(exported)) as restored:
                            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                            self.assertEqual(restored.execute("SELECT * FROM messages").fetchall(), [("latest committed message",)])
                            self.assertEqual(restored.execute("SELECT * FROM credentials").fetchall(), [])
                        self.assertEqual(before, {path.name: (path.stat().st_mode, hashlib.sha256(path.read_bytes()).digest()) for path in files})
                        self.assertFalse(Path(str(database) + "-shm").exists())
                    finally:
                        directory.chmod(0o755)
                        for path in files:
                            path.chmod(0o644)

    def test_cli_reports_sqlite_export_error_with_database_path_without_traceback(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from vulnharness.cli import main
        first = self.new()
        database = Path(first["run_dir"]) / "output/trajectory/broken.db"
        database.write_bytes(b"SQLite format 3\x00" + b"invalid database" * 20)
        errors = io.StringIO()
        with patch("vulnharness.cli.Runs", return_value=self.runs), redirect_stderr(errors), redirect_stdout(io.StringIO()):
            result = main(["export", first["run_id"], "--output", str(self.directory / "failed-export")])
        self.assertEqual(result, 1)
        self.assertIn("error:", errors.getvalue())
        self.assertIn(str(database), errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())

    def test_container_uses_direct_readonly_bind_and_generic_entry(self):
        from unittest.mock import patch
        docker = Docker()
        record = {"container": "vh-test", "run_id": "test", "image_id": "sha256:original", "target": {"path": str(self.target)},
                  "environment": {"runtime": "sysbox-runc", "extra_hosts": {"host.test": "host-gateway"},
                                  "mounts": [{"source": str(self.task), "target": "/extra", "read_only": True}]}}
        with patch.object(docker, "call") as call:
            docker.create(record, self.root / "runs/test")
        arguments = call.call_args.args
        self.assertIn(f"type=bind,src={self.target},dst=/workspace/target,readonly", arguments)
        self.assertIn(ENTRY, arguments)
        self.assertIn("sysbox-runc", arguments)
        self.assertIn("host.test:host-gateway", arguments)
        self.assertEqual(arguments[-2:], ("sha256:original", "serve"))
        self.assertNotIn("--rm", arguments)

    def test_git_skill_acquisition_keeps_pin_and_package_relative_load_path(self):
        import subprocess
        repo = self.directory / "skills-repo"
        skill = repo / "skills/audit"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: audit\ndescription: fixture\n---\nFixture Skill.\n")
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "add", "."], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "fixture"], check=True)
        commit = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        self.condition["skills"] = [{"source": {"type": "git", "url": str(repo), "commit": commit}, "path": "skills/audit"}]
        write(self.experiment, self.condition)
        first = self.new()
        self.assertEqual(first["skills"][0]["source"]["resolved_commit"], commit)
        self.assertEqual(first["skills"][0]["load_path"], "/vh/input/skills/0/skills/audit")
        self.assertTrue((Path(first["run_dir"]) / "input/skills/0/skills/audit/SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
