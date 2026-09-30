import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.credentials import AUTH_SCHEMA, CredentialError, migrate_auth, provider_secret, stage_auth, validate_auth
from cli.adapters.compile import compile_for


class UnifiedAuthTest(unittest.TestCase):
    def document(self):
        return {"schema": AUTH_SCHEMA, "providers": {"grok-oauth": {"type": "api_key", "key": "fixture-key"}}}

    def test_all_compilers_use_same_input(self):
        experiment = {"models": {"main": {"id": "grok-oauth/grok-4.6", "effort": "low"}, "roles": {}}, "providers": {"grok-oauth": {"base_url": "http://localhost/v1", "wire": "responses"}}, "mcp": {"servers": []}}
        for harness in ("pi", "codex", "opencode"):
            with self.subTest(harness=harness), patch("cli.adapters.codex_catalog.catalog_text", return_value='{"models": []}\n'):
                compiled = compile_for(harness, experiment, self.document())
                self.assertIn("fixture-key", json.dumps(compiled))

    def test_stage_only_requested_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth = self.document()
            auth["providers"]["other"] = {"type": "api_key", "key": "other-secret"}
            path = root / "auth.json"
            path.write_text(json.dumps(auth))
            dest = stage_auth(path, {"grok-oauth"}, root / "stage")
            self.assertNotIn("other-secret", (dest / "auth.json").read_text())
            self.assertEqual((dest / "auth.json").stat().st_mode & 0o777, 0o600)
            with self.assertRaises(CredentialError):
                stage_auth(path, {"missing"}, root / "missing")

    def test_no_provider_fallback(self):
        with self.assertRaises(CredentialError):
            provider_secret(self.document(), "another.key")

    def test_oauth_rejected_without_echoing_secret(self):
        auth = self.document()
        auth["providers"]["grok-oauth"] = {"type": "oauth", "key": "secret-marker"}
        with self.assertRaises(CredentialError) as caught:
            validate_auth(auth)
        self.assertNotIn("secret-marker", str(caught.exception))

    def test_migration_is_non_destructive_and_conflicts_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("pi", "codex"):
                path = root / "profiles" / name / "auth.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"grok-oauth": {"key": "same"}}))
            result = migrate_auth(root, {"grok-oauth"})
            self.assertEqual(provider_secret(json.loads(result.read_text()), "grok-oauth.key"), "same")
            old = root / "profiles" / "pi" / "auth.json"
            self.assertTrue(old.exists())
            old.write_text(json.dumps({"grok-oauth": {"key": "different"}}))
            before = result.read_bytes()
            with self.assertRaises(CredentialError):
                migrate_auth(root, {"grok-oauth"})
            self.assertEqual(before, result.read_bytes())
