#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cli.harness import parse_manifest
from cli.home import Home

from cli.tests.current_cli import NATIVE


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

    def test_native_contract_parses_without_behavior_mounts(self) -> None:
        for name in ("pi", "codex", "opencode"):
            data = {'id':name,'contract':'v3','effort':True,'credentials':[{'name':'auth.json'}], 'auth_schema':'vulnharness.auth/v1', 'native':{'command':list(NATIVE.command),'attach':list(NATIVE.attach),'attach_write':list(NATIVE.attach_write)}}
            manifest = parse_manifest(data)
            self.assertEqual(manifest.id, name)
            self.assertEqual(manifest.contract, "v3")
            self.assertEqual(manifest.files, ())
            self.assertTrue(manifest.credentials)
            self.assertIsNone(manifest.acp)
            self.assertEqual(manifest.native, NATIVE)

    def test_native_contract_rejects_acp_and_unsafe_commands(self):
        manifest={'id':'other','contract':'v3','credentials':[{'name':'auth.json'}],'native':{'command':['python3'],'attach':['tmux'],'attach_write':['tmux']}}
        with self.assertRaises(ValueError): parse_manifest({**manifest,'acp':{'command':['old-acp']}})
        with self.assertRaises(ValueError): parse_manifest({**manifest,'native':{'command':['bad\ncommand'],'attach':['tmux'],'attach_write':['tmux']}})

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
