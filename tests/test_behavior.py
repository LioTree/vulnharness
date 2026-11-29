import os
import tarfile
import tempfile
import unittest
from pathlib import Path

from vulnharness.runs import Runs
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

    def snapshot_sqlite(self, container, output, source, destination):
        # Execute the container-side Python locally, translating only mount paths.
        from unittest.mock import patch
        from vulnharness.docker import Docker
        from vulnharness.util import execute

        def local_exec(*arguments):
            paths = [str(output / Path(path).relative_to("/vh/output")) for path in arguments[5:]]
            return execute([*arguments[2:5], *paths])

        docker = Docker()
        with patch.object(docker, "call", side_effect=local_exec):
            docker.snapshot_sqlite(container, output, source, destination)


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

    def test_cli_ls_shows_compact_table_and_keeps_json_details(self):
        import io
        import json
        import re
        from contextlib import chdir, redirect_stdout
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from vulnharness.cli import main

        legacy_dir = self.root / "runs" / "legacy"
        write(legacy_dir / "run.json", {"run_id": "legacy", "container": "vulnharness-legacy",
                                       "image": "custom:tag", "image_id": "sha256:old", "state": "removed"})
        with chdir(self.directory):
            started = self.runs.new("experiment/experiment.json", target=self.target)
        run_dir = Path(started["run_dir"])
        snapshot = datetime.now(timezone.utc)
        created_at = (snapshot - timedelta(days=2, hours=12)).isoformat()
        self.docker.containers[started["container"]]["State"]["StartedAt"] = (
            snapshot - timedelta(hours=3, minutes=30)).isoformat()
        record = read(run_dir / "run.json")
        record["created_at"] = created_at
        write(run_dir / "run.json", record)

        def ls(*flags):
            output = io.StringIO()
            with patch("vulnharness.runs.Docker", return_value=self.docker), redirect_stdout(output):
                self.assertEqual(main(["--home", str(self.root), "ls", *flags]), 0)
            return output.getvalue()

        self.assertEqual([re.split(r" {2,}", line) for line in ls("-a").splitlines()], [
            ["RUN ID", "IMAGE", "EXPERIMENT", "CREATED", "STATUS"],
            [started["run_id"], "custom:tag", "experiment", "2 days ago", "Up 3 hours"],
            ["legacy", "custom:tag", "-", "-", "Removed"],
        ])
        current, legacy = json.loads(ls("-a", "--json"))
        self.assertEqual(current["experiment_dir"], str(self.task))
        self.assertEqual(current["run_dir"], str(run_dir))
        self.assertEqual(current["created_at"], created_at)
        self.assertEqual(current["last_started_at"], started["events"][-1]["at"])
        self.assertEqual(legacy["run_dir"], str(legacy_dir))

    def test_cli_ls_filters_running_and_lists_newest_first(self):
        import io
        import json
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from vulnharness.cli import main

        resumed_at = "2026-11-05T00:00:00+00:00"
        for ident, day, running in (("aaa", 2, False), ("bbb", 3, True), ("ccc", 1, True), ("ddd", 4, None)):
            container = f"vulnharness-{ident}"
            if running is not None:
                self.docker.containers[container] = {"State": {"Running": running}}
            events = [{"event": "started", "at": "2026-11-02T01:00:00+00:00"},
                      {"event": "resumed", "at": resumed_at},
                      {"event": "resume_failed", "at": "2026-11-06T00:00:00+00:00"}] if ident == "aaa" else []
            write(self.root / "runs" / ident / "run.json", {
                "run_id": ident, "created_at": f"2026-11-0{day}T00:00:00+00:00",
                "container": container, "image": "custom:tag", "image_id": "sha256:fixture",
                "state": "running" if running else "stopped" if running is False else "removed", "events": events,
            })

        for flags, expected in (([], ["bbb", "ccc"]), (["--json"], ["bbb", "ccc"]),
                                (["-a"], ["ddd", "bbb", "aaa", "ccc"]),
                                (["--all", "--json"], ["ddd", "bbb", "aaa", "ccc"])):
            with self.subTest(flags=flags):
                output = io.StringIO()
                with patch("vulnharness.runs.Docker", return_value=self.docker), redirect_stdout(output):
                    self.assertEqual(main(["--home", str(self.root), "ls", *flags]), 0)
                if "--json" in flags:
                    rows = json.loads(output.getvalue())
                    self.assertEqual([row["run_id"] for row in rows], expected)
                    if "--all" in flags:
                        self.assertEqual(rows[2]["last_started_at"], resumed_at)
                        self.assertIsNone(rows[0]["last_started_at"])
                else:
                    rows = output.getvalue().splitlines()[1:]
                    self.assertEqual([row.split()[0] for row in rows], expected)
                    if "-a" in flags:
                        self.assertTrue(rows[2].endswith("  Stopped"))

    def test_cli_instruction_files_config_overrides_resume_and_export(self):
        import io
        import json
        from contextlib import chdir, redirect_stdout
        from unittest.mock import patch
        from vulnharness.cli import main

        caller = self.directory / "caller"
        caller.mkdir()
        for mode in ("config", "override", "cli-only", "no-agents"):
            with self.subTest(mode=mode):
                condition = dict(self.condition)
                prompt = b"Configured prompt\r\n"
                agents = b"Configured instructions\r\n"
                (self.task / "prompt.md").write_bytes(prompt)
                (self.task / "AGENTS.md").write_bytes(agents)
                condition["agents_file"] = "AGENTS.md"
                extra = []
                if mode in ("override", "cli-only"):
                    if mode == "override":
                        condition.update(prompt_file="missing-prompt.md", agents_file="missing-agents.md")
                    else:
                        condition.pop("prompt_file")
                        condition.pop("agents_file")
                    prompt, agents = b"CLI prompt\r\n", b"CLI instructions\r\n"
                    (caller / "prompt.md").write_bytes(prompt)
                    (caller / "AGENTS.md").write_bytes(agents)
                    extra = ["--prompt", "prompt.md", "--agents", "AGENTS.md"]
                elif mode == "no-agents":
                    condition.pop("agents_file")
                    agents = None
                write(self.experiment, condition)
                output = io.StringIO()
                with chdir(caller), patch("vulnharness.runs.Docker", return_value=self.docker), redirect_stdout(output):
                    self.assertEqual(main(["--home", str(self.root), "new", "--experiment", str(self.experiment),
                                           "--target", str(self.target), *extra]), 0)
                result = json.loads(output.getvalue())
                run = Path(result["run_dir"])
                self.assertEqual((run / "input/prompt.md").read_bytes(), prompt)
                self.assertEqual((run / "input/AGENTS.md").exists(), agents is not None)
                if agents is not None:
                    self.assertEqual((run / "input/AGENTS.md").read_bytes(), agents)
                self.experiment.unlink()
                (self.task / "prompt.md").unlink()
                (self.task / "AGENTS.md").unlink()
                identity = read(run / "output/session.json")
                self.runs.stop(result["run_id"], remove=True)
                self.runs.resume(result["run_id"])
                self.assertEqual(read(run / "output/session.json"), identity)
                destination = self.directory / ("export-" + mode)
                self.runs.export(result["run_id"], destination)
                exported = read(destination / "condition.json")
                self.assertEqual((destination / exported["prompt_file"]).read_bytes(), prompt)
                if agents is not None:
                    self.assertEqual((destination / exported["agents_file"]).read_bytes(), agents)
                else:
                    self.assertNotIn("agents_file", exported)

    def test_prompt_required_without_config_or_cli_file(self):
        self.condition.pop("prompt_file")
        write(self.experiment, self.condition)
        with self.assertRaisesRegex(Error, "prompt_file"):
            self.new()
        self.assertEqual(self.runs.records(), [])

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
    def test_running_export_closed_wal_uses_container_access(self):
        import sqlite3
        from contextlib import closing
        from unittest.mock import patch

        first = self.new()
        output = Path(first["run_dir"]) / "output"
        directory = output / "artifacts/sqlite proof"
        directory.mkdir()
        database = directory / "closed #1.db"
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE messages (content TEXT)")
            connection.execute("INSERT INTO messages VALUES ('committed before export')")
            connection.commit()
        self.assertFalse(Path(str(database) + "-wal").exists())
        self.assertFalse(Path(str(database) + "-shm").exists())
        before = database.read_bytes()
        directory.chmod(0o555)
        snapshot = self.docker.snapshot_sqlite

        def container_access(*arguments):
            # Model the container's write access only at the Docker boundary;
            # Core still sees a directory it cannot write outside this call.
            directory.chmod(0o755)
            try:
                snapshot(*arguments)
            finally:
                directory.chmod(0o555)

        try:
            self.assertFalse(os.access(directory, os.W_OK))
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
                with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                    connection.execute("SELECT * FROM messages").fetchall()
            destination = self.directory / "live-export"
            with patch.object(self.docker, "snapshot_sqlite", side_effect=container_access):
                self.runs.export(first["run_id"], destination)
            with tarfile.open(destination / "artifacts.tar.gz") as archive:
                member = "sqlite proof/closed #1.db"
                self.assertNotIn(member + "-wal", archive.getnames())
                self.assertNotIn(member + "-shm", archive.getnames())
                restored = self.directory / "restored.db"
                restored.write_bytes(archive.extractfile(member).read())
            with closing(sqlite3.connect(restored)) as connection:
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(connection.execute("SELECT * FROM messages").fetchall(), [("committed before export",)])
            self.assertEqual(database.read_bytes(), before)
            self.assertFalse(os.access(directory, os.W_OK))
            self.assertEqual(self.runs.inspect(first["run_id"])["status"], "running")
            self.assertFalse(list(output.glob("tmp*")), "Snapshot directory was not cleaned up")
        finally:
            directory.chmod(0o755)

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

if __name__ == "__main__":
    unittest.main()
