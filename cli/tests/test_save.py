#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.harness import CredentialSpec, HarnessFile, HarnessManifest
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
        (home / "config.json").write_text('{"runtime":"sysbox-runc","extra_hosts":[],"harnesses":{"pi":"fixture-harness:test"},"mounts":[]}\n')
    profile = home / "profiles" / "pi"
    profile.mkdir(parents=True)
    (profile / "auth.json").write_text("{}\n", encoding="utf-8")
    (profile / "models.json").write_text("{}\n", encoding="utf-8")
    (profile / "web-search.json").write_text("{}\n", encoding="utf-8")


class SaveAndFetchTest(unittest.TestCase):
    def setUp(self) -> None:
        self._manifest = patch("cli.main.read_manifest", return_value=PI_MANIFEST)
        self._manifest.start()
        self.addCleanup(self._manifest.stop)
        docker = patch('cli.save.docker', return_value='')
        docker.start()
        self.addCleanup(docker.stop)

    def test_fetch_failure_does_not_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            target = root / "src"
            target.mkdir()
            write_profile(home)
            script = root / "fetch.sh"
            script.write_text("echo no >&2\nexit 3\n", encoding="utf-8")
            code = main(
                [
                    "up",
                    "--home",
                    str(home),
                    "--target",
                    str(target),
                    "--fetch",
                    str(script),
                    "--no-start",
                    "--run-id",
                    "f1",
                ]
            )
            self.assertEqual(code, 3)
            self.assertFalse(list((home / "engine").glob("*/docker-compose.yaml")))

    def test_fetch_is_refused_before_touching_a_live_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            target = root / "src"
            target.mkdir()
            write_profile(home)
            self.assertEqual(
                main(
                    [
                        "up",
                        "--home",
                        str(home),
                        "--target",
                        str(target),
                        "--run-id",
                        "live",
                        "--no-start",
                    ]
                ),
                0,
            )
            marker = root / "fetch-ran"
            script = root / "fetch.sh"
            script.write_text(f"touch {marker}\n", encoding="utf-8")
            with patch("cli.main.run_container_names", return_value=["vh-src-live"]):
                with self.assertRaises(SystemExit) as cm:
                    main(
                        [
                            "up",
                            "--home",
                            str(home),
                            "--target",
                            str(target),
                            "--fetch",
                            str(script),
                            "--new",
                            "--no-start",
                        ]
                    )
            self.assertIn("refusing --fetch", str(cm.exception))
            self.assertFalse(marker.exists())

    def test_save_packs_trajectory_and_skips_empty_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            target = root / "src"
            target.mkdir()
            (target / "app.php").write_text("<?php\n", encoding="utf-8")
            write_profile(home)
            skills = root / "skills" / "demo"
            skills.mkdir(parents=True)
            (skills / "SKILL.md").write_text("# demo\n", encoding="utf-8")
            from cli.tests.git_fixture import commit_skill
            commit_skill(skills.parent)
            (home / "config.json").write_text(
                json.dumps(
                    {
                        "runtime": "sysbox-runc",
                        "extra_hosts": [],
                        "harnesses": {"pi": "vulnharness-pi:0.85.1"},
                        "mounts": [],
                        "skills": [str(skills.parent)],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                main(
                    [
                        "up",
                        "--home",
                        str(home),
                        "--target",
                        str(target),
                        "--model",
                        "grok-oauth/grok-4.6",
                        "--effort",
                        "high",
                        "--task",
                        "find it",
                        "--run-id",
                        "s1",
                        "--no-start",
                    ]
                ),
                0,
            )
            runs = list((home / "runs").rglob("s1"))
            self.assertEqual(len(runs), 1)
            run_dir = runs[0]
            (run_dir / "trajectory").mkdir(exist_ok=True)
            (run_dir / "trajectory" / "session.json").write_text("{}\n", encoding="utf-8")
            (run_dir / "image.digest").write_text("sha256:abc\n", encoding="utf-8")
            catalog = root / "bench"
            subprocess.run(["git", "init", "-q", str(catalog)], check=True)
            readme = root / "README.md"
            readme.write_text("# vuln\n", encoding="utf-8")
            vuln = catalog / "acme" / "bug"
            self.assertEqual(
                main(
                    [
                        "save",
                        "--home",
                        str(home),
                        "--target",
                        str(target),
                        "--run-id",
                        "s1",
                        "--readme",
                        str(readme),
                        str(vuln),
                    ]
                ),
                0,
            )
            task = next((vuln / "tasks").iterdir())
            self.assertEqual((task / "image").read_text(encoding="utf-8"), "vulnharness-pi:0.85.1\n")
            self.assertEqual(json.loads((task / "models").read_text())["main"], {"id": "grok-oauth/grok-4.6", "effort": "high"})
            self.assertEqual((task / "prompt.md").read_text(encoding="utf-8"), "find it\n")
            saved = task / "runs" / "s1"
            self.assertTrue((saved / "trajectory.tar.gz").is_file())
            self.assertFalse((saved / "artifacts.tar.gz").exists())
            self.assertFalse((saved / "result").exists())
            self.assertIn("filter=lfs", (catalog / ".gitattributes").read_text(encoding="utf-8"))
            with self.assertRaises(SystemExit):
                main(
                    [
                        "save",
                        "--home",
                        str(home),
                        "--target",
                        str(target),
                        str(vuln),
                    ]
                )
