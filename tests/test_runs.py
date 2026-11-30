import contextlib
import io
import json
import multiprocessing
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from multiprocessing.connection import wait
from pathlib import Path
from time import monotonic
from unittest import mock

from vulnharness.cli import main
from vulnharness.runs import Runs
from vulnharness.util import Error, read, write

from support import FakeDocker, experiment


def _change_index(home, path, target, barrier, remove_id, number):
    runs = Runs(home, docker=FakeDocker())
    barrier.wait(timeout=10)
    if remove_id is not None:
        runs.rm([remove_id])
    else:
        # Make concurrent creators try the same ID before using distinct fallbacks.
        with mock.patch("vulnharness.runs.token_hex", side_effect=["a000", f"a{number + 1:03x}"]):
            runs.new(path, target)


class RunsTest(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.docker = FakeDocker()
        self.runs = Runs(root / "home", docker=self.docker)
        self.lab = root / "lab"
        self.path = experiment(self.lab, files=[{"source": "./AGENTS.md", "target": "/workspace/AGENTS.md"}])
        (self.lab / "AGENTS.md").write_text("initial instructions")
        self.target = self.lab / "target"

    def start(self):
        return self.runs.new(self.path, self.target)

    def test_resume_from_running_is_idempotent(self):
        info = self.start()
        self.runs.resume(info["run_id"])
        self.assertEqual([call[0] for call in self.docker.calls].count("start"), 1)

    def test_resume_refuses_failed_initialization(self):
        info = self.start()
        write(Path(info["run_dir"]) / "output" / "status.json", {"phase": "error", "error": "setup.sh exited 2"})
        with self.assertRaisesRegex(Error, "setup.sh exited 2"):
            self.runs.resume(info["run_id"])

    def test_parallel_new_and_rm_preserve_the_index(self):
        with mock.patch("vulnharness.runs.token_hex", side_effect=["b001", "b002", "b003", "b004"]):
            existing = [self.start() for _ in range(4)]
        context = multiprocessing.get_context("spawn")
        create_count = 8
        remove_ids = [run["run_id"] for run in existing]
        barrier = context.Barrier(create_count + len(remove_ids))
        processes = []
        try:
            for number, remove_id in enumerate([None] * create_count + remove_ids):
                process = context.Process(
                    target=_change_index,
                    args=(self.runs.home, self.path, self.target, barrier, remove_id, number),
                )
                process.start()
                processes.append(process)

            pending = {process.sentinel: process for process in processes}
            deadline = monotonic() + 15
            while pending:
                self.assertLess(monotonic(), deadline, "Parallel operations did not finish")
                self.assertIsInstance(json.loads(self.runs.index_path.read_text()), dict)
                for sentinel in wait(pending, timeout=0.01):
                    process = pending.pop(sentinel)
                    process.join()
                    self.assertEqual(process.exitcode, 0)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join()
                process.close()

        rows = self.runs.list(all=True)
        self.assertEqual(len(rows), create_count)
        index = json.loads(self.runs.index_path.read_text())
        self.assertEqual(index, {row["run_id"]: row["run_dir"] for row in rows})
        self.assertTrue(index.keys().isdisjoint(remove_ids))
        self.assertEqual(set(index.values()), {str(p) for p in (self.lab / "runs").iterdir() if p.is_dir()})
        self.assertEqual(set(index), {p.name for p in self.runs.private_root.iterdir()})

    def test_rm_cleans_labeled_container_when_metadata_is_missing(self):
        info = self.start()
        run_id = info["run_id"]
        name = f"vulnharness-{run_id}"
        run_dir = Path(info["run_dir"])
        (run_dir / "run.json").unlink()

        self.assertEqual(self.runs.rm([run_id]), [run_id])
        self.assertEqual(self.docker.calls[-2:], [("stop", name), ("remove", name)])
        self.assertNotIn(name, self.docker.containers)
        self.assertFalse(run_dir.exists())
        self.assertFalse((self.runs.private_root / run_id).exists())
        self.assertEqual(self.runs.list(all=True), [])

    def test_rm_leaves_unrelated_container_when_metadata_is_missing(self):
        info = self.start()
        run_id = info["run_id"]
        name = f"vulnharness-{run_id}"
        self.docker.containers[name]["Config"]["Labels"]["io.vulnharness.run"] = "other"
        (Path(info["run_dir"]) / "run.json").unlink()

        self.assertEqual(self.runs.rm([run_id]), [run_id])
        self.assertTrue(self.docker.containers[name]["State"]["Running"])

    def test_ls_table_shows_image_and_age_without_changing_json(self):
        first = self.start()
        second = self.start()
        for info, minutes in ((first, 5), (second, 3)):
            path = Path(info["run_dir"]) / "run.json"
            record = read(path)
            record["created_at"] = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
            write(path, record)
        write(Path(second["run_dir"]) / "output" / "status.json", {"phase": "shell"})

        with mock.patch("vulnharness.cli.Runs", return_value=self.runs):
            with contextlib.redirect_stdout(io.StringIO()) as table:
                self.assertEqual(main(["ls"]), 0)
            with contextlib.redirect_stdout(io.StringIO()) as encoded:
                self.assertEqual(main(["ls", "--json"]), 0)

        header, newer, older = [re.split(r" {2,}", line) for line in table.getvalue().splitlines()]
        self.assertEqual(header, ["RUN ID", "IMAGE", "CREATED", "STATUS", "RUN DIRECTORY"])
        self.assertEqual(newer[:3], [second["run_id"], second["image"], "3 minutes ago"])
        self.assertRegex(newer[3], r"^Up .+ \(shell\)$")
        self.assertEqual(newer[4], second["run_dir"])
        self.assertEqual(older[:3], [first["run_id"], first["image"], "5 minutes ago"])
        self.assertEqual(older[4], first["run_dir"])
        self.assertEqual(json.loads(encoded.getvalue()), self.runs.list())


if __name__ == "__main__":
    unittest.main()
