#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.compose_gen import write_compose
from cli.harness import CredentialSpec, HarnessFile, HarnessManifest
from cli.home import Home
from cli.tests.current_cli import main, NATIVE
from cli.run_store import (
    display_name,
    iter_runs,
    project_name,
    record_run,
    resolve_run_ref,
    target_id,
)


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


class HomeRunsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._manifest = patch("cli.main.read_manifest", return_value=PI_MANIFEST)
        self._manifest.start()
        self.addCleanup(self._manifest.stop)
    def test_target_id_stable_and_renames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kirki"
            path.mkdir()
            first = target_id(path)
            self.assertTrue(first.startswith("kirki-"))
            self.assertEqual(target_id(path), first)
            self.assertEqual(target_id(path, name="kirki-606"), "kirki-606")
            self.assertEqual(project_name("kirki", "20260919T010203Z"), "vh-kirki-20260919T010203Z")
            self.assertEqual(display_name(path), "kirki")

    def test_compose_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plugin"
            target.mkdir()
            (target / "readme.txt").write_text("x")
            home = Home(home_root)
            write_profile(home_root)
            skills = Path(tmp) / "skills"
            skills.mkdir()
            ref = resolve_run_ref(home, target=target, run_id="r1", fresh=True)
            self.assertTrue(ref.project.startswith("vh-plugin-r1-"))
            self.assertEqual(ref.run_dir, home.runs_root / ref.target_id / "r1")
            write_compose(
                home,
                ref,
                image="fixture-harness:test",
                profile=home.profile_dir("pi"),
                skill_checkouts=[skills],
                files=PI_MANIFEST.files,
                task="{{hunt:logic}}",
            )
            text = ref.compose_file.read_text()
            doc=json.loads(text)
            service=doc['services']['vulnharness']
            self.assertEqual(doc['name'],ref.project)
            self.assertEqual(service['container_name'],ref.project)
            self.assertNotIn("grok-oauth:172.20.0.1", text)
            targets={volume['target'] for volume in service['volumes']}
            self.assertTrue({'/workspace/target','/workspace/artifacts','/var/lib/vulnharness/trajectory','/root/.agents/skills/skills','/run/vulnharness/secrets','/run/vulnharness/prompt.md'} <= targets)
            self.assertIn("{{hunt:logic}}", (ref.engine_dir / "prompt.md").read_text())
            self.assertNotIn("TASK=", text)
            self.assertNotIn("VULNHARNESS_PI_", text)
            self.assertNotIn("target: /root/.pi/agent/models.json", text)
            self.assertNotIn("target: /root/.pi/agent/auth.json", text)
            self.assertNotIn("/workspace/wordpress", text)
            record_run(home, ref)
            again = resolve_run_ref(home, target=target, continue_last=True)
            self.assertEqual(again.run_id, "r1")
            self.assertEqual(again.project, ref.project)

    def test_up_writes_config_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "acf"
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
                    "t1",
                    "--task",
                    "Find a vulnerability",
                    "--no-start",
                ]
            )
            self.assertEqual(rc, 0)
            cfg_path = home_root / "config.json"
            self.assertTrue(cfg_path.is_file())
            data = json.loads(cfg_path.read_text())
            self.assertEqual(data["harnesses"]["pi"], "fixture-harness:test")
            self.assertEqual(data["mounts"], [])
            self.assertNotIn("skills", data)
            self.assertNotIn("image", data)
            cfg_path.write_text(
                '{"harnesses": {"pi": "custom:1"}, "runtime": "sysbox-runc", "extra_hosts": [], "mounts": []}\n'
            )
            self.assertEqual(
                main(
                    [
                        "up",
                        "--home",
                        str(home_root),
                        "--target",
                        str(target),
                        "--no-start",
                    ]
                ),
                0,
            )
            self.assertEqual(json.loads(cfg_path.read_text())["harnesses"]["pi"], "custom:1")
            self.assertTrue((home_root / "engine").is_dir())
            texts = [p.read_text() for p in (home_root / "engine").glob("*/docker-compose.yaml")]
            services = [json.loads(text)['services']['vulnharness'] for text in texts]
            binding = json.loads((home_root / "runs" / "plug-63c9d9f7" / "target.json").read_text()) if (home_root / "runs" / "plug-63c9d9f7" / "target.json").is_file() else None
            self.assertTrue(any(service['image']=='custom:1' for service in services))
            self.assertTrue(any(str(volume['source']).startswith(str(home_root / "targets")) for service in services for volume in service['volumes']))
            self.assertNotIn("docker-compose.yaml", list(p.name for p in target.iterdir()))

    def test_profile_uses_image_id_not_short_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            home_root.mkdir()
            (home_root / "config.json").write_text(
                json.dumps(
                    {
                        "runtime": "sysbox-runc",
                        "extra_hosts": [],
                        "harnesses": {"cx": "vulnharness-pi:0.85.1"},
                        "mounts": [],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit) as cm:
                main(
                    [
                        "up",
                        "--home",
                        str(home_root),
                        "--target",
                        str(target),
                        "--harness",
                        "cx",
                        "--no-start",
                    ]
                )
            text = str(cm.exception)
            self.assertIn(str(home_root / "profiles" / "pi"), text)
            self.assertNotIn(str(home_root / "profiles" / "cx"), text)

    def test_up_without_pi_files_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            (home_root / "config.json").parent.mkdir()
            (home_root / "config.json").write_text('{"runtime":"sysbox-runc","extra_hosts":[],"harnesses":{"pi":"fixture-harness:test"},"mounts":[]}\n')
            with self.assertRaises(SystemExit) as cm:
                main(["up", "--home", str(home_root), "--target", str(target), "--no-start"])
            self.assertIn("missing", str(cm.exception))
            self.assertIn("auth.json", str(cm.exception))

    def test_status_is_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "empty"
            target.mkdir()
            rc = main(["status", "--home", str(home_root), "--target", str(target)])
            self.assertEqual(rc, 0)
            self.assertFalse((home_root / "config.json").exists())

    def test_extra_mount_ro_rw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            wp = Path(tmp) / "wordpress"
            scratch = Path(tmp) / "scratch"
            target.mkdir()
            wp.mkdir()
            scratch.mkdir()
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
                    "--no-start",
                    "--mount",
                    f"{wp}:/workspace/wordpress",
                    "--mount",
                    f"{scratch}:/workspace/scratch:rw",
                ]
            )
            self.assertEqual(rc, 0)
            compose = next((home_root / "engine").iterdir()) / "docker-compose.yaml"
            mounts = {volume['target']:volume for volume in json.loads(compose.read_text())['services']['vulnharness']['volumes']}
            self.assertTrue(mounts['/workspace/wordpress']['read_only'])
            self.assertFalse(mounts['/workspace/scratch']['read_only'])

    def test_run_id_resumes_existing_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_profile(home_root)
            args = ["--home", str(home_root), "--target", str(target), "--no-start"]
            self.assertEqual(main(["up", *args, "--run-id", "keep"]), 0)
            self.assertEqual(main(["up", *args, "--fresh", "--run-id", "other"]), 0)
            self.assertEqual(main(["up", *args, "--run-id", "keep"]), 0)
            run_ids = sorted(p.name for p in (home_root / "runs").glob("*/tasks/*/runs/*") if p.is_dir())
            self.assertEqual(run_ids, ["keep", "other"])
            index = Home(home_root).load_index()
            tid = next(iter(index["targets"]))
            self.assertEqual(index["targets"][tid]["last_run_id"], "keep")
            self.assertIn("keep", index["runs"][tid])
            self.assertIn("other", index["runs"][tid])

    def test_task_does_not_open_new_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_profile(home_root)
            args = ["--home", str(home_root), "--target", str(target), "--no-start"]
            self.assertEqual(main(["up", *args, "--run-id", "a", "-t", "Find a vulnerability"]), 0)
            self.assertEqual(main(["up", *args, "-t", "Find a vulnerability"]), 0)
            run_ids = sorted(p.name for p in (home_root / "runs").glob("*/tasks/*/runs/*") if p.is_dir())
            self.assertEqual(run_ids, ["a"])
            self.assertEqual(main(["up", *args, "-t", "another prompt"]), 0)
            run_ids = sorted(p.name for p in (home_root / "runs").glob("*/tasks/*/runs/*") if p.is_dir())
            self.assertEqual(len(run_ids), 2)
            self.assertIn("a", run_ids)

    def test_run_id_is_per_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            a = Path(tmp) / "plug-a"
            b = Path(tmp) / "plug-b"
            a.mkdir()
            b.mkdir()
            write_profile(home_root)
            self.assertEqual(
                main(["up", "--home", str(home_root), "--target", str(a), "--run-id", "keep", "--no-start"]),
                0,
            )
            self.assertEqual(
                main(["up", "--home", str(home_root), "--target", str(b), "--run-id", "keep", "--no-start"]),
                0,
            )
            index = Home(home_root).load_index()
            self.assertEqual(len(index["runs"]), 2)
            for tid, bucket in index["runs"].items():
                self.assertIn("keep", bucket)
                self.assertEqual(bucket["keep"]["target_id"], tid)

    def test_status_shows_not_running(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            write_profile(home_root)
            self.assertEqual(
                main(["up", "--home", str(home_root), "--target", str(target), "--run-id", "s1", "--no-start"]),
                0,
            )
            from io import StringIO
            import sys

            buf = StringIO()
            old = sys.stdout
            sys.stdout = buf
            try:
                rc = main(["status", "--home", str(home_root), "--target", str(target)])
            finally:
                sys.stdout = old
            self.assertEqual(rc, 0)
            self.assertIn("(not running)", buf.getvalue())

    def test_ls_lists_runs_for_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            a = Path(tmp) / "plug-a"
            b = Path(tmp) / "plug-b"
            a.mkdir()
            b.mkdir()
            write_profile(home_root)
            self.assertEqual(
                main(["up", "--home", str(home_root), "--target", str(a), "--run-id", "one", "--no-start"]),
                0,
            )
            self.assertEqual(
                main(["up", "--home", str(home_root), "--target", str(a), "--fresh", "--run-id", "two", "--no-start"]),
                0,
            )
            self.assertEqual(
                main(["up", "--home", str(home_root), "--target", str(b), "--run-id", "other", "--no-start"]),
                0,
            )
            from io import StringIO
            import sys

            buf = StringIO()
            old = sys.stdout
            sys.stdout = buf
            try:
                rc = main(["ls", "--home", str(home_root), "--target", str(a)])
            finally:
                sys.stdout = old
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("one", out)
            self.assertIn("two", out)
            self.assertNotIn("other", out)
            ids = [rec["run_id"] for rec in iter_runs(Home(home_root), target_id(a))]
            self.assertEqual(set(ids), {"one", "two"})

    def test_up_writes_skills_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home_root = Path(tmp) / "home"
            target = Path(tmp) / "plug"
            target.mkdir()
            skill = Path(tmp) / "skills" / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("# demo\n")
            from cli.tests.git_fixture import commit_skill
            commit_skill(skill.parent)
            write_profile(home_root)
            (home_root / "config.json").write_text(
                json.dumps(
                    {
                        "runtime": "sysbox-runc",
                        "extra_hosts": [],
                        "harnesses": {"pi": "vulnharness-pi:0.85.1"},
                        "mounts": [],
                        "skills": [str(skill.parent)],
                    }
                )
                + "\n"
            )
            self.assertEqual(
                main(["up", "--home", str(home_root), "--target", str(target), "--run-id", "lock1", "--no-start"]),
                0,
            )
            lock = next((home_root / "runs").glob("**/lock1/skills.lock.json"))
            data = json.loads(lock.read_text())
            ids = {item["id"] for item in data["skills"]}
            self.assertIn("runtime/demo", ids)


if __name__ == "__main__":
    unittest.main()


class RunIdentityTest(unittest.TestCase):
    def test_fresh_run_ids_and_projects_are_unique(self):
        from cli.run_store import new_run_id, project_name

        ids = {new_run_id() for _ in range(50)}
        self.assertEqual(len(ids), 50)
        projects = {project_name("same-target", run_id) for run_id in ids}
        self.assertEqual(len(projects), 50)
