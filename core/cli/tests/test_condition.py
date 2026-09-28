#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cli.condition import condition_bodies, condition_id, skill_records


class ConditionTest(unittest.TestCase):
    def test_hash_ignores_effort_spelling_only_when_text_matches(self) -> None:
        a = condition_bodies(image="vulnharness-pi:0.85.1", model="grok", effort="high", prompt="find it\n", skills="")
        b = condition_bodies(image="vulnharness-pi:0.85.1", model="grok", effort="xhigh", prompt="find it\n", skills="")
        self.assertNotEqual(condition_id(a), condition_id(b))
        self.assertEqual(len(condition_id(a)), 12)
        self.assertEqual(a["model"], "grok\nhigh\n")

    def test_dirty_skill_stays_on_the_same_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "demo"
            skill.mkdir()
            (skill / "SKILL.md").write_text("# demo\n", encoding="utf-8")
            lines, digest = skill_records(root)
            self.assertEqual(lines, "demo\n")
            self.assertIn("demo ", digest)
            self.assertNotIn("@", lines)
