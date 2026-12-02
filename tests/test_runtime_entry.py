import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


source = Path(__file__).resolve().parents[1] / "images" / "runtime" / "entry.py"
spec = importlib.util.spec_from_file_location("runtime_entry", source)
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


class AttachTest(unittest.TestCase):
    def test_missing_session_does_not_create_one(self):
        missing = subprocess.CompletedProcess(["zmx", "get", entry.SESSION], 1)
        stderr = io.StringIO()
        with mock.patch.object(entry.subprocess, "run", return_value=missing) as run, \
             mock.patch.object(entry.os, "execvp") as execvp, \
             contextlib.redirect_stderr(stderr):
            code = entry.attach()
        self.assertEqual(code, 1)
        self.assertEqual(run.call_args.args[0], ["zmx", "get", entry.SESSION])
        execvp.assert_not_called()
        self.assertIn("is not running", stderr.getvalue())

    def test_existing_session_is_attached(self):
        existing = subprocess.CompletedProcess(["zmx", "get", entry.SESSION], 0)
        with mock.patch.object(entry.subprocess, "run", return_value=existing) as run, \
             mock.patch.object(entry.os, "execvp") as execvp:
            entry.attach()
        self.assertEqual(run.call_args.args[0], ["zmx", "get", entry.SESSION])
        execvp.assert_called_once_with("zmx", ["zmx", "attach", entry.SESSION])

    def test_start_accepts_none_session_for_drivers_without_preassigned_id(self):
        client = mock.Mock()
        client.poll.return_value = 0
        with mock.patch.object(entry.pty, "openpty", return_value=(10, 11)), \
             mock.patch.object(entry.fcntl, "ioctl"), \
             mock.patch.object(entry.os, "close"), \
             mock.patch.object(entry.os, "set_blocking"), \
             mock.patch.object(entry, "session_exists", return_value=True), \
             mock.patch.object(entry.subprocess, "Popen", return_value=client) as popen:
            entry.start(None, False)
        argv = popen.call_args.args[0]
        self.assertTrue(all(isinstance(arg, str) for arg in argv))
        self.assertEqual(argv[-3:], ["run", "", "new"])


class MaterializeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.input = self.root / "input"
        self.input.mkdir()
        self.native = self.input / "native"
        self.target = self.root / "shared" / "config"
        self.target.mkdir(parents=True)
        self.settings = self.target / "settings.json"
        self.settings.write_text("shared settings")
        self.driver = SimpleNamespace(config_target=lambda env: self.target)
        patch = mock.patch.object(entry, "INPUT", self.input)
        patch.start()
        self.addCleanup(patch.stop)

    def materialize(self, mount):
        entry.materialize({"mounts": [{"target": str(mount), "read_only": False}]}, self.driver)

    def test_no_native_files_does_not_modify_shared_config(self):
        self.settings.chmod(0o400)
        before = (self.target.stat().st_mtime_ns, self.settings.stat().st_mode)
        for empty_native in (False, True):
            with self.subTest(empty_native=empty_native):
                if empty_native:
                    self.native.mkdir()
                self.materialize(self.target)
                self.assertEqual((self.target.stat().st_mtime_ns, self.settings.stat().st_mode), before)
                self.assertEqual(self.settings.read_text(), "shared settings")

    def test_explicit_config_cannot_overlap_a_writable_mount(self):
        self.native.mkdir()
        (self.native / "settings.json").write_text("experiment settings")
        for mount in (self.target, self.target.parent, self.target / "subdirectory"):
            with self.subTest(mount=mount):
                with self.assertRaisesRegex(RuntimeError, "config.*overlaps writable mount"):
                    self.materialize(mount)
                self.assertEqual(self.settings.read_text(), "shared settings")

    def test_explicit_config_materializes_with_unrelated_mount(self):
        self.native.mkdir()
        settings = self.native / "settings.json"
        settings.write_text("experiment settings")
        settings.chmod(0o400)

        self.materialize(self.target.with_name("config-cache"))

        self.assertEqual(self.settings.read_text(), "experiment settings")
        self.assertEqual(self.settings.stat().st_mode & 0o200, 0o200)
