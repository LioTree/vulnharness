"""Compose documents use a real serializer and literal interpolation inputs."""
import json
import tempfile
import unittest
from pathlib import Path

from cli.compose_gen import ExtraMount, render_compose
from cli.home import Home
from cli.run_store import RunRef


class ComposeSerializationTest(unittest.TestCase):
    def test_paths_and_values_roundtrip_without_yaml_scalar_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            target=root/'line\nbreak # ${NAME}'; target.mkdir()
            ref=RunRef(target,'fixture','fixture','r1',root/'run',root/'engine','vh-fixture-r1')
            body=render_compose(Home(root/'home'),ref,image='fixture:1',profile=root/'profile',
                model='true',effort='null',config={'runtime':'sysbox-runc','extra_hosts':['grok-oauth:172.20.0.1']},
                mounts=[ExtraMount(target,'/workspace/evidence # draft ${NAME}',True)])
            doc=json.loads(body)
            service=doc['services']['vulnharness']
            self.assertEqual(service['environment']['VULNHARNESS_MODEL'],'true')
            self.assertEqual(service['environment']['VULNHARNESS_EFFORT'],'null')
            self.assertEqual(service['extra_hosts'],['grok-oauth:172.20.0.1'])
            mounts={item['target']:item for item in service['volumes']}
            self.assertEqual(mounts['/workspace/target']['source'],str(target).replace('$','$$'))
            self.assertTrue(mounts['/workspace/target']['read_only'])
            self.assertFalse(mounts['/workspace/target']['bind']['create_host_path'])
            self.assertIn('/workspace/evidence # draft $${NAME}',mounts)
            self.assertFalse(mounts['/workspace/artifacts']['read_only'])
            self.assertTrue(mounts['/workspace/artifacts']['bind']['create_host_path'])


class MountReservationTest(unittest.TestCase):
    def test_target_ancestors_descendants_and_agents_are_reserved(self):
        from cli.compose_gen import assert_mount_allowed

        for path in (
            "/workspace",
            "/workspace/target",
            "/workspace/target/subdir",
            "/workspace/AGENTS.md",
            "/workspace/../workspace/target",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                assert_mount_allowed(path)
        assert_mount_allowed("/workspace/notes")
        assert_mount_allowed("/opt/elsewhere")

    def test_store_parent_and_noncanonical_destinations_are_rejected(self):
        import tempfile
        from pathlib import Path
        from cli.compose_gen import ExtraMount, assert_mount_allowed
        from cli.home import Home
        from cli.run_store import RunRef
        from cli.compose_gen import render_compose

        for path in ("/", "//workspace/target", "//workspace/AGENTS.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                assert_mount_allowed(path)
        with tempfile.TemporaryDirectory() as tmp:
            home = Home(Path(tmp) / "home")
            ref = RunRef(
                target=Path(tmp) / "target",
                target_id="t",
                name="t",
                run_id="r",
                run_dir=Path(tmp) / "run",
                engine_dir=Path(tmp) / "engine",
                project="vh-t-r",
            )
            with self.assertRaises(ValueError):
                render_compose(
                    home, ref, image="img:1", profile=home.profile_dir("pi"),
                    mounts=[ExtraMount(home.root, "/opt/host", read_only=False)],
                    config={"runtime": "runc", "extra_hosts": [], "mounts": []},
                )
