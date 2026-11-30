import tempfile
import unittest
from pathlib import Path

from vulnharness import config

from support import experiment


class ConfigTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def test_load_resolves_relative_paths_against_experiment_file(self):
        (self.directory / "pi").mkdir()
        (self.directory / "pi" / "settings.json").write_text("{}")
        (self.directory / "AGENTS.md").write_text("instructions")
        (self.directory / "setup.sh").write_text("#!/bin/sh\n")
        path = experiment(
            self.directory,
            config="./pi",
            files=[{"source": "./AGENTS.md", "target": "/workspace/AGENTS.md"}],
            mounts=[{"source": "./target", "target": "/corpus"}],
            setup_script="./setup.sh",
            env={"TZ": "Asia/Shanghai"},
            secrets=["OPENAI_API_KEY"],
            docker_args=["--runtime=sysbox-runc", "--add-host", "host.docker.internal:host-gateway"],
        )
        loaded = config.load(path)
        self.assertEqual(loaded.prompt_file, self.directory / "prompt.md")
        self.assertEqual(loaded.config, self.directory / "pi")
        self.assertEqual(loaded.files[0].source, self.directory / "AGENTS.md")
        self.assertEqual(loaded.mounts[0].read_only, True)
        self.assertEqual(
            loaded.docker_args,
            ("--runtime=sysbox-runc", "--add-host", "host.docker.internal:host-gateway"),
        )

    def test_snapshot_without_config_has_no_native_directory(self):
        snapshot = self.directory / "run" / "input"
        config.freeze(config.load(experiment(self.directory)), snapshot)

        self.assertTrue((snapshot / "prompt.md").is_file())
        self.assertFalse((snapshot / "native").exists())


if __name__ == "__main__":
    unittest.main()
