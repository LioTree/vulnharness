"""Generate a per-run compose file. Users do not maintain docker-compose.yaml."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.home import Home
from cli.run_store import RunRef


@dataclass(frozen=True)
class ExtraMount:
    source: Path
    target: str
    read_only: bool

    def as_record(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "target": self.target,
            "read_only": self.read_only,
        }


def parse_mount(spec: str) -> ExtraMount:
    """Parse SOURCE[:TARGET][:ro|:rw]. Default dest is /workspace/<basename>, mode ro."""
    raw = (spec or "").strip()
    if not raw:
        raise ValueError("empty --mount spec")
    parts = raw.split(":")
    mode = "ro"
    if parts[-1] in {"ro", "rw"}:
        mode = parts[-1]
        parts = parts[:-1]
    if not parts or not parts[0]:
        raise ValueError(f"invalid --mount spec: {spec!r}")
    source = Path(parts[0]).expanduser().resolve()
    if len(parts) == 1:
        dest = f"/workspace/{source.name}"
    elif len(parts) == 2 and parts[1]:
        dest = parts[1]
    else:
        raise ValueError(f"invalid --mount spec: {spec!r}")
    if not dest.startswith("/"):
        raise ValueError(f"mount target must be absolute: {dest}")
    if not source.exists():
        raise FileNotFoundError(f"mount source not found: {source}")
    return ExtraMount(source=source, target=dest, read_only=mode == "ro")


def mount_from_record(data: Any) -> ExtraMount:
    if isinstance(data, str):
        return parse_mount(data)
    if not isinstance(data, dict):
        raise ValueError(f"invalid mount record: {data!r}")
    source = Path(str(data.get("source") or "")).expanduser().resolve()
    dest = str(data.get("target") or "")
    if not dest.startswith("/") or not source.exists():
        raise FileNotFoundError(f"mount source not found: {source}")
    ro = data.get("read_only")
    if ro is None:
        ro = True
    return ExtraMount(source=source, target=dest, read_only=bool(ro))


def mounts_from_config(home: Home, config: dict[str, Any] | None = None) -> list[ExtraMount]:
    cfg = config or home.load_config()
    out: list[ExtraMount] = []
    for item in cfg.get("mounts") or []:
        out.append(mount_from_record(item))
    return out


def _yaml_str(value: str) -> str:
    if value == "":
        return '""'
    if any(ch in value for ch in ":{}[]#&*!|>'\"%@`\n") or value.strip() != value:
        return json_quote(value)
    return value


def json_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _bind(
    source: Path,
    target: str,
    *,
    read_only: bool,
    create_host_path: bool,
) -> str:
    ro = "true" if read_only else "false"
    create = "true" if create_host_path else "false"
    return (
        "            - type: bind\n"
        f"              source: {_yaml_str(str(source))}\n"
        f"              target: {target}\n"
        f"              read_only: {ro}\n"
        "              bind:\n"
        f"                  create_host_path: {create}\n"
    )


def render_compose(
    home: Home,
    ref: RunRef,
    *,
    task: str | None = None,
    mounts: list[ExtraMount] | None = None,
    config: dict[str, Any] | None = None,
    settings_path: Path | None = None,
    pi_model: str | None = None,
    pi_thinking: str | None = None,
) -> str:
    cfg = config or home.load_config()
    image = str(cfg.get("image") or "vulnharness-docker")
    runtime = str(cfg.get("runtime") or "sysbox-runc")
    hosts = [str(h) for h in (cfg.get("extra_hosts") or [])]
    skills = home.skills_dir(cfg)
    extra = mounts if mounts is not None else mounts_from_config(home, cfg)
    settings = settings_path or home.pi_path("settings.json")

    lines = [
        f"name: {ref.project}\n",
        "services:\n",
        "    vulnharness:\n",
        f"        image: {_yaml_str(image)}\n",
        f"        runtime: {_yaml_str(runtime)}\n",
        f"        container_name: {ref.project}\n",
    ]
    if hosts:
        lines.append("        extra_hosts:\n")
        for host in hosts:
            lines.append(f"            - {_yaml_str(host)}\n")
    env: list[tuple[str, str]] = []
    if task:
        env.append(("TASK", task))
    if pi_model:
        env.append(("VULNHARNESS_PI_MODEL", pi_model))
    if pi_thinking:
        env.append(("VULNHARNESS_PI_THINKING", pi_thinking))
    if env:
        lines.append("        environment:\n")
        for key, value in env:
            lines.append(f"            - {key}={_yaml_str(value)}\n")
    lines.append("        volumes:\n")
    lines.append(_bind(settings, "/root/.pi/agent/settings.json", read_only=True, create_host_path=False))
    for name, dest in (
        ("models.json", "/root/.pi/agent/models.json"),
        ("auth.json", "/root/.pi/agent/auth.json"),
        ("web-search.json", "/root/.pi/web-search.json"),
    ):
        lines.append(
            _bind(home.pi_path(name), dest, read_only=True, create_host_path=False)
        )
    lines.append(_bind(skills, "/root/.pi/agent/skills", read_only=True, create_host_path=False))
    for mount in extra:
        lines.append(
            _bind(mount.source, mount.target, read_only=mount.read_only, create_host_path=False)
        )
    lines.append(_bind(ref.target, "/workspace/target", read_only=True, create_host_path=False))
    lines.append(
        _bind(ref.run_dir, "/workspace/artifacts", read_only=False, create_host_path=True)
    )
    return "".join(lines)


def write_compose(
    home: Home,
    ref: RunRef,
    *,
    task: str | None = None,
    mounts: list[ExtraMount] | None = None,
    settings_path: Path | None = None,
    pi_model: str | None = None,
    pi_thinking: str | None = None,
) -> Path:
    ref.engine_dir.mkdir(parents=True, exist_ok=True)
    ref.run_dir.mkdir(parents=True, exist_ok=True)
    text = render_compose(
        home,
        ref,
        task=task,
        mounts=mounts,
        settings_path=settings_path,
        pi_model=pi_model,
        pi_thinking=pi_thinking,
    )
    ref.compose_file.write_text(text, encoding="utf-8")
    return ref.compose_file
