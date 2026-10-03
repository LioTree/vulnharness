import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cli import native
from cli.followup import FollowUpError, acquire_follow_up_lock, release_follow_up_lock, assert_followup_archive_consistent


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

    def test_native_ledger_counts_completed_human_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); trajectory=root/'trajectory'; trajectory.mkdir()
            (trajectory/'native-status.json').write_text(json.dumps({'interface':'native-tui','phase':'follow-up-finished','sessionId':'same','completed_turns':2}))
            row={'text':'SECOND','sessionId':'same','stopReason':'stop'}
            (trajectory/'human-followups.jsonl').write_text(json.dumps(row)+'\n')
            (trajectory/'native-turns.jsonl').write_text(json.dumps({**row,'text':'FIRST'})+'\n'+json.dumps(row)+'\n')
            assert_followup_archive_consistent(root)
            (trajectory/'human-followups.jsonl').write_text(json.dumps({**row,'sessionId':'other'})+'\n')
            with self.assertRaises(FollowUpError): assert_followup_archive_consistent(root)

    def test_native_inflight_or_lock_blocks_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); trajectory=root/'trajectory'; trajectory.mkdir()
            for phase in ('prompt-started','follow-up-started','waiting-for-user'):
                (trajectory/'native-status.json').write_text(json.dumps({'interface':'native-tui','phase':phase}))
                with self.assertRaises(FollowUpError): assert_followup_archive_consistent(root)
            (trajectory/'native-status.json').write_text(json.dumps({'interface':'native-tui','phase':'prompt-finished','sessionId':'same','completed_turns':1}))
            lock=acquire_follow_up_lock(root)
            try:
                with self.assertRaises(FollowUpError): assert_followup_archive_consistent(root)
            finally: release_follow_up_lock(lock)

    def test_historical_acp_ledger_remains_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'acp-status.json').write_text('{"phase":"prompt-finished"}')
            (root/'acp.jsonl').write_text('{"direction":"response","method":"session/prompt","result":{"stopReason":"end_turn"}}\n')
            assert_followup_archive_consistent(root)
