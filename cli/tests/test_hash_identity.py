import tempfile
import unittest
from pathlib import Path
from cli.condition import skill_records
from cli.experiment import SCHEMA, LEGACY_SCHEMA, condition_bodies_v2, condition_id_v2, models_document, ExperimentError
from cli.tests.git_fixture import commit_skill


class HashIdentityTest(unittest.TestCase):
    def files(self, mcp, schema=SCHEMA):
        return condition_bodies_v2(image="img:1", models=models_document("provider/model", "low", {}),
                                   prompt="task", skills="", mcp=mcp, schema=schema)

    def test_installation_receipt_is_not_identity(self):
        source = {"type": "git", "url": "https://example.invalid/mcp.git", "commit": "a" * 40, "entry": "main.py"}
        a = {"servers": [{"name": "mcp", "command": "python3", "source": source, "lock": None, "prepared_sha256": "a" * 64}]}
        b = {"servers": [{**a["servers"][0], "prepared_sha256": "b" * 64}]}
        self.assertEqual(self.files(a), self.files(b))
        self.assertNotIn("prepared_sha256", self.files(a)["mcp"])
        self.assertNotEqual(condition_id_v2(self.files(a)), condition_id_v2(self.files(a, LEGACY_SCHEMA)))
        self.assertNotEqual(self.files(a, LEGACY_SCHEMA), self.files(b, LEGACY_SCHEMA))

    def test_local_scripts_are_only_historical(self):
        mcp = {"servers": [{"name": "probe", "command": "python3", "content_sha256": "a" * 64}]}
        with self.assertRaises(ExperimentError):
            self.files(mcp)
        self.assertIn("content_sha256", self.files(mcp, LEGACY_SCHEMA)["mcp"])

    def test_dirty_and_unversioned_skills_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = root / "demo"
            skill.mkdir()
            (skill / "SKILL.md").write_text("# demo\n")
            with self.assertRaises(ValueError):
                skill_records(root, strict=True)
            commit_skill(root)
            text, digest = skill_records(root, strict=True)
            self.assertIn("file://", text)
            self.assertEqual(digest, "")
            (skill / "SKILL.md").write_text("# modified\n")
            with self.assertRaises(ValueError):
                skill_records(root, strict=True)

    def test_mcp_cache_is_scoped_to_actual_image_not_moving_tag(self):
        from cli.tests.test_experiment_file import sample_document
        from cli.mcp_sources import prepare_sources
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            document = sample_document(root)["mcp"]
            a = prepare_sources(document, root / "cache", "image:tag", image_id="sha256:first")
            b = prepare_sources(document, root / "cache", "image:tag", image_id="sha256:second")
            self.assertNotEqual(a["servers"][0]["_prepared_dir"], b["servers"][0]["_prepared_dir"])
            self.assertEqual(a["servers"][0]["prepared_sha256"], b["servers"][0]["prepared_sha256"])
