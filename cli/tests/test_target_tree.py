from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from cli import target_tree


class TargetTreeTest(unittest.TestCase):
    def test_digest_is_stable_across_mtime_and_ownership_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            (root / "a.txt").write_text("hello\n")
            (root / "bin").write_text("#!/bin/sh\n")
            (root / "bin").chmod(0o755)
            (root / "empty").mkdir()
            (root / "link").symlink_to("a.txt")
            first = target_tree.scan(root)
            os.utime(root / "a.txt", (1, 1))
            second = target_tree.scan(root)
            self.assertEqual(first.digest, second.digest)
            self.assertEqual(first.files, 2)
            self.assertEqual(first.directories, 2)
            self.assertEqual(first.symlinks, 1)

    def test_content_mode_and_link_changes_change_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            (root / "a.txt").write_text("hello\n")
            original = target_tree.digest(root)
            (root / "a.txt").write_text("hello!\n")
            self.assertNotEqual(original, target_tree.digest(root))
            (root / "a.txt").write_text("hello\n")
            (root / "a.txt").chmod(0o755)
            self.assertNotEqual(original, target_tree.digest(root))
            (root / "a.txt").chmod(0o644)
            (root / "link").symlink_to("a.txt")
            self.assertNotEqual(original, target_tree.digest(root))

    def test_rejects_absolute_and_escaping_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            (root / "absolute").symlink_to("/etc/passwd")
            with self.assertRaises(target_tree.TargetTreeError):
                target_tree.scan(root)
            (root / "absolute").unlink()
            (root / "escape").symlink_to("../outside")
            with self.assertRaises(target_tree.TargetTreeError):
                target_tree.scan(root)

    def test_rejects_special_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            fifo = root / "pipe"
            os.mkfifo(fifo)
            with self.assertRaises(target_tree.TargetTreeError):
                target_tree.scan(root)

    def test_component_order_escape_and_safe_root_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            (root / "d").mkdir(parents=True)
            (root / "long").mkdir()
            (root / "long/nested").symlink_to("../d")
            (root / "escape").symlink_to("long/nested/../../outside")
            with self.assertRaises(target_tree.TargetTreeError):
                target_tree.scan(root)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            (root / "local").symlink_to(".")
            self.assertTrue(target_tree.digest(root))

    def test_symlink_cycle_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            (root / "a").symlink_to("b")
            (root / "b").symlink_to("a")
            with self.assertRaises(target_tree.TargetTreeError):
                target_tree.scan(root)



if __name__ == "__main__":
    unittest.main()
