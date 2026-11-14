import fcntl
import hashlib
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from .util import Error, now, read, write


@contextmanager
def lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def target_id(script):
    # Identity hashes the absolute script path, never the target's content.
    return hashlib.sha256(str(Path(script).expanduser().resolve()).encode()).hexdigest()[:20]


def prepare(root, script, refetch, active):
    script = Path(script).expanduser().resolve()
    ident = target_id(script)
    directory = root / "targets" / ident
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "target"
    with lock(directory / "prepare.lock"):
        if refetch and active(ident):
            raise Error(f"Cannot --refetch target {ident}: an active run is using it")
        saved = directory / "prepared.json"
        if not refetch and saved.exists() and target.is_dir():
            state = read(saved)
            return ident, target, state, (directory / state["script_copy"]).read_bytes()
        if not script.is_file():
            raise Error(f"Fetch script not found: {script}")
        if saved.exists():
            saved.unlink()
        if target.exists():
            shutil.rmtree(target)
        target.mkdir()
        content = script.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        script_copy = directory / "scripts" / f"{digest}.sh"
        script_copy.parent.mkdir(exist_ok=True)
        script_copy.write_bytes(content)
        # Execute exactly the bytes saved above, in the managed material directory.
        with (directory / "fetch.log").open("wb") as log:
            result = subprocess.run(["bash", str(script_copy)], cwd=target, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            raise Error(f"Fetch failed (exit {result.returncode}); see {directory / 'fetch.log'}")
        state = {"script_path": str(script), "script_copy": str(script_copy.relative_to(directory)),
                 "sha256": digest, "prepared_at": now()}
        write(saved, state)
        return ident, target, state, content
