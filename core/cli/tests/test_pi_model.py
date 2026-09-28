#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.harness import HarnessFile, HarnessManifest
from cli.home import Home
from cli.main import main
from cli.run_store import target_id

PI_MANIFEST = HarnessManifest(
    id="pi",
    files=(
        HarnessFile("auth.json", "/root/.pi/agent/auth.json"),
        HarnessFile("models.json", "/root/.pi/agent/models.json"),
    ),
    effort=True,
)


def write_profile(home: Path) -> None:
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
            self.assertIn("VULNHARNESS_MODEL=grok-oauth/grok-4.6", compose)
            self.assertIn("VULNHARNESS_EFFORT=high", compose)
            self.assertNotIn("VULNHARNESS_PI_", compose)
            self.assertIn("target: /root/.pi/agent/models.json", compose)
            index = Home(home_root).load_index()
            tid = target_id(target)
            self.assertEqual(index["runs"][tid]["m1"]["model"], "grok-oauth/grok-4.6")
            self.assertEqual(index["runs"][tid]["m1"]["effort"], "high")
            self.assertEqual(index["runs"][tid]["m1"]["harness"], "pi")

    def test_does_not_split_effort_out_of_model(self) -> None:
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
            self.assertEqual(rc, 0)
            compose = next((home_root / "engine").iterdir()).joinpath("docker-compose.yaml").read_text()
            self.assertIn("grok-oauth/grok-4.6:xhigh", compose)
            self.assertNotIn("VULNHARNESS_EFFORT=", compose)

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
            self.assertEqual(main(["up", *args, "--run-id", "keep", "-t", "{{hunt:logic}}"]), 0)
            engine = next((home_root / "engine").iterdir())
            self.assertIn("VULNHARNESS_MODEL=grok-oauth/grok-4.6", (engine / "docker-compose.yaml").read_text())
            self.assertIn("{{hunt:logic}}", (engine / "prompt.md").read_text())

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
