from __future__ import annotations

import hashlib
import json
import tempfile
import subprocess
import unittest
from pathlib import Path

from cli.experiment import CAPACITY_SCHEMA, SCHEMA, STRICT_SCHEMA, ExperimentError, canonical_json, condition_bodies_v2, condition_id_v2
from cli.experiment_file import CAPACITY_FILE_SCHEMA, FILE_SCHEMA, STRICT_FILE_SCHEMA, load_experiment_file
from cli.launch import stage_mcp, v2_files
from cli.mcp_sources import prepare_sources


def sample_document(root: Path) -> dict:
    (root / "prompt.md").write_text("Review the read-only target.\n", encoding="utf-8")
    (root / "skills-checkout").mkdir(exist_ok=True)
    repo = root / "mcp-repo"
    repo.mkdir()
    script = repo / "probe.py"
    script.write_text("# pinned probe\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "probe"], check=True)
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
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
                    "source": {"type": "git", "url": repo.as_uri(), "commit": commit, "entry": "probe.py"},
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
    def test_v1_has_no_capacity_and_rejects_it_on_either_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = sample_document(root)
            path = root / "experiment.json"
            write_document(path, data)
            loaded = load_experiment_file(path)
            self.assertEqual(loaded.condition_schema, SCHEMA)
            self.assertNotIn("capacity", loaded.models["main"])
            for slot in (data["models"]["main"], data["models"]["roles"]["subagent"]):
                slot["capacity"] = {"context_tokens": 100000}
                write_document(path, data)
                with self.assertRaisesRegex(ExperimentError, "unsupported keys: capacity"):
                    load_experiment_file(path)
                slot.pop("capacity")

    def test_v2_hashes_capacity_but_not_provider_or_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = sample_document(root)
            data["schema"] = CAPACITY_FILE_SCHEMA
            data["mcp"] = {"servers": []}
            slots = [data["models"]["main"], data["models"]["roles"]["subagent"]]
            for slot in slots:
                slot["capacity"] = {"context_tokens": 100000}
            path = root / "experiment.json"
            def compiled():
                write_document(path, data)
                loaded = load_experiment_file(path)
                self.assertEqual(loaded.schema, CAPACITY_FILE_SCHEMA)
                self.assertEqual(loaded.condition_schema, CAPACITY_SCHEMA)
                files, identity = v2_files(image=loaded.image, models=loaded.models,
                    prompt=loaded.prompt, skills="", mcp=loaded.mcp, schema=loaded.condition_schema)
                self.assertEqual(files["models"], canonical_json(loaded.models))
                self.assertEqual(files["schema"], CAPACITY_SCHEMA + "\n")
                self.assertEqual(json.loads(files["models"])["main"]["capacity"], slots[0]["capacity"])
                return files, identity
            original = compiled()
            data["providers"]["grok-oauth"]["base_url"] = "http://another.example/v1"
            data["environment"] = {"runtime": "another-runtime"}
            self.assertEqual(compiled(), original)
            for slot in slots:
                slot["capacity"]["context_tokens"] += 1
            changed = compiled()
            self.assertNotEqual(changed[1], original[1])
            slots[0]["capacity"]["max_output_tokens"] = 16000
            with self.assertRaisesRegex(ExperimentError, "output limits remain harness-native"):
                compiled()

    def test_v2_rejects_missing_invalid_and_conflicting_capacity(self):
        invalid = [None, {}, {"context_tokens": True}, {"context_tokens": False},
            {"context_tokens": 100.0}, {"context_tokens": 0}, {"context_tokens": -1},
            {"context_tokens": None}, {"context_tokens": "100"},
            {"context_tokens": 100, "max_output_tokens": 1},
            {"context_tokens": 100, "unknown": 1}]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = sample_document(root)
            data["schema"] = CAPACITY_FILE_SCHEMA
            slots = [data["models"]["main"], data["models"]["roles"]["subagent"]]
            path = root / "experiment.json"
            good = {"context_tokens": 100}
            for slot in slots:
                slot["capacity"] = dict(good)
            for slot in slots:
                slot.pop("capacity")
                write_document(path, data)
                with self.assertRaisesRegex(ExperimentError, "missing capacity"):
                    load_experiment_file(path)
                for capacity in invalid:
                    with self.subTest(capacity=capacity):
                        slot["capacity"] = capacity
                        write_document(path, data)
                        with self.assertRaisesRegex(ExperimentError, "capacity"):
                            load_experiment_file(path)
                slot["capacity"] = dict(good)
            slots[1]["effort"] = "high"
            slots[1]["capacity"]["context_tokens"] += 1
            write_document(path, data)
            with self.assertRaisesRegex(ExperimentError, "conflicting capacity"):
                load_experiment_file(path)
            slots[1]["capacity"] = dict(good)
            write_document(path, data)
            self.assertEqual(load_experiment_file(path).models["roles"]["subagent"]["capacity"], good)

    def test_loads_v2_inputs_and_resolves_all_relative_paths_from_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "inputs"
            root.mkdir()
            data = sample_document(root)
            path = root / "experiment.json"
            raw = write_document(path, data)

            loaded = load_experiment_file(path)
            self.assertEqual(loaded.path, path.resolve())
            self.assertEqual(loaded.raw, raw)
            self.assertEqual(loaded.prompt, "Review the read-only target.\n")
            self.assertEqual(loaded.prompt_path, (root / "prompt.md").resolve())
            self.assertEqual(loaded.skills, (str((root / "skills-checkout").resolve()),))
            server = loaded.mcp["servers"][0]
            self.assertEqual(server["source"], data["mcp"]["servers"][0]["source"])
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
            first_mcp = stage_mcp(prepare_sources(first.mcp, root / "cache", first.image), first_mcp_dir)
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
            second_mcp = stage_mcp(prepare_sources(second.mcp, root / "cache", second.image), root / "stage-b")
            second_files, second_condition = v2_files(
                image=second.image,
                models=second.models,
                prompt=second.prompt,
                skills="skills-checkout@abc123 skills\n",
                mcp=second_mcp,
            )
            self.assertNotEqual(first.raw, second.raw)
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
            data["mcp"]["servers"][0]["content_path"] = "probe.py"
            path = root / "experiment.json"
            write_document(path, data)
            with self.assertRaisesRegex(ExperimentError, "unsupported keys"):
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
                "only the single",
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

    def test_shipped_capacity_example_is_v2_and_compiles_to_v4(self):
        example = Path(__file__).resolve().parents[2] / "docs" / "examples" / "experiment-capacity.json"
        loaded = load_experiment_file(example)
        self.assertEqual(loaded.schema, CAPACITY_FILE_SCHEMA)
        self.assertEqual(loaded.condition_schema, CAPACITY_SCHEMA)
        self.assertEqual(loaded.models["main"]["capacity"], loaded.models["roles"]["subagent"]["capacity"])

    def test_shipped_strict_example_is_v3_and_compiles_to_v5(self) -> None:
        example = Path(__file__).resolve().parents[2] / "docs" / "examples" / "experiment-strict.json"
        loaded = load_experiment_file(example)
        self.assertEqual(loaded.schema, STRICT_FILE_SCHEMA)
        self.assertEqual(loaded.condition_schema, STRICT_SCHEMA)
        self.assertEqual(loaded.models["provider"]["upstream_base_url"], "https://api.example.com/v1")
        self.assertEqual(loaded.models["main"]["model"], "example-model")

    def test_shipped_example_is_valid_and_keeps_probe_pin(self) -> None:
        example = Path(__file__).resolve().parents[2] / "docs" / "examples" / "experiment.json"
        loaded = load_experiment_file(example)
        self.assertEqual(loaded.image, "example-codex-image:immutable-tag")
        self.assertEqual(
            loaded.mcp["servers"][0]["source"]["version"],
            "2025.8.21",
        )


if __name__ == "__main__":
    unittest.main()


def strict_document(root: Path) -> dict:
    (root / "prompt.md").write_text("Review the read-only target.\n", encoding="utf-8")
    return {
        "schema": STRICT_FILE_SCHEMA,
        "image": "vulnharness-codex:0.145.0-v5",
        "models": {
            "main": {"model": "example-model", "effort": "xhigh", "capacity": {"context_tokens": 128000}},
            "roles": {
                "subagent": {
                    "model": "example-model",
                    "effort": "xhigh",
                    "required": True,
                    "capacity": {"context_tokens": 128000},
                }
            },
        },
        "prompt_file": "prompt.md",
        "skills": [],
        "mcp": {"servers": []},
        "providers": {
            "grok-oauth": {
                "base_url": "http://grok-oauth:8317/v1",
                "wire": "responses",
                "upstream_base_url": "https://api.example.com/v1",
                "gateway": {"name": "grok-oauth", "version": "v8.0.12"},
            }
        },
    }


class StrictV5ExperimentFileTest(unittest.TestCase):
    def compiled(self, root: Path, data: dict):
        path = root / "experiment.json"
        write_document(path, data)
        loaded = load_experiment_file(path)
        files = condition_bodies_v2(
            image=loaded.image, models=loaded.models, prompt=loaded.prompt,
            skills="", mcp=loaded.mcp, schema=loaded.condition_schema,
        )
        return loaded, files, condition_id_v2(files)

    def test_alias_dial_and_gateway_are_not_condition_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = strict_document(root)
            original, files, identity = self.compiled(root, data)
            self.assertEqual(original.condition_schema, STRICT_SCHEMA)
            self.assertNotIn("grok-oauth", files["models"])
            self.assertIn("https://api.example.com/v1", files["models"])
            data["providers"]["grok-oauth"]["base_url"] = "http://other-gateway:9000/v1"
            data["providers"]["grok-oauth"]["gateway"]["version"] = "v9"
            data["providers"] = {"renamed-route": data["providers"].pop("grok-oauth")}
            _, _, changed = self.compiled(root, data)
            self.assertEqual(identity, changed)
            data["providers"]["renamed-route"]["upstream_base_url"] = "https://api.deepseek.com/v1"
            _, _, changed = self.compiled(root, data)
            self.assertNotEqual(identity, changed)

    def test_v5_requires_public_https_upstream_and_exactly_one_provider(self):
        invalid = (
            "http://api.x.ai/v1",
            "https://localhost/v1",
            "https://gateway/v1",
            "https://127.0.0.1/v1",
            "https://api.x.ai/v1?token=x",
            "https://api.x.ai/v1#fragment",
            "https://127.0.0.1./v1",
            "https://127.1/v1",
            "https://0x7f.0.0.1/v1",
            "https://0177.0.0.1/v1",
            "https://foo.home.arpa/v1",
            "https://foo.lan/v1",
            "https://a..example.com/v1",
            "https://-bad.example.com/v1",
            "https://api.x.ai:0/v1",
            "https://@api.x.ai/v1",
            "https://api.x.ai/v1?",
            "https://api.x.ai/v1#",
        )
        for upstream in invalid:
            with self.subTest(upstream=upstream), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                data = strict_document(root)
                data["providers"]["grok-oauth"]["upstream_base_url"] = upstream
                with self.assertRaisesRegex(ExperimentError, "upstream_base_url"):
                    self.compiled(root, data)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = strict_document(root)
            data["providers"]["second"] = dict(data["providers"]["grok-oauth"])
            with self.assertRaisesRegex(ExperimentError, "exactly one provider"):
                self.compiled(root, data)

    def test_v5_accepts_chat_completions_wire(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = strict_document(root)
            data["providers"]["grok-oauth"]["wire"] = "chat_completions"
            loaded, files, _ = self.compiled(root, data)
            self.assertEqual(loaded.models["provider"]["wire"], "chat_completions")
            self.assertIn('"wire":"chat_completions"', files["models"])
            with self.assertRaisesRegex(ExperimentError, "unsupported"):
                data["providers"]["grok-oauth"]["wire"] = "grpc"
                self.compiled(root, data)

    def test_v5_derive_accepts_chat_completions(self):
        from cli.experiment import derive_v5_models
        models = {
            "provider": {"upstream_base_url": "https://api.example.com/v1", "wire": "chat_completions"},
            "main": {"model": "example-model", "effort": "low", "capacity": {"context_tokens": 128000}},
            "roles": {},
        }
        derived = derive_v5_models(models, model="example-model", effort="high", role_specs=None)
        self.assertEqual(derived["provider"], models["provider"])
        self.assertEqual(derived["main"]["effort"], "high")
        self.assertEqual(derived["main"]["capacity"], {"context_tokens": 128000})

    def test_v5_requires_gateway_when_dial_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = strict_document(root)
            del data["providers"]["grok-oauth"]["gateway"]
            with self.assertRaisesRegex(ExperimentError, "gateway is required"):
                self.compiled(root, data)
            data["providers"]["grok-oauth"]["base_url"] = "https://api.example.com/v1"
            loaded, _, _ = self.compiled(root, data)
            self.assertEqual(loaded.providers["grok-oauth"]["upstream_base_url"], "https://api.example.com/v1")
            self.assertNotIn("gateway", loaded.providers["grok-oauth"])

    def test_v5_upstream_normalization_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = strict_document(root)
            data["providers"]["grok-oauth"]["upstream_base_url"] = "https://API.X.AI:443/v1//"
            loaded, files, _ = self.compiled(root, data)
            self.assertEqual(loaded.models["provider"]["upstream_base_url"], "https://api.x.ai/v1")
            self.assertIn("https://api.x.ai/v1", files["models"])
            with self.assertRaisesRegex(ExperimentError, "dot segments"):
                data["providers"]["grok-oauth"]["upstream_base_url"] = "https://api.x.ai/v1/../v2"
                self.compiled(root, data)

    def test_v5_model_names_can_contain_slash_and_colon(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = strict_document(root)
            data["models"]["main"]["model"] = "openrouter/deepseek:v3"
            data["models"]["roles"]["subagent"]["model"] = "openrouter/deepseek:v3"
            loaded, files, _ = self.compiled(root, data)
            self.assertEqual(loaded.models["main"]["model"], "openrouter/deepseek:v3")
            self.assertIn("openrouter/deepseek:v3", files["models"])
