from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from cli.target_store import TargetStore, TargetStoreError


class TargetStoreTest(unittest.TestCase):
    def test_import_is_immutable_and_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            (source / "app.py").write_text("print('x')\n")
            (source / "AGENTS.md").write_text("source rules\n")
            store = TargetStore(root / "store")
            first = store.import_dir(source)
            self.assertTrue((first.tree / "app.py").is_file())
            (source / "app.py").write_text("changed\n")
            self.assertEqual((first.tree / "app.py").read_text(), "print('x')\n")
            reuse = root / "reuse"
            shutil.copytree(first.tree, reuse, symlinks=True)
            second = store.import_dir(reuse)
            self.assertEqual(second.digest, first.digest)
            self.assertEqual(store.verify(first.digest).digest, first.digest)

    def test_agents_are_a_single_content_addressed_blob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agents = root / "AGENTS.md"
            agents.write_text("task rules\n")
            store = TargetStore(root / "store")
            first, first_path = store.agents_blob(agents)
            second, second_path = store.agents_blob(agents)
            self.assertEqual(first, second)
            self.assertEqual(first_path, second_path)
            self.assertEqual(first_path.read_text(), "task rules\n")
            agents.write_text("changed\n")
            third, _ = store.agents_blob(agents)
            self.assertNotEqual(first, third)
            self.assertEqual(first_path.read_text(), "task rules\n")

    def test_empty_agents_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agents = root / "AGENTS.md"
            agents.write_text("\n")
            store = TargetStore(root / "store")
            with self.assertRaises(TargetStoreError):
                store.agents_blob(agents)

    def test_fetch_writes_only_staging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            (source / "keep.txt").write_text("keep\n")
            script = root / "fetch.sh"
            script.write_text("printf 'new\\n' > generated.txt\n")
            store = TargetStore(root / "store")
            obj = store.prepare_fetch(script, source=str(source))
            self.assertTrue((obj.tree / "generated.txt").is_file())
            self.assertFalse((source / "generated.txt").exists())
            self.assertEqual((source / "keep.txt").read_text(), "keep\n")

    def test_external_hardlink_is_materialized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            (source / "file").write_text("original\n")
            script = root / "fetch.sh"
            script.write_text(f'ln "{source / "file"}" file\n')
            store = TargetStore(root / "store")
            obj = store.prepare_fetch(script, source=str(source))
            (source / "file").write_text("changed\n")
            self.assertEqual((obj.tree / "file").read_text(), "original\n")

    def test_store_inside_source_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            (source / "file").write_text("x\n")
            with self.assertRaises(TargetStoreError):
                TargetStore(source / "store").import_dir(source)

    def test_manifest_summary_is_bound_to_the_verified_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            (source / "file").write_text("x\n")
            store = TargetStore(root / "store")
            obj = store.import_dir(source)
            manifest = obj.object_dir / "manifest.json"
            data = json.loads(manifest.read_text())
            data["files"] = 999
            manifest.write_text(json.dumps(data))
            with self.assertRaises(TargetStoreError):
                store.verify(obj.digest)


if __name__ == "__main__":
    unittest.main()
