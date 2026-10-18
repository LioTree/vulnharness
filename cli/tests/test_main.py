#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.harness import CredentialSpec, HarnessFile, HarnessManifest
from cli.main import has_compose_project_flag, is_grok_oauth_name
from cli.tests.current_cli import main, NATIVE

PI_MANIFEST = HarnessManifest(
    id="pi",
    files=(),
    effort=True,
    contract="v3",
    credentials=(CredentialSpec("auth.json"),),
    native=NATIVE,
)


def write_profile(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    if not (home / "config.json").exists():
        (home / "config.json").write_text(
            '{"runtime":"sysbox-runc","extra_hosts":[],"harnesses":{"pi":"fixture-harness:test"},"mounts":[]}\n'
        )
    profile = home / "profiles" / "pi"
    profile.mkdir(parents=True, exist_ok=True)
    for name in PI_MANIFEST.requires:
        (profile / name).write_text("{}\n")


def _init_up(home: Path, target: Path, *extra: str) -> int:
    write_profile(home)
    return main(["up", "--home", str(home), "--target", str(target), "--no-start", *extra])


class CliMainTest(unittest.TestCase):
    def test_retired_image_is_rejected_before_fetch_or_run_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target"
            target.mkdir()
            script = root / "fetch.sh"
            script.write_text(f"touch {root / 'fetch-ran'}\n")
            (root / "home").mkdir()
            (root / "home" / "config.json").write_text('{"runtime":"sysbox-runc","extra_hosts":[],"harnesses":{"pi":"retired:image"},"mounts":[]}\n')
            retired = HarnessManifest(id="pi", files=(), effort=True)
            with patch("cli.main.read_manifest", return_value=retired):
                with self.assertRaisesRegex(SystemExit, "retired harness image"):
                    main(["up", "--home", str(root / "home"), "--target", str(target), "--fetch", str(script), "--no-start"])
            self.assertFalse((root / "fetch-ran").exists())
            self.assertFalse(list((root / "home" / "engine").glob("*/experiment.json")))

    def setUp(self) -> None:
        self._manifest = patch("cli.main.read_manifest", return_value=PI_MANIFEST)
        self._manifest.start()
        self.addCleanup(self._manifest.stop)

    def test_project_flag_guard_does_not_block_container_arguments(self) -> None:
        self.assertTrue(has_compose_project_flag(("-p", "wrong", "ps")))
        self.assertTrue(has_compose_project_flag(("--project-name=wrong", "ps")))
        self.assertFalse(
            has_compose_project_flag(("exec", "-T", "vulnharness", "tmux", "capture-pane", "-p"))
        )

    def test_exec_default_tmux_and_custom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            self.assertEqual(_init_up(home, target, "--run-id", "t1"), 0)
            calls: list[tuple[str, ...]] = []

            class Fake:
                returncode = 0

            def fake_compose(ref, *args: str, check: bool = True):
                calls.append(args)
                return Fake()

            with (
                patch("cli.main.run_container_names", return_value=["vh-plug-t1"]),
                patch("cli.main.compose_run", side_effect=fake_compose),
            ):
                rc = main(["exec", "--home", str(home), "--target", str(target), "-T"])
                self.assertEqual(rc, 0)
                rc = main(["exec", "--home", str(home), "--target", str(target), "-T", "true"])
                self.assertEqual(rc, 0)
            self.assertEqual(
                calls[0],
                ("exec", "-T", "vulnharness", *NATIVE.attach),
            )
            self.assertEqual(calls[1], ("exec", "-T", "vulnharness", "true"))

    def test_exec_requires_running(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            self.assertEqual(_init_up(home, target, "--run-id", "t1"), 0)
            with patch("cli.main.run_container_names", return_value=[]):
                with self.assertRaises(SystemExit) as cm:
                    main(["exec", "--home", str(home), "--target", str(target)])
            self.assertIn("no running containers", str(cm.exception))

    def test_refuse_grok_oauth_down(self) -> None:
        self.assertTrue(is_grok_oauth_name("vh-grok-oauth-t1"))
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            self.assertEqual(_init_up(home, target, "--name", "grok-oauth", "--run-id", "t1"), 0)
            with self.assertRaises(SystemExit) as cm:
                main(["down", "--home", str(home), "--target", str(target), "--name", "grok-oauth"])
            self.assertTrue(cm.exception.code)

    def test_ignores_local_compose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            target = Path(tmp) / "dig"
            target.mkdir()
            (target / "docker-compose.yaml").write_text("services: {}\n")
            self.assertEqual(_init_up(home, target, "--run-id", "t1"), 0)
            self.assertEqual((target / "docker-compose.yaml").read_text(), "services: {}\n")
            self.assertFalse((target / "artifacts").exists())
            engine = list((home / "engine").iterdir())
            self.assertEqual(len(engine), 1)
            self.assertTrue((engine[0] / "docker-compose.yaml").is_file())

    def test_down_without_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            self.assertEqual(_init_up(home, target, "--run-id", "t1"), 0)
            (home / "profiles" / "pi" / "auth.json").unlink()

            class Fake:
                returncode = 0

            with patch("cli.main.compose_run", return_value=Fake()) as mocked:
                rc = main(["down", "--home", str(home), "--target", str(target)])
            self.assertEqual(rc, 0)
            mocked.assert_called()


if __name__ == "__main__":
    unittest.main()
