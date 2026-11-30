import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


source = Path(__file__).resolve().parents[1] / "images" / "codex" / "driver.py"
spec = importlib.util.spec_from_file_location("codex_driver", source)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class PrepareTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.home = root / "codex"
        self.trajectory = root / "trajectory"
        self.log = root / "calls.log"
        binary = root / "bin"
        binary.mkdir()
        codex = binary / "codex"
        codex.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> \"$CODEX_LOG\"\n"
            "key=$(cat)\n"
            "printf '{\"OPENAI_API_KEY\": \"%s\"}\\n' \"$key\" > \"$CODEX_HOME/auth.json\"\n"
        )
        codex.chmod(0o755)

        environment = mock.patch.dict(os.environ, {
            "CODEX_HOME": str(self.home),
            "CODEX_LOG": str(self.log),
            "PATH": f"{binary}{os.pathsep}{os.environ['PATH']}",
        })
        environment.start()
        self.addCleanup(environment.stop)
        trajectory = mock.patch.object(driver, "TRAJECTORY", self.trajectory)
        trajectory.start()
        self.addCleanup(trajectory.stop)

    def prepare(self, key):
        driver.prepare({"OPENAI_API_KEY": key, "CODEX_HOME": str(self.home)})

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_prepare_relogs_in_when_the_api_key_rotates(self):
        self.prepare("sk-first")
        self.assertEqual(self.calls(), ["login --with-api-key"])
        self.assertEqual(json.loads((self.home / "auth.json").read_text()), {"OPENAI_API_KEY": "sk-first"})

        self.prepare("sk-first")
        self.assertEqual(self.calls(), ["login --with-api-key"])

        self.prepare("sk-second")
        self.assertEqual(self.calls(), ["login --with-api-key", "login --with-api-key"])
        self.assertEqual(json.loads((self.home / "auth.json").read_text()), {"OPENAI_API_KEY": "sk-second"})

        foreign = {"tokens": {"access_token": "synthetic"}}
        (self.home / "auth.json").write_text(json.dumps(foreign))
        self.prepare("sk-third")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(json.loads((self.home / "auth.json").read_text()), foreign)


if __name__ == "__main__":
    unittest.main()
