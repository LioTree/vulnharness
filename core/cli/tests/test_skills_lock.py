#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cli.skills_lock import dir_digest, discover_skills, write_skills_lock


class SkillsLockTest(unittest.TestCase):
    def test_discover_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            skill = root / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("# demo\n")
            (skill / "skill.json").write_text(
                json.dumps({"id": "runtime/demo", "version": "1.2.3", "status": "stable"}) + "\n"
            )
            found = discover_skills(root, kind="runtime")
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["id"], "runtime/demo")
            self.assertEqual(found[0]["version"], "1.2.3")
            self.assertEqual(found[0]["digest"], dir_digest(skill))
            lock = write_skills_lock(Path(tmp) / "skills.lock.json", found)
            data = json.loads(lock.read_text())
            self.assertEqual(data["skills"][0]["path"], "demo")


if __name__ == "__main__":
    unittest.main()
