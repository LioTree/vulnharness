import json
from pathlib import Path

from vulnharness.util import write


def container(running=True):
    return {
        "Id": "container-1",
        "State": {"Running": running, "StartedAt": "2026-11-29T00:00:00Z", "ExitCode": 0},
    }


class FakeDocker:
    def __init__(self):
        self.images = {}
        self.containers = {}
        self.calls = []

    def image(self, reference):
        self.calls.append(("image", reference))
        return self.images.setdefault(reference, {"Id": f"sha256:{len(self.images)}"})

    def inspect(self, name):
        return self.containers.get(name)

    def create(self, record, run_dir, private_dir, spec):
        self.calls.append(("create", record["container"]))
        self.containers[record["container"]] = {
            **container(running=False),
            "Config": {"Labels": {"io.vulnharness.run": record["run_id"]}},
        }

    def start(self, name):
        self.calls.append(("start", name))
        self.containers[name]["State"]["Running"] = True

    def stop(self, name):
        self.calls.append(("stop", name))
        self.containers[name]["State"]["Running"] = False

    def remove(self, name):
        self.calls.append(("remove", name))
        self.containers.pop(name, None)

    def wait_ready(self, run_dir, name, timeout):
        self.calls.append(("wait_ready", name))
        output = Path(run_dir) / "output"
        write(output / "status.json", {"phase": "ready"})
        write(output / "session.json", {"id": "session-1"})
        return {"phase": "ready"}


def experiment(root, **fields):
    root = Path(root)
    (root / "target").mkdir(parents=True, exist_ok=True)
    (root / "prompt.md").write_text("do the task")
    data = {"image": "vulnharness-test:0.2.0", "prompt_file": "./prompt.md"}
    data.update(fields)
    path = root / "experiment.json"
    path.write_text(json.dumps(data))
    return path
