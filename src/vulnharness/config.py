"""Read, validate and freeze the experiment definition."""

import json
import os
import posixpath
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .util import Error, read, write

FIELDS = (
    "image",
    "prompt_file",
    "config",
    "files",
    "mounts",
    "setup_script",
    "env",
    "secrets",
    "runtime",
    "extra_hosts",
)
RESERVED_TARGETS = ("/workspace/target", "/workspace/artifacts", "/vh")
DEFAULT_ENV_FILE = "~/.vulnharness/.env"
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True)
class File:
    source: Path
    target: str


@dataclass(frozen=True)
class Mount:
    source: Path
    target: str
    read_only: bool


@dataclass(frozen=True)
class Experiment:
    path: Path
    directory: Path
    image: str
    prompt_file: Path
    config: Path | None
    files: tuple[File, ...]
    mounts: tuple[Mount, ...]
    setup_script: Path | None
    env: dict
    secrets: tuple[str, ...]
    runtime: str | None
    extra_hosts: tuple[str, ...]


def load(path, prompt=None, files=()):
    """Parse and validate an experiment file; ``prompt`` and ``files`` are CLI overrides."""
    path = Path(path).expanduser().resolve()
    data = read(path)
    if not isinstance(data, dict):
        raise Error(f"{path} must contain a JSON object")
    unknown = [key for key in data if key not in FIELDS]
    if unknown:
        raise Error(f"Unknown experiment field(s): {', '.join(unknown)}")
    base = path.parent

    image = _text(data.get("image"), "image")
    _check_tag(image)

    if prompt is not None:
        prompt_file = Path(prompt).expanduser().resolve()
    elif "prompt_file" in data:
        prompt_file = _source(base, data["prompt_file"], "prompt_file")
    else:
        raise Error("prompt_file is required unless --prompt is given")
    _require_file(prompt_file, "prompt")

    config = None
    if "config" in data:
        config = _source(base, data["config"], "config")

    entries = []
    positions = {}
    for index, item in enumerate(_list(data.get("files", []), "files")):
        _keys(item, ("source", "target"), f"files[{index}]")
        entry = File(
            _source(base, item["source"], f"files[{index}].source"),
            _target(item["target"], f"files[{index}].target"),
        )
        if entry.target in positions:
            raise Error(f"Duplicate files target: {entry.target}")
        positions[entry.target] = len(entries)
        entries.append(entry)
    for value in files:
        source, target = _file_override(value)
        entry = File(source, target)
        if entry.target in positions:
            entries[positions[entry.target]] = entry
        else:
            positions[entry.target] = len(entries)
            entries.append(entry)

    mounts = []
    for index, item in enumerate(_list(data.get("mounts", []), "mounts")):
        _keys(item, ("source", "target", "read_only"), f"mounts[{index}]")
        read_only = item.get("read_only", True)
        if not isinstance(read_only, bool):
            raise Error(f"mounts[{index}].read_only must be a boolean")
        mounts.append(
            Mount(
                _source(base, item["source"], f"mounts[{index}].source"),
                _target(item["target"], f"mounts[{index}].target"),
                read_only,
            )
        )

    setup_script = None
    if "setup_script" in data:
        setup_script = _source(base, data["setup_script"], "setup_script")
        _require_file(setup_script, "setup_script")

    env = {}
    for key, value in _mapping(data.get("env", {}), "env").items():
        _env_name(key, "env")
        if not isinstance(value, str):
            raise Error(f"env.{key} must be a string")
        env[key] = value

    secrets = tuple(_list(data.get("secrets", []), "secrets"))
    for index, mapping in enumerate(secrets):
        _secret_names(mapping, f"secrets[{index}]")

    runtime = None
    if "runtime" in data:
        runtime = _text(data["runtime"], "runtime")

    extra_hosts = _extra_hosts(data.get("extra_hosts"))

    _check_conflicts([entry.target for entry in entries], [mount.target for mount in mounts])
    return Experiment(
        path=path,
        directory=base,
        image=image,
        prompt_file=prompt_file,
        config=config,
        files=tuple(entries),
        mounts=tuple(mounts),
        setup_script=setup_script,
        env=env,
        secrets=secrets,
        runtime=runtime,
        extra_hosts=extra_hosts,
    )


def freeze(experiment, directory):
    """Write an immutable input snapshot into ``directory``."""
    directory = Path(directory)
    if directory.exists():
        raise Error(f"Input snapshot already exists: {directory}")
    directory.mkdir(parents=True)
    shutil.copy2(experiment.prompt_file, directory / "prompt.md")

    frozen = {"image": experiment.image, "prompt_file": "./prompt.md"}
    if experiment.config is not None:
        native = directory / "native"
        if experiment.config.is_dir():
            _copy(experiment.config, native)
            _make_writable(native)
            frozen["config"] = "./native"
        else:
            _copy(experiment.config, native / experiment.config.name)
            _make_writable(native / experiment.config.name)
            frozen["config"] = f"./native/{experiment.config.name}"

    if experiment.files:
        frozen["files"] = []
        for index, entry in enumerate(experiment.files):
            _copy(entry.source, directory / "files" / str(index))
            _make_writable(directory / "files" / str(index))
            frozen["files"].append({"source": f"./files/{index}", "target": entry.target})

    if experiment.mounts:
        frozen["mounts"] = [
            {"source": str(mount.source), "target": mount.target, "read_only": mount.read_only}
            for mount in experiment.mounts
        ]
    if experiment.setup_script is not None:
        shutil.copy2(experiment.setup_script, directory / "setup.sh")
        frozen["setup_script"] = "./setup.sh"
    if experiment.env:
        frozen["env"] = experiment.env
    if experiment.secrets:
        frozen["secrets"] = list(experiment.secrets)
    if experiment.runtime is not None:
        frozen["runtime"] = experiment.runtime
    if experiment.extra_hosts:
        frozen["extra_hosts"] = list(experiment.extra_hosts)
    write(directory / "experiment.json", frozen)
    return frozen


