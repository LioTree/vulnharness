from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from cli.experiment import ExperimentError, condition_id_v2
from cli.experiment_file import FILE_SCHEMA, load_experiment_file
from cli.up_v2 import stage_mcp, v2_files


def sample_document(root: Path) -> dict:
    (root / "prompt.md").write_text("Review the read-only target.\n", encoding="utf-8")
    (root / "skills-checkout").mkdir(exist_ok=True)
    script = root / "probe.py"
    script.write_text("# pinned probe\n", encoding="utf-8")
    return {
        "schema": FILE_SCHEMA,
        "image": "vulnharness-codex:0.145.0-v2",
        "models": {
            "main": {"id": "grok-oauth/grok-4.6", "effort": "low"},
            "roles": {
                "subagent": {
                    "id": "grok-oauth/grok-4.6",
                    "effort": "low",
                    "required": True,
                }
            },
        },
        "prompt_file": "prompt.md",
        "skills": ["skills-checkout"],
        "mcp": {
            "servers": [
                {
                    "name": "probe",
                    "command": "python3",
                    "content_path": "probe.py",
                    "content_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
                    "env": [
                        {
                            "name": "VULNHARNESS_MCP_LOG",
                            "value": "/var/lib/vulnharness/trajectory/mcp-probe.jsonl",
                        }
                    ],
                    "tools": [
                        {
                            "name": "vulnharness_probe",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "nonce": {
                                        "type": "string",
                                        "description": "Caller-supplied nonce",
                                    }
                                },
                            },
                        }
                    ],
                }
            ]
        },
        "providers": {
            "grok-oauth": {
                "base_url": "http://grok-oauth:8317/v1",
                "wire": "responses",
            }
        },
    }


def write_document(path: Path, data: dict) -> bytes:
    raw = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


