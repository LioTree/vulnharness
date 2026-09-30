from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.experiment import condition_id_v2
from cli.harness import AcpSpec, CredentialSpec, HarnessManifest
from cli.main import main, reject_experiment_file_overrides


V2_MANIFEST = HarnessManifest(
    id="codex",
    files=(),
    effort=True,
    version="0.145.0",
    contract="v2",
    credentials=(CredentialSpec("auth.json"),),
    acp=AcpSpec(("codex", "app-server")),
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
                self.assertEqual((target / "source.txt").read_text(encoding="utf-8"), "from-fetch\n")
                self.assertFalse((target / "experiment.json").exists())

                index = json.loads((home / "index.json").read_text(encoding="utf-8"))
                records = [record for bucket in index["runs"].values() for record in bucket.values()]
                first = next(record for record in records if record.get("run_id") == "first")
                run_dir = Path(first["run_dir"])
                engine_dir = Path(first["engine_dir"])
                self.assertEqual((run_dir / "fetch.sh").read_bytes(), fetch.read_bytes())
                self.assertEqual(
                    (engine_dir / "experiment-file.json").read_bytes(), config.read_bytes()
                )
                first_provenance = json.loads((run_dir / "provenance.json").read_text())
                original_provenance_bytes = (run_dir / "provenance.json").read_bytes()
                self.assertTrue(first_provenance["fetch_used"])
                self.assertEqual(first_provenance["provider_transport"]["grok-oauth"]["base_url"], "http://grok-oauth:8317/v1")
                self.assertEqual(
                    first_provenance["experiment_input"]["sha256"],
                    hashlib.sha256(config.read_bytes()).hexdigest(),
                )
                self.assertNotIn("secret", json.dumps(first_provenance).lower())
                task_dir = run_dir.parent.parent
                original_condition = {path.name: path.read_bytes() for path in task_dir.iterdir() if path.is_file()}
                self.assertEqual(condition_id_v2({name: data.decode() for name, data in original_condition.items()}), first["condition"])
                project = json.loads((home / "runs" / first["target_id"] / "project.json").read_text())
                self.assertNotIn("skills", project)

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
                with self.assertRaisesRegex(SystemExit, "different experiment-file bytes"):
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


if __name__ == "__main__":
    unittest.main()
