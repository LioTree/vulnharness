#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from cli.harness import parse_manifest
from cli.home import Home

_APPLY = Path(__file__).resolve().parents[2] / "base" / "apply_contract.py"
_spec = importlib.util.spec_from_file_location("apply_contract", _APPLY)
assert _spec and _spec.loader
apply_contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(apply_contract)


class HarnessContractTest(unittest.TestCase):
    def test_parse_manifest_rejects_paths(self) -> None:
        with self.assertRaises(ValueError):
            parse_manifest({"files": [{"name": "../auth.json", "path": "/root/auth.json"}], "effort": True})
        with self.assertRaises(ValueError):
            parse_manifest({"files": [{"name": "auth.json", "path": "auth.json"}], "effort": True})
        manifest = parse_manifest(
            {"id": "pi", "files": [{"name": "auth.json", "path": "/root/.pi/agent/auth.json"}], "effort": True}
        )
        self.assertEqual(manifest.requires, ("auth.json",))
        self.assertEqual(manifest.files[0].path, "/root/.pi/agent/auth.json")
        self.assertTrue(manifest.effort)
        with self.assertRaises(ValueError):
            parse_manifest({"files": [], "effort": False})

    def test_shipped_harness_files_parse(self) -> None:
        root = Path(__file__).resolve().parents[2] / "harnesses"
        for name in ("pi", "codex", "opencode"):
            data = json.loads((root / name / "harness.json").read_text(encoding="utf-8"))
            manifest = parse_manifest(data)
            self.assertEqual(manifest.id, name)
            self.assertEqual(manifest.contract, "v2")
            self.assertEqual(manifest.files, ())
            self.assertTrue(manifest.credentials)
            self.assertIsNotNone(manifest.acp)
            # OpenCode already reads the generic /root/.agents/skills volume;
            # the host's additional bind is the single skills link it needs.
            if name == "opencode":
                self.assertEqual(manifest.skills_container, "")
            else:
                self.assertTrue(manifest.skills_container)
            self.assertTrue(manifest.traces)

    def test_apply_contract_links_skills_and_traces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills = root / "skills"
            skills.mkdir()
            (skills / "SKILL.md").write_text("# x\n", encoding="utf-8")
            trajectory = root / "trajectory"
            dest_skills = root / "cli" / "skills"
            dest_skills.mkdir(parents=True)
            (dest_skills / "old.txt").write_text("keep\n", encoding="utf-8")
            sessions = root / "cli" / "sessions"
            apply_contract.apply_contract(
                {
                    "skills_container": str(dest_skills),
                    "traces": [{"name": "sessions", "path": str(sessions)}],
                },
                skills_mount=skills,
                trajectory=trajectory,
            )
            self.assertTrue(dest_skills.is_symlink())
            self.assertEqual(dest_skills.resolve(), skills.resolve())
            self.assertTrue((skills / "old.txt").is_file())
            self.assertTrue(sessions.is_symlink())
            self.assertEqual(sessions.resolve(), (trajectory / "sessions").resolve())

    def test_one_harness_is_the_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Home(Path(tmp))
            home.config_path.write_text(
                '{"harnesses": {"codex": "example/codex:1"}, "extra_hosts": [], "mounts": []}\n'
            )
            self.assertEqual(home.resolve_harness_name(None), "codex")
            with self.assertRaises(ValueError):
                home.resolve_harness_name("pi")

    def test_old_image_key_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Home(Path(tmp))
            home.config_path.write_text('{"image": "vulnharness-docker"}\n')
            with self.assertRaises(ValueError) as cm:
                home.load_config()
            self.assertIn("harnesses", str(cm.exception))

    def test_multiple_harnesses_need_a_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Home(Path(tmp))
            home.config_path.write_text(
                '{"harnesses": {"pi": "a:1", "codex": "b:1"}, "extra_hosts": [], "mounts": []}\n'
            )
            with self.assertRaises(ValueError):
                home.resolve_harness_name(None)
            self.assertEqual(home.resolve_harness_name("codex"), "codex")
            self.assertEqual(home.resolve_harness_name(None, previous="pi"), "pi")


if __name__ == "__main__":
    unittest.main()
