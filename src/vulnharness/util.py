import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile


class Error(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise Error(f"Cannot read {path}: {exc}") from exc


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(mode="w", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False)
    temp_path = Path(temp.name)
    try:
        with temp:
            temp.write(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def execute(args, **kwargs):
    result = subprocess.run([str(x) for x in args], text=True, capture_output=True, **kwargs)
    if result.returncode:
        raise Error(f"Command failed ({result.returncode}): {' '.join(map(str, args))}\n{result.stderr.strip()}")
    return result.stdout
