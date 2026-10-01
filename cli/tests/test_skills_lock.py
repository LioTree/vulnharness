#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cli.home import Home, is_tool_agents_skills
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


class SkillCheckoutTest(unittest.TestCase):
    def test_local_path_is_mounted_in_place_and_host_skills_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Home(Path(tmp) / "vh")
            checkout = Path(tmp) / "vulnharness-skills"
            (checkout / "logic-skills").mkdir(parents=True)
            host_only = Path(tmp) / "tool" / ".agents" / "skills" / "hunt-babysit"
            host_only.mkdir(parents=True)
            self.assertTrue(is_tool_agents_skills(host_only))
            found = home.ensure_skill_checkouts({"skills": [str(checkout)]}, clone_root=Path(tmp) / "clones")
            self.assertEqual(found, [checkout.resolve()])
            with self.assertRaises(SystemExit):
                home.ensure_skill_checkouts({"skills": [str(host_only.parent)]})
            with self.assertRaises(ValueError):
                home.skill_sources({"skills": str(checkout)})

    def test_existing_clone_is_not_pulled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            remote = Path(tmp) / "remote.git"
            work = Path(tmp) / "work"
            clones = Path(tmp) / "clones"
            import subprocess

            subprocess.run(["git", "init", "--bare", "-b", "master", str(remote)], check=True, capture_output=True)
            work.mkdir()
            subprocess_git(work, "init")
            subprocess_git(work, "config", "user.email", "t@example.com")
            subprocess_git(work, "config", "user.name", "t")
            (work / "SKILL.md").write_text("# a\n")
            subprocess_git(work, "add", "SKILL.md")
            subprocess_git(work, "commit", "-m", "a")
            subprocess_git(work, "remote", "add", "origin", str(remote))
            subprocess_git(work, "push", "origin", "HEAD:refs/heads/master")
            home = Home(Path(tmp) / "vh")
            url = remote.as_uri()
            first = home.ensure_skill_checkouts({"skills": [url]}, clone_root=clones)
            head = subprocess_git(first[0], "rev-parse", "HEAD")
            (work / "SKILL.md").write_text("# b\n")
            subprocess_git(work, "commit", "-am", "b")
            subprocess_git(work, "push", "origin", "HEAD:refs/heads/master")
            again = home.ensure_skill_checkouts({"skills": [url]}, clone_root=clones)
            self.assertEqual(again, first)
            self.assertEqual(subprocess_git(again[0], "rev-parse", "HEAD"), head)


def subprocess_git(cwd: Path, *args: str) -> str:
    import subprocess

    proc = subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)
    return proc.stdout.strip()


if __name__ == "__main__":
    unittest.main()
