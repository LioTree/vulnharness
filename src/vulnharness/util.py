import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path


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
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temp.replace(path)


def execute(args, **kwargs):
    result = subprocess.run([str(x) for x in args], text=True, capture_output=True, **kwargs)
    if result.returncode:
        raise Error(f"Command failed ({result.returncode}): {' '.join(map(str, args))}\n{result.stderr.strip()}")
    return result.stdout
