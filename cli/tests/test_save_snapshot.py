import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import save
from cli.condition import condition_id, FILE_ORDER, read_condition
from cli.run_store import RunRef


class SaveSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        target = self.root / 'target'
        target.mkdir()
        run = self.root / 'run'
        (run / 'trajectory').mkdir(parents=True)
        (run / 'trajectory' / 'trace.jsonl').write_text('original\n')
        self.ref = RunRef(target, 'target', 'target', 'r1', run, self.root / 'engine', 'vh-test-r1')
        self.files = {name: f'{name}\r\n'.encode() for name in FILE_ORDER}
        self.condition = self.root / condition_id(self.files)
        self.condition.mkdir()
        for name, body in self.files.items():
            (self.condition / name).write_bytes(body)
        self.readme = self.root / 'README.md'
        self.readme.write_text('# case\n')
        self.catalog = self.root / 'catalog'
        self.paused = False
        self.calls = []

    def docker(self, *args):
        self.calls.append(args)
        if args[0] == 'container': return 'container-id'
        if args[0] == 'inspect': return json.dumps({'Running': True, 'Paused': self.paused})
        if args[0] == 'pause': self.paused = True
        if args[0] == 'unpause': self.paused = False
        if args[0] == 'cp':
            name = 'trajectory' if '/trajectory/' in args[1] else 'artifacts'
            save.shutil.copytree(self.ref.run_dir / name, Path(args[2]), dirs_exist_ok=True)
        return ''

    def perform(self):
        with patch.object(save, 'docker', side_effect=self.docker):
            return save.save_catalog(self.ref, self.catalog, readme=self.readme, condition_dir=self.condition)

    def test_snapshot_copies_while_paused_and_compresses_after_restore(self):
        copy = save.shutil.copytree
        pack = save.pack_tree
        def copying(*args, **kwargs):
            self.assertTrue(self.paused)
            return copy(*args, **kwargs)
        def packing(*args, **kwargs):
            self.assertFalse(self.paused)
            # The live trajectory changing after restore cannot enter the archive.
            (self.ref.run_dir / 'trajectory' / 'trace.jsonl').write_text('new live turn\n')
            return pack(*args, **kwargs)
        with patch.object(save.shutil, 'copytree', side_effect=copying), patch.object(save, 'pack_tree', side_effect=packing):
            result = self.perform()
        with save.tarfile.open(result / 'trajectory.tar.gz') as archive:
            self.assertEqual(archive.extractfile('trace.jsonl').read(), b'original\n')
        self.assertFalse(self.paused)
        for name, body in self.files.items():
            self.assertEqual((result.parent.parent / name).read_bytes(), body)
        self.assertEqual(condition_id(read_condition(result.parent.parent)), self.condition.name)

    def test_copy_failure_restores_and_allows_retry(self):
        with patch.object(save.shutil, 'copytree', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'): self.perform()
        self.assertFalse(self.paused)
        self.assertEqual(self.calls[-1], ('unpause', 'container-id'))
        self.assertFalse((self.catalog / 'tasks' / self.condition.name / 'runs' / 'r1').exists())
        self.assertTrue(self.perform().is_dir())

    def test_pack_failure_never_publishes_or_leaves_staging(self):
        with patch.object(save, 'pack_tree', side_effect=OSError('compression failed')):
            with self.assertRaisesRegex(OSError, 'compression failed'): self.perform()
        runs = self.catalog / 'tasks' / self.condition.name / 'runs'
        self.assertEqual(list(runs.iterdir()), [])
        self.assertFalse(self.paused)
        self.assertTrue(self.perform().is_dir())

    def test_does_not_take_over_existing_pause(self):
        self.paused = True
        with self.assertRaisesRegex(SystemExit, 'already paused'): self.perform()
        self.assertTrue(self.paused)
        self.assertFalse(any(args[0] in {'pause', 'unpause'} for args in self.calls))

    def test_restore_failure_is_reported_and_not_published(self):
        original = self.docker
        def failed_restore(*args):
            if args[0] == 'unpause': raise SystemExit('restore failed')
            return original(*args)
        with patch.object(save, 'docker', side_effect=failed_restore):
            with self.assertRaisesRegex(SystemExit, 'restore failed'):
                save.save_catalog(self.ref, self.catalog, readme=self.readme, condition_dir=self.condition)
        self.assertFalse((self.catalog / 'tasks' / self.condition.name / 'runs' / 'r1').exists())

    def test_stopped_container_copies_without_pause(self):
        def driver(*args):
            if args[0] == 'inspect': return json.dumps({'Running': False, 'Paused': False})
            return self.docker(*args)
        with patch.object(save, 'docker', side_effect=driver):
            result=save.save_catalog(self.ref,self.catalog,readme=self.readme,condition_dir=self.condition)
        self.assertTrue((result/'trajectory.tar.gz').is_file())
        self.assertTrue(any(args[0]=='cp' for args in self.calls))
        self.assertFalse(any(args[0] in {'pause','unpause'} for args in self.calls))

    def test_observer_checkpoint_rejects_unprocessed_events(self):
        root = self.ref.run_dir / 'trajectory'
        (root / 'native-events.jsonl').write_text('{}\n')
        (root / 'native-status.json').write_text(json.dumps({'observer_files': {'native-events.jsonl': 0}}))
        with self.assertRaisesRegex(save.FollowUpError, 'not caught up'):
            save.assert_observer_caught_up(self.ref.run_dir, running=True)
        (root / 'native-status.json').write_text(json.dumps({'observer_files': {'native-events.jsonl': 3}}))
        save.assert_observer_caught_up(self.ref.run_dir, running=True)

    def test_live_legacy_checkpoint_is_not_silently_trusted(self):
        path = self.ref.run_dir / 'trajectory' / 'native-status.json'
        path.write_text('{}')
        with self.assertRaisesRegex(save.FollowUpError, 'lacks an observer checkpoint'):
            save.assert_observer_caught_up(self.ref.run_dir, running=True)
        save.assert_observer_caught_up(self.ref.run_dir, running=False)

    def test_observer_checkpoint_cannot_escape_run(self):
        path = self.ref.run_dir / 'trajectory' / 'native-status.json'
        path.write_text(json.dumps({'observer_files': {'../../README.md': 7}}))
        with self.assertRaises(save.FollowUpError):
            save.assert_observer_caught_up(self.ref.run_dir, running=True)
