from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from cli.experiment import condition_id_v2
from cli.harness import CredentialSpec, HarnessManifest
from cli.tests.current_cli import NATIVE
from cli.main import main, reject_experiment_file_overrides


V2_MANIFEST = HarnessManifest(
    id="codex",
    files=(),
    effort=True,
    version="0.145.0",
    contract="v3",
    credentials=(CredentialSpec("auth.json"),),
    native=NATIVE,
    auth_schema="vulnharness.auth/v1",
    mcp_recording="relay-v1",
)


def create_fixture(root: Path) -> tuple[Path, Path, Path, Path]:
    home = root / "home"
    home.mkdir()
    target = root / "target"
    target.mkdir()
    config_dir = root / "input"
    config_dir.mkdir()
    prompt = config_dir / "prompt.md"
    prompt.write_text("Say what you observe.\n", encoding="utf-8")
    config_file = config_dir / "experiment.json"
    document = {
        "schema": "vulnharness.experiment-file/v1",
        "image": "test-codex:0.145.0-v2",
        "models": {"main": {"id": "grok-oauth/grok-4.6", "effort": "low"}},
        "prompt_file": "prompt.md",
        "skills": [],
        "mcp": {"servers": []},
        "providers": {
            "grok-oauth": {
                "base_url": "http://grok-oauth:8317/v1",
                "wire": "responses",
            }
        },
    }
    write_input(config_file, document)
    config = {
        "runtime": "runc",
        "extra_hosts": [],
        "harnesses": {"codex": "test-codex:0.145.0-v2"},
        "mounts": [],
        "skills": ["/this/global-skill-list-must-not-be-read"],
    }
    (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
    profile = home / "profiles" / "codex"
    profile.mkdir(parents=True)
    (profile / "auth.json").write_text("{}\n", encoding="utf-8")
    (home / "auth.json").write_text(json.dumps({"schema": "vulnharness.auth/v1", "providers": {"grok-oauth": {"type": "api_key", "key": "fixture-key"}}}))
    fetch = root / "fetch.sh"
    fetch.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        "printf 'fetched\\n' >> \"$FETCH_CALLS\"\n"
        "printf 'from-fetch\\n' > source.txt\n",
        encoding="utf-8",
    )
    return home, target, config_file, fetch


