import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.experiment import ExperimentError, pin_mcp
from cli.mcp_sources import prepare_sources, source_spec, tree_digest, validate_lock
from cli.launch import resolve_mcp, stage_mcp, staged_mcp_matches


class McpSourcesTest(unittest.TestCase):
    def test_git_full_commit_is_fetchable_and_staged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "server.py").write_text("print('fixture')\n")
            subprocess.run(["git", "-C", str(repo), "add", "server.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
            commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            document = {"servers": [{"name": "example", "command": "python3", "source": {"type": "git", "url": repo.as_uri(), "commit": commit, "entry": "server.py"}}]}
            prepared = prepare_sources(document, root / "cache", "fixture-image")
            with patch('cli.launch.shutil.copytree', side_effect=AssertionError('pin resolution must not materialize a tree')):
                resolved = resolve_mcp(prepared)
            import shutil
            with patch('cli.launch.shutil.copytree', wraps=shutil.copytree) as copying:
                pinned = stage_mcp(prepared, root / "stage")
                # copytree recurses; only the root install tree is materialized once.
                self.assertEqual(sum(str(call.args[0]) == prepared['servers'][0]['_prepared_dir'] for call in copying.call_args_list), 1)
            self.assertEqual(pinned, resolved)
            self.assertEqual(pinned["servers"][0]["source"]["commit"], commit)
            self.assertNotIn("_prepared_dir", json.dumps(pinned))
            self.assertTrue(staged_mcp_matches(root / "stage", pinned))
            with patch("cli.mcp_sources._run", side_effect=AssertionError("must reuse frozen cache")):
                self.assertEqual(prepare_sources(document, root / "cache", "fixture-image"), prepared)

    def test_nested_receipt_changes_digest_and_stage_refuses_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "server.py").write_text("print('fixture')\n")
            (repo / "receipt.json").write_text('{"not":"the root receipt"}\n')
            subprocess.run(["git", "-C", str(repo), "add", "server.py", "receipt.json"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
            commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            source = {"type": "git", "url": repo.as_uri(), "commit": commit, "entry": "server.py"}
            prepared = prepare_sources({"servers": [{"name": "example", "command": "python3", "source": source}]}, root / "cache", "fixture-image")
            cache_dir = Path(prepared["servers"][0]["_prepared_dir"])
            before = tree_digest(cache_dir)
            root_receipt = (cache_dir / "receipt.json").read_text()
            (cache_dir / "receipt.json").write_text('{"prepared_sha256":"ignored"}\n')
            self.assertEqual(tree_digest(cache_dir), before)
            (cache_dir / "receipt.json").write_text(root_receipt)
            (cache_dir / "repo" / "receipt.json").write_text('{"tampered":true}\n')
            self.assertNotEqual(tree_digest(cache_dir), before)
            with self.assertRaisesRegex(ExperimentError, "modified"):
                stage_mcp(prepared, root / "stage")
            self.assertFalse((root / "stage" / "example").exists())
            import shutil
            shutil.rmtree(root / "cache")
            rebuilt = prepare_sources({
                "servers": [{
                    "name": "example",
                    "command": "python3",
                    "source": source,
                    "lock": prepared["servers"][0]["lock"],
                    "prepared_sha256": prepared["servers"][0]["prepared_sha256"],
                }]
            }, root / "fresh", "fixture-image")
            self.assertEqual(rebuilt["servers"][0]["prepared_sha256"], prepared["servers"][0]["prepared_sha256"])
            self.assertIsNone(rebuilt["servers"][0]["lock"])
            pinned = stage_mcp(rebuilt, root / "stage")
            self.assertTrue(staged_mcp_matches(root / "stage", pinned))
            (root / "stage" / "example" / "repo" / "receipt.json").write_text('{"tampered":true}\n')
            self.assertFalse(staged_mcp_matches(root / "stage", pinned))

    def test_npm_requires_exact_version_and_integrities(self):
        source = {"type": "npm", "registry": "https://registry.npmjs.org", "package": "@example/tools", "version": "1.2.3", "bin": "tools"}
        self.assertEqual(source_spec(source), source)
        for version in ("latest", "^1.2.3", "1"):
            with self.assertRaises(ExperimentError):
                source_spec({**source, "version": version})
        with self.assertRaises(ExperimentError):
            validate_lock({"lockfileVersion": 3, "packages": {"node_modules/example": {"version": "1.2.3"}}})

    def test_saved_lock_rebuilds_and_tamper_or_missing_source_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "server.py").write_text("print('fixture')\n")
            subprocess.run(["git", "-C", str(repo), "add", "server.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
            commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            source = {"type": "git", "url": repo.as_uri(), "commit": commit, "entry": "server.py"}
            document = {"servers": [{"name": "example", "command": "python3", "source": source}]}
            prepared = prepare_sources(document, root / "cache", "fixture-image")
            saved = {
                "servers": [{
                    "name": "example",
                    "command": "python3",
                    "source": source,
                    "lock": prepared["servers"][0]["lock"],
                    "prepared_sha256": prepared["servers"][0]["prepared_sha256"],
                }]
            }
            cache_dir = Path(prepared["servers"][0]["_prepared_dir"])
            (cache_dir / "repo" / "server.py").write_text("print('tampered')\n")
            with self.assertRaisesRegex(ExperimentError, "cache was modified"):
                prepare_sources(saved, root / "cache", "fixture-image")
            shutil_cache = root / "fresh"
            import shutil
            shutil.rmtree(root / "cache")
            rebuilt = prepare_sources(saved, shutil_cache, "fixture-image")
            self.assertEqual(rebuilt["servers"][0]["prepared_sha256"], saved["servers"][0]["prepared_sha256"])
            self.assertEqual(pin_mcp(rebuilt)["servers"][0]["source"], source)
            missing = {"servers": [{"name": "example", "command": "python3", "source": {**source, "entry": "missing.py"}}]}
            with self.assertRaisesRegex(ExperimentError, "missing"):
                prepare_sources(missing, root / "missing-cache", "fixture-image")

    def test_repeat_reuses_saved_lock_instead_of_resolving_again(self):
        from cli.mcp_sources import reuse_saved_locks
        source = {"type": "npm", "registry": "https://registry.npmjs.org", "package": "example", "version": "1.2.3", "bin": "example"}
        lock = {"lockfileVersion": 3, "packages": {"": {"dependencies": {"example": "1.2.3"}}}}
        previous = {"mcp": {"servers": [{"name": "example", "source": source, "lock": lock, "prepared_sha256": "a" * 64}]}}
        reused = reuse_saved_locks({"servers": [{"name": "example", "source": source}]}, previous)
        self.assertEqual(reused["servers"][0]["lock"], lock)
        self.assertEqual(reused["servers"][0]["prepared_sha256"], "a" * 64)
        changed = reuse_saved_locks({"servers": [{"name": "example", "source": {**source, "version": "9.9.9"}}]}, previous)
        self.assertNotIn("lock", changed["servers"][0])

    def test_dependency_lock_changes_mcp_factor(self):
        source = {"type": "npm", "registry": "https://registry.npmjs.org", "package": "example", "version": "1.2.3", "bin": "example"}
        lock = {"lockfileVersion": 3, "packages": {"": {"dependencies": {"example": "1.2.3"}}}}
        one = pin_mcp({"servers": [{"name": "example", "source": source, "lock": lock}]})
        two = pin_mcp({"servers": [{"name": "example", "source": source, "lock": {**lock, "name": "changed"}}]})
        self.assertNotEqual(one, two)
