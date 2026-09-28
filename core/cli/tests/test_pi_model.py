#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cli.home import PI_FILES, Home
from cli.main import main
from cli.pi_model import apply_model, parse_model
from cli.run_store import target_id


def write_pi(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(
        json.dumps(
            {
                "defaultProvider": "grok-oauth",
                "defaultModel": "grok-4.6",
                "defaultThinkingLevel": "xhigh",
                "teammateDefaultProvider": "grok-oauth",
                "teammateDefaultModel": "grok-4.6",
                "teammateDefaultThinkingLevel": "xhigh",
            }
        )
        + "\n"
    )
    for name in PI_FILES:
        if name == "settings.json":
            continue
        (home / name).write_text("{}\n")


class PiModelTest(unittest.TestCase):
    def test_parse_model(self) -> None:
        spec = parse_model("grok-oauth/grok-4.6:xhigh")
        self.assertEqual(spec.provider, "grok-oauth")
        self.assertEqual(spec.model, "grok-4.6")
        self.assertEqual(spec.thinking, "xhigh")
        self.assertEqual(spec.model_flag, "grok-oauth/grok-4.6")
        spec = parse_model("grok-4.6", thinking="high")
        self.assertEqual(spec.provider, None)
        self.assertEqual(spec.model, "grok-4.6")
        self.assertEqual(spec.thinking, "high")

    def test_apply_overrides_leader_and_teammate(self) -> None:
        out = apply_model(
            {"defaultProvider": "xai", "defaultModel": "old"},
            parse_model("grok-oauth/grok-4.6", thinking="low"),
        )
        self.assertEqual(out["defaultProvider"], "grok-oauth")
        self.assertEqual(out["teammateDefaultProvider"], "grok-oauth")
        self.assertEqual(out["defaultModel"], "grok-4.6")
        self.assertEqual(out["teammateDefaultModel"], "grok-4.6")
        self.assertEqual(out["defaultThinkingLevel"], "low")
        self.assertEqual(out["teammateDefaultThinkingLevel"], "low")

    def test_up_writes_run_settings_and_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_pi(home_root)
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
            settings = json.loads((engine / "settings.json").read_text())
            self.assertEqual(settings["defaultModel"], "grok-4.6")
            self.assertEqual(settings["teammateDefaultThinkingLevel"], "high")
            compose = (engine / "docker-compose.yaml").read_text()
            self.assertIn("VULNHARNESS_PI_MODEL=grok-oauth/grok-4.6", compose)
            self.assertIn("VULNHARNESS_PI_THINKING=high", compose)
            self.assertIn(str(engine / "settings.json"), compose)
            index = Home(home_root).load_index()
            tid = target_id(target)
            self.assertEqual(index["runs"][tid]["m1"]["model"], "grok-oauth/grok-4.6")

    def test_resume_keeps_previous_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_pi(home_root)
            args = ["--home", str(home_root), "--target", str(target), "--no-start"]
            self.assertEqual(
                main(["up", *args, "--run-id", "keep", "--model", "grok-oauth/grok-4.6"]),
                0,
            )
            self.assertEqual(main(["up", *args, "--run-id", "keep", "-t", "{{hunt:logic}}"]), 0)
            compose = next((home_root / "engine").iterdir()) / "docker-compose.yaml"
            self.assertIn("VULNHARNESS_PI_MODEL=grok-oauth/grok-4.6", compose.read_text())


if __name__ == "__main__":
    unittest.main()