def write_input(path: Path, document: dict) -> bytes:
    raw = (json.dumps(document, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


class ExperimentFileCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self._env_patch = patch.dict("os.environ", {"FETCH_CALLS": "/tmp/vulnharness-fetch-placeholder"})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
        docker = patch('cli.save.docker', return_value='')
        docker.start()
        self.addCleanup(docker.stop)

    def run_up(self, home: Path, target: Path, config: Path, *extra: str) -> int:
        with (
            patch("cli.main.read_manifest", return_value=V2_MANIFEST),
            patch("cli.main.image_digest", return_value="sha256:unit-test"),
            patch("cli.main.run_container_names", return_value=[]),
            patch("cli.main.load_home_providers", side_effect=AssertionError("global providers must be ignored")),
        ):
            return main(
                [
                    "up",
                    "--home",
                    str(home),
                    "--target",
                    str(target),
                    "--experiment-file",
                    str(config),
                    "--no-start",
                    *extra,
                ]
            )

    def test_target_snapshot_and_task_agents_are_bound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, target, config, _ = create_fixture(root)
            (target / "app.py").write_text("print('one')\n")
            agents = root / "AGENTS.md"
            agents.write_text("# Task contract\nOnly source under target is data.\n")
            self.assertEqual(
                self.run_up(home, target, config, "--run-id", "snap", "--agents", str(agents)),
                0,
            )
            buckets = json.loads((home / "index.json").read_text())["runs"].values()
            record = next(item for bucket in buckets for item in bucket.values() if item["run_id"] == "snap")
            run_dir = Path(record["run_dir"])
            binding = json.loads((run_dir / "target.json").read_text())
            provenance = json.loads((run_dir / "provenance.json").read_text())
            self.assertEqual(provenance["target"]["digest"], binding["digest"])
            self.assertEqual(provenance["agents"]["sha256"], __import__("hashlib").sha256(agents.read_bytes()).hexdigest())
            compose = json.loads((Path(record["engine_dir"]) / "docker-compose.yaml").read_text())
            volumes = compose["services"]["vulnharness"]["volumes"]
            target_mount = next(item for item in volumes if item["target"] == "/workspace/target")
            agents_mount = next(item for item in volumes if item["target"] == "/workspace/AGENTS.md")
            self.assertTrue(target_mount["source"].startswith(str(home / "targets")))
            self.assertTrue(agents_mount["source"].startswith(str(home / "targets" / "agents")))
            (target / "app.py").write_text("print('two')\n")
            self.assertEqual((Path(binding["tree"]) / "app.py").read_text(), "print('one')\n")
            self.assertEqual(
                self.run_up(
                    home, target, config, "--new", "--run-id", "reuse",
                    "--target-object", binding["digest"], "--agents", str(agents),
                ),
                0,
            )
            buckets = json.loads((home / "index.json").read_text())["runs"].values()
            reused = next(item for bucket in buckets for item in bucket.values() if item["run_id"] == "reuse")
            reused_binding = json.loads((Path(reused["run_dir"]) / "target.json").read_text())
            self.assertEqual(reused_binding["digest"], binding["digest"])

    def test_missing_target_receipt_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, target, config, _ = create_fixture(root)
            (target / "app.py").write_text("print('one')\n")
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            buckets = json.loads((home / "index.json").read_text())["runs"].values()
            run_dir = Path(next(item for bucket in buckets for item in bucket.values() if item["run_id"] == "one")["run_dir"])
            (run_dir / "target.json").unlink()
            with self.assertRaisesRegex(SystemExit, "target.json is missing"):
                self.run_up(home, target, config, "--run-id", "one")

    def test_existing_run_cannot_acquire_a_first_agents_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, target, config, _ = create_fixture(root)
            (target / "app.py").write_text("print('one')\n")
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            agents = root / "AGENTS.md"
            agents.write_text("# Task contract\n")
            with self.assertRaisesRegex(SystemExit, "without a task AGENTS.md"):
                self.run_up(home, target, config, "--run-id", "one", "--agents", str(agents))

    def test_explicit_run_ids_are_distinct_across_conditions(self) -> None:
        from cli.home import Home
        from cli.run_store import resolve_run_ref

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target"
            target.mkdir()
            home = Home(root / "home")
            first = resolve_run_ref(home, target=target, run_id="same", fresh=True, condition_id="a" * 12)
            second = resolve_run_ref(home, target=target, run_id="same", fresh=True, condition_id="b" * 12)
            self.assertNotEqual(first.project, second.project)
            self.assertNotEqual(first.engine_dir, second.engine_dir)

    def test_source_version_comes_from_the_mounted_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, target, config, fetch = create_fixture(root)
            (target / "package.json").write_text('{"name":"caller","version":"caller-9"}\n')
            fetch.write_text('#!/bin/sh\nprintf \'{"name":"snapshot","version":"snapshot-1"}\\n\' > package.json\n')
            self.assertEqual(self.run_up(home, target, config, "--fetch", str(fetch), "--run-id", "meta"), 0)
            buckets = json.loads((home / "index.json").read_text())["runs"].values()
            record = next(item for bucket in buckets for item in bucket.values() if item["run_id"] == "meta")
            provenance = json.loads((Path(record["run_dir"]) / "provenance.json").read_text())
            self.assertEqual(provenance["source"]["version"], "snapshot-1")

    def test_factor_flags_cannot_override_experiment_file(self) -> None:
        for attr, value in (
            ("model", "grok-oauth/grok-4.6"),
            ("effort", "low"),
            ("role", ["subagent=grok-oauth/grok-4.7:high"]),
            ("prompt_file", "prompt.md"),
            ("task", "different prompt"),
            ("mcp_file", "mcp.json"),
            ("harness", "codex"),
        ):
            with self.subTest(option=attr), self.assertRaisesRegex(SystemExit, "authoritative"):
                reject_experiment_file_overrides(type("Args", (), {attr: value})())

    def test_fetch_prepare_save_and_new_preserve_provider_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, target, config, fetch = create_fixture(root)
            fetch_calls = root / "fetch-calls.log"
            with patch.dict("os.environ", {"FETCH_CALLS": str(fetch_calls)}):
                self.assertEqual(
                    self.run_up(home, target, config, "--fetch", str(fetch), "--run-id", "first"),
                    0,
                )
                self.assertEqual(fetch_calls.read_text(encoding="utf-8"), "fetched\n")
                self.assertFalse((target / "source.txt").exists())
                self.assertFalse((target / "experiment.json").exists())

                index = json.loads((home / "index.json").read_text(encoding="utf-8"))
                records = [record for bucket in index["runs"].values() for record in bucket.values()]
                first = next(record for record in records if record.get("run_id") == "first")
                run_dir = Path(first["run_dir"])
                engine_dir = Path(first["engine_dir"])
                self.assertEqual((run_dir / "fetch.sh").read_bytes(), fetch.read_bytes())
                self.assertFalse((engine_dir / "experiment-file.json").exists())
                self.assertFalse((engine_dir / "credential-writeback.json").exists())
                self.assertEqual(json.loads((engine_dir / "experiment.json").read_text())["prompt"], "Say what you observe.\n")
                first_provenance = json.loads((run_dir / "provenance.json").read_text())
                binding = json.loads((run_dir / "target.json").read_text())
                self.assertTrue((Path(binding["tree"]) / "source.txt").is_file())
                self.assertEqual(first_provenance["target"]["digest"], binding["digest"])
                original_provenance_bytes = (run_dir / "provenance.json").read_bytes()
                self.assertTrue(first_provenance["fetch_used"])
                self.assertEqual(first_provenance["provider_transport"]["grok-oauth"]["base_url"], "http://grok-oauth:8317/v1")
                self.assertEqual(
                    first_provenance["experiment_input"]["path"],
                    str(config.resolve()),
                )
                self.assertNotIn("secret", json.dumps(first_provenance).lower())
                task_dir = run_dir.parent.parent
                original_condition = {path.name: path.read_bytes() for path in task_dir.iterdir() if path.is_file()}
                self.assertEqual(condition_id_v2({name: data.decode() for name, data in original_condition.items()}), first["condition"])
                self.assertFalse((home / "runs" / first["target_id"] / "project.json").exists())

                readme = root / "README.md"
                readme.write_text("# Local test case\n", encoding="utf-8")
                catalog = root / "catalog" / "vendor" / "case"
                self.assertEqual(
                    main(
                        [
                            "save",
                            "--home",
                            str(home),
                            "--target",
                            str(target),
                            "--run-id",
                            "first",
                            str(catalog),
                            "--readme",
                            str(readme),
                        ]
                    ),
                    0,
                )
                saved_run = catalog / "tasks" / first["condition"] / "runs" / "first"
                self.assertTrue((saved_run / "target.json").is_file())
                saved_provenance = json.loads((saved_run / "provenance.json").read_text())
                self.assertTrue(saved_provenance["fetch_used"])
                self.assertEqual(saved_provenance["experiment_input"], first_provenance["experiment_input"])
                self.assertEqual(
                    json.loads((saved_run / "experiment-public.json").read_text())["providers"]["grok-oauth"]["base_url"],
                    "http://grok-oauth:8317/v1",
                )
                self.assertFalse((saved_run / "judgment.json").exists())

                document = json.loads(config.read_text(encoding="utf-8"))
                document["providers"]["grok-oauth"]["base_url"] = "https://another.example/v1"
                write_input(config, document)
                with self.assertRaisesRegex(SystemExit, "effective experiment configuration changed"):
                    self.run_up(home, target, config, "--fetch", str(fetch))
                self.assertEqual(fetch_calls.read_text(encoding="utf-8"), "fetched\n")
                self.assertEqual(
                    (run_dir / "provenance.json").read_bytes(),
                    original_provenance_bytes,
                )

                self.assertEqual(
                    self.run_up(home, target, config, "--fetch", str(fetch), "--new", "--run-id", "second"),
                    0,
                )
                self.assertEqual(fetch_calls.read_text(encoding="utf-8"), "fetched\nfetched\n")
                index = json.loads((home / "index.json").read_text(encoding="utf-8"))
                records = [record for bucket in index["runs"].values() for record in bucket.values()]
                second = next(record for record in records if record.get("run_id") == "second")
                second_dir = Path(second["run_dir"])
                second_provenance = json.loads((second_dir / "provenance.json").read_text())
                self.assertEqual(second["condition"], first["condition"])
                self.assertEqual(
                    second_provenance["provider_transport"]["grok-oauth"]["base_url"],
                    "https://another.example/v1",
                )
                self.assertEqual(
                    {path.name: path.read_bytes() for path in task_dir.iterdir() if path.is_file()},
                    original_condition,
                )

    def test_environment_is_frozen_per_run_and_repeat_not_per_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, target, config, _ = create_fixture(Path(tmp))
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            def record(name):
                buckets = json.loads((home / "index.json").read_text())["runs"].values()
                item = next(item for bucket in buckets for item in bucket.values() if item["run_id"] == name)
                return json.loads((Path(item["engine_dir"]) / "experiment.json").read_text())
            original = record("one")
            machine = json.loads((home / "config.json").read_text())
            machine["runtime"] = "another-runtime"
            machine["extra_hosts"] = ["example:127.0.0.1"]
            (home / "config.json").write_text(json.dumps(machine))
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            self.assertEqual(record("one"), original)
            self.assertEqual(self.run_up(home, target, config, "--new", "--run-id", "two"), 0)
            self.assertEqual(record("two")["environment"], original["environment"])
            self.assertEqual(self.run_up(home, target, config, "--new", "--run-id", "three", "--refresh-environment"), 0)
            self.assertEqual(record("three")["environment"]["runtime"], "another-runtime")
            with self.assertRaisesRegex(SystemExit, "run environment changed"):
                self.run_up(home, target, config, "--run-id", "one", "--refresh-environment")

    def test_v2_file_prepares_v4_and_cli_resume_preserves_capacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, target, config, _ = create_fixture(Path(tmp))
            document = json.loads(config.read_text())
            document["schema"] = "vulnharness.experiment-file/v2"
            capacity = {"context_tokens": 1000000}
            document["models"]["main"]["capacity"] = capacity
            document["models"]["roles"] = {"subagent": {"id": "grok-oauth/grok-4.7",
                "effort": "high", "required": True, "capacity": capacity}}
            write_input(config, document)
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            buckets = json.loads((home / "index.json").read_text())["runs"].values()
            record = next(item for bucket in buckets for item in bucket.values() if item["run_id"] == "one")
            run = Path(record["run_dir"])
            engine = Path(record["engine_dir"]) / "experiment.json"
            original = engine.read_bytes()
            self.assertEqual(json.loads(original)["schema"], "vulnharness.experiment/v4")
            self.assertEqual(json.loads(original)["models"]["main"]["capacity"], capacity)
            self.assertEqual((run.parent.parent / "schema").read_text(), "vulnharness.experiment/v4\n")
            self.assertEqual(json.loads((run / "provenance.json").read_text())["experiment_input"]["schema"], document["schema"])
            with patch("cli.main.read_manifest", return_value=V2_MANIFEST), patch("cli.main.image_digest", return_value="sha256:unit-test"), patch("cli.main.run_container_names", return_value=[]):
                self.assertEqual(main(["up", "--home", str(home), "--target", str(target), "--run-id", "one", "--no-start"]), 0)
            self.assertEqual(engine.read_bytes(), original)
            document["models"]["main"]["capacity"]["context_tokens"] += 1
            write_input(config, document)
            self.assertEqual(self.run_up(home, target, config, "--new", "--run-id", "two"), 0)
            buckets = json.loads((home / "index.json").read_text())["runs"].values()
            second = next(item for bucket in buckets for item in bucket.values() if item["run_id"] == "two")
            self.assertNotEqual(second["condition"], record["condition"])
            self.assertEqual(engine.read_bytes(), original)

    def test_whitespace_changes_and_cli_resume_use_same_effective_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, target, config, _ = create_fixture(Path(tmp))
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            buckets = json.loads((home / "index.json").read_text())["runs"].values()
            record = next(item for bucket in buckets for item in bucket.values() if item["run_id"] == "one")
            self.assertEqual((Path(record["run_dir"]).parent.parent / "schema").read_text(), "vulnharness.experiment/v3\n")
            config.write_text(json.dumps(json.loads(config.read_text()), separators=(",", ":")))
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            with patch("cli.main.read_manifest", return_value=V2_MANIFEST), patch("cli.main.image_digest", return_value="sha256:unit-test"), patch("cli.main.run_container_names", return_value=[]):
                self.assertEqual(main(["up", "--home", str(home), "--target", str(target), "--run-id", "one", "--no-start"]), 0)


def run_record(home: Path, run_id: str) -> dict:
    buckets = json.loads((home / "index.json").read_text())["runs"].values()
    return next(item for bucket in buckets for item in bucket.values() if item["run_id"] == run_id)


def write_v4(config: Path, *, capacity: int = 500000, main_effort: str = "xhigh",
             child_effort: str = "high", child_capacity: int | None = None) -> None:
    document = json.loads(config.read_text())
    document["schema"] = "vulnharness.experiment-file/v2"
    window = {"context_tokens": capacity}
    child_window = {"context_tokens": capacity if child_capacity is None else child_capacity}
    document["models"] = {
        "main": {"id": "grok-oauth/grok-4.7", "effort": main_effort, "capacity": window},
        "roles": {"subagent": {"id": "grok-oauth/grok-4.7", "effort": child_effort, "required": True, "capacity": child_window}},
    }
    write_input(config, document)


class V4CliDerivationTest(ExperimentFileCliTest):
    def run_cli(self, home: Path, target: Path, *extra: str) -> int:
        with (
            patch("cli.main.read_manifest", return_value=V2_MANIFEST),
            patch("cli.main.image_digest", return_value="sha256:unit-test"),
            patch("cli.main.run_container_names", return_value=[]),
        ):
            return main(["up", "--home", str(home), "--target", str(target), "--no-start", *extra])

    def prepare(self, root: Path, **kwargs) -> tuple[Path, Path, Path]:
        home, target, config, _ = create_fixture(root)
        write_v4(config, **kwargs)
        self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
        return home, target, config

    def models_of(self, home: Path, run_id: str) -> tuple[dict, dict, str]:
        record = run_record(home, run_id)
        run = Path(record["run_dir"])
        saved = json.loads((Path(record["engine_dir"]) / "experiment.json").read_text())
        condition = json.loads((run.parent.parent / "models").read_text())
        schema = (run.parent.parent / "schema").read_text()
        return saved, condition, schema

    def test_effort_only_derivation_keeps_500000(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            original = run_record(home, "one")
            original_bytes = (Path(original["engine_dir"]) / "experiment.json").read_bytes()
            self.assertEqual(self.run_cli(home, target, "--new", "--run-id", "effort", "--effort", "low"), 0)
            saved, condition, schema = self.models_of(home, "effort")
            self.assertEqual(schema, "vulnharness.experiment/v4\n")
            self.assertEqual(saved["schema"], "vulnharness.experiment/v4")
            self.assertEqual(saved["models"]["main"]["effort"], "low")
            self.assertEqual(saved["models"]["roles"]["subagent"]["effort"], "high")
            self.assertEqual(saved["models"]["main"]["capacity"], {"context_tokens": 500000})
            self.assertEqual(saved["models"]["roles"]["subagent"]["capacity"], {"context_tokens": 500000})
            self.assertEqual(condition, saved["models"])
            self.assertNotEqual(run_record(home, "effort")["condition"], original["condition"])
            self.assertEqual((Path(original["engine_dir"]) / "experiment.json").read_bytes(), original_bytes)

        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            self.assertEqual(self.run_cli(home, target, "--new", "--run-id", "think", "--thinking", "low"), 0)
            saved, _, schema = self.models_of(home, "think")
            self.assertEqual(schema, "vulnharness.experiment/v4\n")
            self.assertEqual(saved["models"]["main"]["capacity"]["context_tokens"], 500000)
            self.assertEqual(saved["models"]["main"]["effort"], "low")

    def test_whitespace_flags_do_not_drop_capacity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            original = run_record(home, "one")
            for flag, value, run_id in (("--model", " ", "blank-model"), ("--effort", " ", "blank-effort"),
                                        ("--thinking", " ", "blank-thinking"), ("--role", " ", "blank-role")):
                with self.subTest(flag=flag):
                    self.assertEqual(self.run_cli(home, target, "--new", "--run-id", run_id, flag, value), 0)
                    saved, condition, schema = self.models_of(home, run_id)
                    self.assertEqual(schema, "vulnharness.experiment/v4\n")
                    self.assertEqual(saved["models"]["main"]["id"], "grok-oauth/grok-4.7")
                    self.assertEqual(saved["models"]["main"]["effort"], "xhigh")
                    self.assertEqual(saved["models"]["main"]["capacity"], {"context_tokens": 500000})
                    self.assertEqual(condition["roles"]["subagent"]["capacity"], {"context_tokens": 500000})
                    self.assertEqual(run_record(home, run_id)["condition"], original["condition"])

    def test_task_change_keeps_v4_capacity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            original = run_record(home, "one")
            before = {
                name: (Path(original["run_dir"]).parent.parent / name).read_bytes()
                for name in ("schema", "image", "models", "skills", "mcp")
            }
            self.assertEqual(self.run_cli(home, target, "--new", "--run-id", "task", "--task", "different prompt"), 0)
            record = run_record(home, "task")
            task_dir = Path(record["run_dir"]).parent.parent
            self.assertEqual(task_dir.joinpath("schema").read_bytes(), before["schema"])
            self.assertEqual(task_dir.joinpath("models").read_bytes(), before["models"])
            self.assertNotEqual(task_dir.joinpath("prompt.md").read_text(), (Path(original["run_dir"]).parent.parent / "prompt.md").read_text())
            self.assertEqual(json.loads(task_dir.joinpath("models").read_text())["main"]["capacity"], {"context_tokens": 500000})
            self.assertNotEqual(record["condition"], original["condition"])

    def test_role_inherits_same_id_and_unknown_model_requires_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            self.assertEqual(
                self.run_cli(home, target, "--new", "--run-id", "role", "--role", "subagent=grok-oauth/grok-4.7:low"),
                0,
            )
            saved, _, schema = self.models_of(home, "role")
            self.assertEqual(schema, "vulnharness.experiment/v4\n")
            self.assertEqual(saved["models"]["main"]["capacity"], {"context_tokens": 500000})
            self.assertEqual(saved["models"]["roles"]["subagent"]["capacity"], {"context_tokens": 500000})
            self.assertEqual(saved["models"]["roles"]["subagent"]["effort"], "low")
            self.assertEqual(saved["models"]["main"]["effort"], "xhigh")

        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            before = (home / "index.json").read_bytes()
            with self.assertRaisesRegex(SystemExit, "no declared context window.*experiment-file"):
                self.run_cli(home, target, "--new", "--run-id", "missing", "--model", "grok-oauth/grok-unknown")
            self.assertEqual((home / "index.json").read_bytes(), before)

    def test_v4_role_flags_cannot_author_unsupported_slots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            before = (home / "index.json").read_bytes()
            with self.assertRaisesRegex(SystemExit, "only the subagent role"):
                self.run_cli(home, target, "--new", "--run-id", "unsupported", "--role", "reviewer=grok-oauth/grok-4.7:low")
            self.assertEqual((home / "index.json").read_bytes(), before)

    def test_same_id_capacity_conflict_fails_closed(self) -> None:
        from cli.experiment import ExperimentError, canonical_json, condition_id_v2, derive_v4_models, read_condition_v2

        conflicted = {
            "main": {"id": "grok-oauth/grok-4.7", "effort": "xhigh", "capacity": {"context_tokens": 500000}},
            "roles": {"subagent": {"id": "grok-oauth/grok-4.7", "effort": "high", "required": True, "capacity": {"context_tokens": 1}}},
        }
        with self.assertRaisesRegex(ExperimentError, "conflicting capacity for model grok-oauth/grok-4.7"):
            derive_v4_models(conflicted, model="grok-oauth/grok-4.7", effort="low", role_specs=None)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, target, config, _ = create_fixture(root)
            write_v4(config, child_capacity=1)
            buf = io.StringIO()
            with redirect_stderr(buf):
                rc = self.run_up(home, target, config, "--run-id", "conflict")
            self.assertEqual(rc, 2)
            self.assertIn("conflicting capacity", buf.getvalue())
            self.assertFalse((home / "index.json").exists())

        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            record = run_record(home, "one")
            run = Path(record["run_dir"])
            task = run.parent.parent
            engine = Path(record["engine_dir"]) / "experiment.json"
            saved = json.loads(engine.read_text())
            saved["models"] = conflicted
            engine.write_text(json.dumps(saved, indent=2) + "\n")
            files = read_condition_v2(task)
            files["models"] = canonical_json(conflicted)
            new_task = task.parent / condition_id_v2(files)
            task.rename(new_task)
            run = new_task / "runs" / run.name
            for path, key in ((run / "provenance.json", "condition_schema"), (run / "experiment-public.json", "schema")):
                data = json.loads(path.read_text())
                data["models"] = conflicted
                data[key] = saved["schema"]
                if key == "schema":
                    data["image"] = saved["image"]
                path.write_text(json.dumps(data, indent=2) + "\n")
            index = json.loads((home / "index.json").read_text())
            tid = next(iter(index["runs"]))
            index["runs"][tid]["one"]["run_dir"] = str(run)
            index["runs"][tid]["one"]["condition"] = new_task.name
            index["targets"][tid]["last_run_dir"] = str(run)
            (home / "index.json").write_text(json.dumps(index, indent=2) + "\n")
            for name, body in files.items():
                (new_task / name).write_text(body)
            before = (home / "index.json").read_bytes()
            with self.assertRaisesRegex(SystemExit, "conflicting capacity for model grok-oauth/grok-4.7"):
                self.run_cli(home, target, "--new", "--run-id", "again", "--effort", "low")
            self.assertEqual((home / "index.json").read_bytes(), before)

    def test_named_run_unchanged_after_effort_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            record = run_record(home, "one")
            engine = Path(record["engine_dir"])
            run = Path(record["run_dir"])
            watched = [
                engine / "experiment.json",
                run / "provenance.json",
                run / "experiment-public.json",
                *(run.parent.parent / name for name in ("schema", "image", "models", "prompt.md", "skills", "mcp")),
            ]
            before = {path: path.read_bytes() for path in watched}
            original_env = json.loads((engine / "docker-compose.yaml").read_text())["services"]["vulnharness"]["environment"]
            self.assertEqual(self.run_cli(home, target, "--new", "--run-id", "effort", "--effort", "low"), 0)
            self.assertEqual(self.run_cli(home, target, "--run-id", "one"), 0)
            self.assertEqual({path: path.read_bytes() for path in watched}, before)
            env = json.loads((engine / "docker-compose.yaml").read_text())["services"]["vulnharness"]["environment"]
            self.assertEqual(env["VULNHARNESS_EFFORT"], "xhigh")
            self.assertEqual(env["VULNHARNESS_MODEL"], original_env["VULNHARNESS_MODEL"])
            self.assertEqual(run_record(home, "one")["condition"], record["condition"])
            self.assertEqual(run_record(home, "one")["effort"], "xhigh")

    def test_both_file_tamper_is_not_adopted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            record = run_record(home, "one")
            engine = Path(record["engine_dir"]) / "experiment.json"
            run = Path(record["run_dir"])
            saved = json.loads(engine.read_text())
            saved["models"]["main"]["capacity"]["context_tokens"] = 424242
            saved["models"]["roles"]["subagent"]["capacity"]["context_tokens"] = 424242
            engine.write_text(json.dumps(saved, indent=2) + "\n")
            from cli.experiment import canonical_json
            (run.parent.parent / "models").write_text(canonical_json(saved["models"]))
            frozen = {
                "index": (home / "index.json").read_bytes(),
                "prov": (run / "provenance.json").read_bytes(),
                "public": (run / "experiment-public.json").read_bytes(),
                "compose": (engine.parent / "docker-compose.yaml").read_bytes(),
                "engine": engine.read_bytes(),
                "models": (run.parent.parent / "models").read_bytes(),
            }
            with self.assertRaisesRegex(SystemExit, "does not match condition hash"):
                self.run_cli(home, target, "--run-id", "one")
            self.assertEqual((home / "index.json").read_bytes(), frozen["index"])
            self.assertEqual((run / "provenance.json").read_bytes(), frozen["prov"])
            self.assertEqual((run / "experiment-public.json").read_bytes(), frozen["public"])
            self.assertEqual((engine.parent / "docker-compose.yaml").read_bytes(), frozen["compose"])
            self.assertEqual(engine.read_bytes(), frozen["engine"])
            self.assertEqual((run.parent.parent / "models").read_bytes(), frozen["models"])
            self.assertEqual(json.loads((run / "provenance.json").read_text())["models"]["main"]["capacity"], {"context_tokens": 500000})

    def test_unknown_schema_and_duplicate_keys_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            record = run_record(home, "one")
            engine = Path(record["engine_dir"]) / "experiment.json"
            saved = json.loads(engine.read_text())
            saved["schema"] = "vulnharness.experiment/v6"
            engine.write_text(json.dumps(saved, indent=2) + "\n")
            before = (home / "index.json").read_bytes()
            with self.assertRaisesRegex(SystemExit, "unknown saved experiment schema"):
                self.run_cli(home, target, "--new", "--run-id", "next")
            self.assertEqual((home / "index.json").read_bytes(), before)
            self.assertFalse(any(path.name == "next" for path in (home / "runs").rglob("next")))

        with tempfile.TemporaryDirectory() as tmp:
            home, target, _ = self.prepare(Path(tmp))
            record = run_record(home, "one")
            engine = Path(record["engine_dir"]) / "experiment.json"
            engine.write_text(engine.read_text().replace(
                '"context_tokens": 500000', '"context_tokens": 1, "context_tokens": 500000', 1,
            ))
            before = (home / "index.json").read_bytes()
            with self.assertRaisesRegex(SystemExit, "duplicate JSON key: context_tokens"):
                self.run_cli(home, target, "--run-id", "one")
            self.assertEqual((home / "index.json").read_bytes(), before)

    def test_fresh_cli_and_v3_lineage_stay_capacity_free(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, config, _ = create_fixture(Path(tmp))
            machine = json.loads((home / "config.json").read_text())
            machine["providers"] = {"grok-oauth": {"base_url": "http://grok-oauth:8317/v1", "wire": "responses"}}
            machine["skills"] = []
            (home / "config.json").write_text(json.dumps(machine))
            self.assertEqual(self.run_cli(home, target, "--run-id", "scratch", "--model", "grok-oauth/grok-4.7", "--effort", "low"), 0)
            _, _, schema = self.models_of(home, "scratch")
            saved, _, _ = self.models_of(home, "scratch")
            self.assertEqual(schema, "vulnharness.experiment/v3\n")
            self.assertNotIn("capacity", json.dumps(saved["models"]))

        with tempfile.TemporaryDirectory() as tmp:
            home, target, config, _ = create_fixture(Path(tmp))
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            self.assertEqual(self.run_cli(home, target, "--new", "--run-id", "next", "--effort", "high"), 0)
            saved, _, schema = self.models_of(home, "next")
            self.assertEqual(schema, "vulnharness.experiment/v3\n")
            self.assertNotIn("capacity", json.dumps(saved["models"]))
            self.assertEqual(saved["models"]["main"]["effort"], "high")


    def test_v5_cli_keeps_alias_and_dial_out_of_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, target, config, _ = create_fixture(Path(tmp))
            document = {
                "schema": "vulnharness.experiment-file/v3",
                "image": "test-codex:0.145.0-v2",
                "models": {
                    "main": {"model": "grok-4.6", "effort": "low", "capacity": {"context_tokens": 128000}},
                    "roles": {"subagent": {"model": "grok-4.6", "effort": "low", "required": True, "capacity": {"context_tokens": 128000}}},
                },
                "prompt_file": "prompt.md",
                "skills": [],
                "mcp": {"servers": []},
                "providers": {
                    "grok-oauth": {
                        "base_url": "http://grok-oauth:8317/v1",
                        "wire": "responses",
                        "upstream_base_url": "https://api.x.ai/v1",
                        "gateway": {"name": "grok-oauth", "version": "v8"},
                    }
                },
            }
            write_input(config, document)
            self.assertEqual(self.run_up(home, target, config, "--run-id", "one"), 0)
            saved, _, schema = self.models_of(home, "one")
            self.assertEqual(schema, "vulnharness.experiment/v5\n")
            self.assertNotIn("grok-oauth", json.dumps(saved["models"]))
            self.assertNotIn("http://grok-oauth:8317/v1", json.dumps(saved["models"]))
            self.assertEqual(saved["models"]["provider"]["upstream_base_url"], "https://api.x.ai/v1")
            record = run_record(home, "one")
            provenance = json.loads((Path(record["run_dir"]) / "provenance.json").read_text())
            self.assertEqual(provenance["provider_transport"]["grok-oauth"]["base_url"], "http://grok-oauth:8317/v1")
            self.assertEqual(provenance["provider_transport"]["grok-oauth"]["upstream_base_url"], "https://api.x.ai/v1")

            document["providers"] = {
                "renamed-route": {
                    "base_url": "http://other-gateway:9000/v1",
                    "wire": "responses",
                    "upstream_base_url": "https://api.x.ai/v1",
                    "gateway": {"name": "other-gateway", "version": "v9"},
                }
            }
            (home / "auth.json").write_text(json.dumps({"schema": "vulnharness.auth/v1", "providers": {"renamed-route": {"type": "api_key", "key": "fixture-key"}}}))
            write_input(config, document)
            self.assertEqual(self.run_up(home, target, config, "--new", "--run-id", "two"), 0)
            second, _, _ = self.models_of(home, "two")
            self.assertEqual(saved["models"], second["models"])
            self.assertEqual(self.run_cli(home, target, "--new", "--run-id", "three", "--effort", "high"), 0)
            third, _, _ = self.models_of(home, "three")
            self.assertEqual(third["models"]["main"]["effort"], "high")
            self.assertEqual(third["models"]["provider"], saved["models"]["provider"])


if __name__ == "__main__":
    unittest.main()
