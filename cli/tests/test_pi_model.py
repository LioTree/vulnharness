#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.harness import CredentialSpec, HarnessFile, HarnessManifest
from cli.home import Home
from cli.tests.current_cli import main, NATIVE
from cli.run_store import target_id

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
        (home / "config.json").write_text('{"runtime":"sysbox-runc","extra_hosts":[],"harnesses":{"pi":"fixture-harness:test"},"mounts":[]}\n')
    profile = home / "profiles" / "pi"
    profile.mkdir(parents=True, exist_ok=True)
    for name in PI_MANIFEST.requires:
        (profile / name).write_text("{}\n")


class ModelPassThroughTest(unittest.TestCase):
    def setUp(self) -> None:
        self._manifest = patch("cli.main.read_manifest", return_value=PI_MANIFEST)
        self._manifest.start()
        self.addCleanup(self._manifest.stop)

    def test_up_passes_model_and_effort_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_profile(home_root)
            rc = main(
                [
                    "up",
                    "--home",
                    str(home_root),
                    "--target",
                    str(target),
                    "--run-id",
                    "m1",
                    "--model",
                    "grok-oauth/grok-4.6",
                    "--thinking",
                    "high",
                    "--no-start",
                ]
            )
            self.assertEqual(rc, 0)
            engine = next((home_root / "engine").iterdir())
            self.assertFalse((engine / "settings.json").exists())
            compose = (engine / "docker-compose.yaml").read_text()
            env=json.loads(compose)['services']['vulnharness']['environment']
            self.assertEqual(env['VULNHARNESS_MODEL'],'grok-oauth/grok-4.6')
            self.assertEqual(env['VULNHARNESS_EFFORT'],'high')
            self.assertNotIn("VULNHARNESS_PI_", compose)
            self.assertNotIn("target: /root/.pi/agent/models.json", compose)
            index = Home(home_root).load_index()
            tid = target_id(target)
            self.assertEqual(index["runs"][tid]["m1"]["model"], "grok-oauth/grok-4.6")
            self.assertEqual(index["runs"][tid]["m1"]["effort"], "high")
            self.assertEqual(index["runs"][tid]["m1"]["harness"], "pi")

    def test_rejects_model_suffix_instead_of_silently_extracting_effort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_profile(home_root)
            rc = main(
                [
                    "up",
                    "--home",
                    str(home_root),
                    "--target",
                    str(target),
                    "--run-id",
                    "m2",
                    "--model",
                    "grok-oauth/grok-4.6:xhigh",
                    "--no-start",
                ]
            )
            self.assertEqual(rc, 2)
            self.assertFalse(list((home_root / "engine").glob("*/docker-compose.yaml")))

    def test_resume_keeps_previous_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_profile(home_root)
            args = ["--home", str(home_root), "--target", str(target), "--no-start"]
            self.assertEqual(
                main(["up", *args, "--run-id", "keep", "--model", "grok-oauth/grok-4.6"]),
                0,
            )
            self.assertEqual(main(["up", *args, "--run-id", "keep"]), 0)
            compose = next((home_root / "engine").glob("*/docker-compose.yaml")).read_text()
            self.assertEqual(json.loads(compose)['services']['vulnharness']['environment']['VULNHARNESS_MODEL'],'grok-oauth/grok-4.6')

    def test_effort_rejected_when_harness_has_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_profile(home_root)
            manifest = HarnessManifest(
                id="pi",
                files=(HarnessFile("auth.json", "/root/.pi/agent/auth.json"),),
                effort=False,
                contract="v3",
                credentials=(CredentialSpec("auth.json"),),
                native=NATIVE,
            )
            with patch("cli.main.read_manifest", return_value=manifest):
                with self.assertRaises(SystemExit) as cm:
                    main(
                        [
                            "up",
                            "--home",
                            str(home_root),
                            "--target",
                            str(target),
                            "--effort",
                            "high",
                            "--no-start",
                        ]
                    )
            self.assertIn("does not accept", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