class ExperimentFileTest(unittest.TestCase):
    def test_loads_v2_inputs_and_resolves_all_relative_paths_from_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "inputs"
            root.mkdir()
            data = sample_document(root)
            path = root / "experiment.json"
            raw = write_document(path, data)

            loaded = load_experiment_file(path)
            self.assertEqual(loaded.path, path.resolve())
            self.assertEqual(loaded.sha256, hashlib.sha256(raw).hexdigest())
            self.assertEqual(loaded.prompt, "Review the read-only target.\n")
            self.assertEqual(loaded.prompt_path, (root / "prompt.md").resolve())
            self.assertEqual(loaded.skills, (str((root / "skills-checkout").resolve()),))
            server = loaded.mcp["servers"][0]
            self.assertEqual(server["content_path"], str((root / "probe.py").resolve()))
            self.assertEqual(server["content_sha256"], data["mcp"]["servers"][0]["content_sha256"])
            self.assertEqual(loaded.models["roles"]["subagent"]["required"], True)
            self.assertEqual(loaded.providers["grok-oauth"]["wire"], "responses")

    def test_provider_endpoint_is_provenance_not_a_v2_condition_factor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = sample_document(root)
            path = root / "experiment.json"
            write_document(path, data)
            first = load_experiment_file(path)
            first_mcp_dir = root / "stage-a"
            first_mcp = stage_mcp(first.mcp, first_mcp_dir)
            first_files, first_condition = v2_files(
                image=first.image,
                models=first.models,
                prompt=first.prompt,
                skills="skills-checkout@abc123 skills\n",
                mcp=first_mcp,
            )

            data["providers"]["grok-oauth"]["base_url"] = "https://other-gateway.example/v1"
            write_document(path, data)
            second = load_experiment_file(path)
            second_mcp = stage_mcp(second.mcp, root / "stage-b")
            second_files, second_condition = v2_files(
                image=second.image,
                models=second.models,
                prompt=second.prompt,
                skills="skills-checkout@abc123 skills\n",
                mcp=second_mcp,
            )
            self.assertNotEqual(first.sha256, second.sha256)
            self.assertNotEqual(
                first.providers["grok-oauth"]["base_url"],
                second.providers["grok-oauth"]["base_url"],
            )
            self.assertEqual(first_condition, second_condition)
            self.assertEqual(first_files, second_files)

    def test_mcp_bytes_must_match_the_declared_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = sample_document(root)
            (root / "probe.py").write_text("# changed\n", encoding="utf-8")
            path = root / "experiment.json"
            write_document(path, data)
            with self.assertRaisesRegex(ExperimentError, "does not match"):
                load_experiment_file(path)

    def test_rejects_agents_credentials_unknown_keys_and_cli_style_overlays(self) -> None:
        for key, message in (
            ("agents", "portable agent behavior is not defined"),
            ("credentials", "credentials are not accepted"),
            ("model", "unsupported keys"),
        ):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                data = sample_document(root)
                data[key] = {"anything": "must fail closed"}
                path = root / "experiment.json"
                write_document(path, data)
                with self.assertRaisesRegex(ExperimentError, message):
                    load_experiment_file(path)

    def test_rejects_secret_bearing_or_unsupported_provider_transport(self) -> None:
        for update, message in (
            ({"base_url": "https://name:secret@gateway.example/v1", "wire": "responses"}, "without credentials"),
            ({"base_url": "https://gateway.example/v1?token=secret", "wire": "responses"}, "without credentials"),
            ({"base_url": "https://gateway.example/v1", "wire": "chat-completions"}, "expected 'responses'"),
            ({"base_url": "https://gateway.example/v1", "wire": "responses", "api_key": "secret"}, "unsupported keys"),
        ):
            with self.subTest(update=update), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                data = sample_document(root)
                data["providers"]["grok-oauth"] = update
                path = root / "experiment.json"
                write_document(path, data)
                with self.assertRaisesRegex(ExperimentError, message):
                    load_experiment_file(path)

    def test_rejects_duplicate_keys_and_nonstandard_json_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = sample_document(root)
            path = root / "experiment.json"
            raw = json.dumps(data)
            path.write_text(raw.replace("{", '{"schema":"shadow",', 1), encoding="utf-8")
            with self.assertRaisesRegex(ExperimentError, "duplicate JSON key: schema"):
                load_experiment_file(path)

            path.write_text(raw.replace('"low"', "NaN", 1), encoding="utf-8")
            with self.assertRaisesRegex(ExperimentError, "non-standard JSON numeric"):
                load_experiment_file(path)

    def test_rejects_multiple_or_cross_provider_child_roles(self) -> None:
        for roles, message in (
            (
                {
                    "subagent": {
                        "id": "grok-oauth/grok-4.7",
                        "effort": "high",
                        "required": True,
                    },
                    "reviewer": {
                        "id": "grok-oauth/grok-4.6",
                        "effort": "low",
                        "required": True,
                    },
                },
                "only the single V2",
            ),
            (
                {
                    "subagent": {
                        "id": "other/model",
                        "effort": "high",
                        "required": True,
                    }
                },
                "main and child roles to use one provider",
            ),
        ):
            with self.subTest(roles=roles), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                data = sample_document(root)
                data["models"]["roles"] = roles
                if "other" in json.dumps(roles):
                    data["providers"]["other"] = {
                        "base_url": "http://other.example/v1",
                        "wire": "responses",
                    }
                path = root / "experiment.json"
                write_document(path, data)
                with self.assertRaisesRegex(ExperimentError, message):
                    load_experiment_file(path)

    def test_shipped_example_is_valid_and_keeps_probe_pin(self) -> None:
        example = Path(__file__).resolve().parents[2] / "docs" / "examples" / "experiment-file-v1.json"
        loaded = load_experiment_file(example)
        self.assertEqual(loaded.image, "vulnharness-codex:0.145.0-acp1.1.9-r2")
        self.assertEqual(
            loaded.mcp["servers"][0]["content_sha256"],
            "6b7ab2c9148e264ed2b206ad5ac350c30c1bac6bd7692d105a62e4fa472df620",
        )


if __name__ == "__main__":
    unittest.main()
