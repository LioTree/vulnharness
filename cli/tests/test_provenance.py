from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cli.harness import HarnessFile
from cli.provenance import package_version, profile_summary, source_provenance


class ProvenanceTest(unittest.TestCase):
    def test_profile_summary_redacts_credentials_and_only_emits_allowlisted_model_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            (profile / "auth.json").write_text('{"access_token":"do-not-leak"}\n')
            (profile / "models.json").write_text(
                json.dumps(
                    {
                        "providers": {
                            "local-provider": {
                                "apiKey": "also-do-not-leak",
                                "models": {"example/model": {"name": "Example"}},
                            }
                        },
                        "unexpected": "do-not-leak-either",
                    }
                )
            )
            summary = profile_summary(
                profile,
                [
                    HarnessFile("auth.json", "/unused/auth.json"),
                    HarnessFile("models.json", "/unused/models.json"),
                ],
            )
            serialized = json.dumps(summary)
            self.assertNotIn("do-not-leak", serialized)
            self.assertEqual(summary["files"]["auth.json"], {"present": True, "redacted": True})
            self.assertEqual(
                summary["files"]["models.json"]["settings"]["providers_models"],
                {"local-provider": ["example/model"]},
            )

    def test_source_version_is_reported_without_a_source_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text('{"name":"example","version":"1.2.3"}\n')
            self.assertEqual(package_version(root), "1.2.3")
            source = source_provenance(root)
            self.assertEqual(source["version"], "1.2.3")
            self.assertNotIn("sha256", source)


if __name__ == "__main__":
    unittest.main()
