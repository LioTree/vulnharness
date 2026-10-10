import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cli import native


class NativeHostTest(unittest.TestCase):
    def test_runtime_commands_are_image_owned(self):
        ref=SimpleNamespace(project='container',run_dir=Path('/unused'))
        manifest=SimpleNamespace(native=SimpleNamespace(command=('vendor-entry',)))
        with patch('cli.native.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='{"phase":"prompt-started"}',stderr='')) as run:
            result=native.send(ref,manifest,'FIRST')
        self.assertEqual(result['phase'],'prompt-started')
        self.assertEqual(run.call_args.args[0],['docker','exec','-i','container','vendor-entry','send'])
        self.assertEqual(run.call_args.kwargs['input'],'FIRST')

    def test_stale_boot_status_cannot_pass_readiness(self):
        ref=SimpleNamespace(run_dir=Path('/unused'))
        with patch('cli.native.status',return_value={'phase':'ready','token':'old'}),patch('cli.native.time.sleep'),patch('cli.native.time.monotonic',side_effect=[0,0,2]):
            with self.assertRaises(SystemExit): native.wait_ready(ref,timeout=1,previous_token='old')

    def test_follow_up_is_not_a_cli_command(self):
        from cli.main import build_parser
        with self.assertRaises(SystemExit):
            build_parser().parse_args(['follow-up', '--text-file', 'later.txt'])
