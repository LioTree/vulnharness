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