def resolve_secrets(mappings, env_file=None):
    """Resolve declared secret mappings against a dotenv file."""
    if not mappings:
        return {}
    path = Path(env_file or DEFAULT_ENV_FILE).expanduser().resolve()
    values = {}
    try:
        text = path.read_text()
    except OSError as exc:
        raise Error(f"Cannot read credential file {path}: {exc.strerror}") from exc
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, separator, value = line.partition("=")
        if not separator:
            raise Error(f"{path}:{number}: expected KEY=VALUE")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    resolved = {}
    for mapping in mappings:
        destination, source = _secret_names(mapping, "secret")
        if source not in values:
            raise Error(f"Secret {source!r} is not defined in {path}")
        if destination in resolved:
            raise Error(f"Duplicate secret variable: {destination}")
        resolved[destination] = values[source]
    return resolved


def container_path(value):
    if not isinstance(value, str) or not value.startswith("/"):
        raise Error(f"Container target must be an absolute path: {value!r}")
    return posixpath.normpath(value)


def _text(value, field):
    if not isinstance(value, str) or not value:
        raise Error(f"{field} must be a non-empty string")
    return value


def _check_tag(image):
    name = image.rsplit("/", 1)[-1]
    if "@" not in name and (":" not in name or name.endswith(":")):
        raise Error(f"image must carry an explicit tag: {image!r}")


def _source(base, value, field):
    if not isinstance(value, str) or not value:
        raise Error(f"{field} must be a non-empty path string")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    try:
        path = path.resolve()
    except OSError as exc:
        raise Error(f"Cannot resolve {field} {value!r}: {exc}") from exc
    if not path.exists():
        raise Error(f"{field} does not exist: {path}")
    return path


def _file_override(value):
    if not isinstance(value, str):
        raise Error("--file expects <source>:<target>")
    source, separator, target = value.rpartition(":/")
    if not separator:
        raise Error(f"--file expects <source>:<absolute-target>: {value!r}")
    path = Path(source).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.exists():
        raise Error(f"--file source does not exist: {path}")
    return path, _target("/" + target, "--file target")


def _target(value, field):
    target = container_path(value)
    if target == "/":
        raise Error(f"{field} cannot be the container root")
    return target


def _require_file(path, field):
    if not path.is_file():
        raise Error(f"{field} must be a file: {path}")


def _list(value, field):
    if not isinstance(value, list):
        raise Error(f"{field} must be a list")
    return value


def _mapping(value, field):
    if not isinstance(value, dict):
        raise Error(f"{field} must be an object")
    return value


def _keys(item, allowed, field):
    if not isinstance(item, dict):
        raise Error(f"{field} must be an object")
    unknown = [key for key in item if key not in allowed]
    if unknown:
        raise Error(f"Unknown field(s) in {field}: {', '.join(unknown)}")


def _env_name(value, field):
    if not isinstance(value, str) or not ENV_NAME.match(value):
        raise Error(f"Invalid environment variable name in {field}: {value!r}")


def _secret_names(mapping, field):
    if not isinstance(mapping, str) or not mapping:
        raise Error(f"{field} must be a string")
    destination, separator, source = mapping.partition("=")
    if not separator:
        source = destination
    _env_name(destination, field)
    _env_name(source, field)
    return destination, source


def _extra_hosts(value):
    if value is None:
        return ()
    hosts = []
    if isinstance(value, dict):
        for host, address in value.items():
            if not isinstance(host, str) or not isinstance(address, str):
                raise Error("extra_hosts object values must be strings")
            hosts.append(f"{host}:{address}")
    elif isinstance(value, list):
        for item in value:
            if not isinstance(item, str) or ":" not in item or item.startswith(":"):
                raise Error(f"extra_hosts entries must be 'host:address' strings: {item!r}")
            hosts.append(item)
    else:
        raise Error("extra_hosts must be an object or a list")
    return tuple(hosts)


def _check_conflicts(files, mounts):
    targets = files + mounts
    for target in targets:
        for reserved in RESERVED_TARGETS:
            if _overlap(target, reserved):
                raise Error(f"Target path overlaps a reserved path ({reserved}): {target}")
    for index, target in enumerate(targets):
        for other in targets[index + 1:]:
            if _overlap(target, other):
                raise Error(f"Target paths overlap: {target} and {other}")


def _overlap(left, right):
    return left == right or left.startswith(right.rstrip("/") + "/") or right.startswith(left.rstrip("/") + "/")


def _copy(source, destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, destination, dirs_exist_ok=True)
    else:
        shutil.copy2(source, destination)


def _make_writable(path):
    path = Path(path)
    if not path.is_dir():
        os.chmod(path, path.stat().st_mode | 0o600)
        return
    for current, directories, names in os.walk(path):
        os.chmod(current, os.stat(current).st_mode | 0o700)
        for name in names:
            child = Path(current) / name
            if not child.is_symlink():
                os.chmod(child, os.stat(child).st_mode | 0o600)
