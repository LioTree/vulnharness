from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ADAPTER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ADAPTER))

from model import ModelConfigError, resolve_codex_model  # noqa: E402


class CodexModelAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "config.toml"
        self.config.write_text('model_provider = "grok-oauth"\n', encoding="utf-8")

    def test_provider_model_is_checked_then_translated_for_codex(self) -> None:
        self.assertEqual(resolve_codex_model("grok-oauth/grok-4.6", self.config), "grok-4.6")

    def test_provider_mismatch_is_rejected(self) -> None:
        with self.assertRaisesRegex(ModelConfigError, "does not match"):
            resolve_codex_model("other/grok-4.6", self.config)

    def test_bare_model_is_rejected_instead_of_silently_mislabelled(self) -> None:
        with self.assertRaisesRegex(ModelConfigError, "provider/model"):
            resolve_codex_model("grok-4.6", self.config)

    def test_model_suffix_is_preserved_without_shell_evaluation(self) -> None:
        self.assertEqual(
            resolve_codex_model("grok-oauth/vendor/grok-4.6", self.config),
            "vendor/grok-4.6",
        )


if __name__ == "__main__":
    unittest.main()
