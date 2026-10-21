"""Generate a per-run compose file. Users do not maintain docker-compose.yaml."""

from __future__ import annotations

import json
import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.harness import HarnessFile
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


RESERVED_EXACT = {
    "/workspace",
    "/workspace/target",
    "/workspace/AGENTS.md",
    "/workspace/artifacts",
    "/var/lib/vulnharness/trajectory",
    "/run/vulnharness/secrets",
    "/run/vulnharness/prompt.md",
    "/root/.agents/skills",
}
RESERVED_PREFIXES = ("/run/vulnharness", "/var/lib/vulnharness", "/root/.agents")


def _overlaps(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def assert_mount_allowed(target: str) -> None:
    if target.startswith("//"):
        raise ValueError(f"mount target has a non-canonical double slash: {target}")
    if not target.startswith("/"):
        raise ValueError(f"mount target must be absolute: {target}")
    normalized = posixpath.normpath(target)
    if normalized == "/":
        raise ValueError("mount target may not be the filesystem root")
    if normalized in RESERVED_EXACT or normalized.startswith(RESERVED_PREFIXES):
        raise ValueError(f"mount target is reserved: {target}")
    # A nested mount would hide part of the target or the task contract
    # while the recorded tree digest still describes the whole object.
    for reserved in ("/workspace/target", "/workspace/AGENTS.md"):
        if normalized.startswith(reserved + "/") or reserved.startswith(normalized + "/"):
            raise ValueError(f"mount target overlaps reserved path: {target}")


def _literal(value: str) -> str:
    """Compose interpolates values even in JSON; these inputs are literal."""
    return value.replace("$", "$$")


def _bind(
    source: Path,
    target: str,
    *,
    read_only: bool,
    create_host_path: bool,
) -> dict[str, Any]:
    return {
        "type": "bind",
        "source": _literal(str(source)),
        "target": _literal(target),
        "read_only": read_only,
        "bind": {"create_host_path": create_host_path},
    }


def render_compose(
    home: Home,
    ref: RunRef,
    *,
    image: str,
    profile: Path,
    skill_checkouts: list[Path] | tuple[Path, ...] = (),
    files: tuple[HarnessFile, ...] | list[HarnessFile] = (),
    task: str | None = None,
    prompt_file: Path | None = None,
    mounts: list[ExtraMount] | None = None,
    config: dict[str, Any] | None = None,
    model: str | None = None,
    effort: str | None = None,
    experiment_file: Path | None = None,
    mcp_dir: Path | None = None,
    credential_dir: Path | None = None,
    target_mount: Path | None = None,
    agents_path: Path | None = None,
) -> str:
    cfg = config or home.load_config()
    runtime = str(cfg.get("runtime") or "sysbox-runc")
    hosts = [str(h) for h in (cfg.get("extra_hosts") or [])]
    extra = mounts if mounts is not None else mounts_from_config(home, cfg)
    store_root = (home.root / "targets").resolve()
    for mount in extra:
        assert_mount_allowed(mount.target)
        source = mount.source.resolve()
        if _overlaps(source, store_root):
            raise ValueError(f"extra mount may not expose the target store: {mount.source}")
        if target_mount is not None and _overlaps(source, target_mount.resolve()):
            raise ValueError("an extra mount may not alias the target snapshot")
    for item in files:
        assert_mount_allowed(item.path)

    service = {
        "image": _literal(image),
        "runtime": _literal(runtime),
        "container_name": _literal(ref.project),
    }
    if hosts:
        service["extra_hosts"] = [_literal(host) for host in hosts]
    env = {"VULNHARNESS_TMUX_SESSION": "vulnharness"}
    if model:
        env["VULNHARNESS_MODEL"] = _literal(model)
    if effort:
        env["VULNHARNESS_EFFORT"] = _literal(effort)
    if prompt_file is not None:
        env["VULNHARNESS_PROMPT_FILE"] = "/run/vulnharness/prompt.md"
    service["environment"] = env
    volumes = []
    secrets_source = credential_dir if credential_dir is not None else profile
    volumes.append(
        _bind(secrets_source, "/run/vulnharness/secrets", read_only=credential_dir is not None, create_host_path=False)
    )
    for item in files:
        volumes.append(
            _bind(profile / item.name, item.path, read_only=False, create_host_path=False)
        )
    for checkout in skill_checkouts:
        volumes.append(
            _bind(
                checkout,
                f"/root/.agents/skills/{checkout.name}",
                read_only=True,
                create_host_path=False,
            )
        )
    if prompt_file is not None:
        volumes.append(
            _bind(
                prompt_file,
                "/run/vulnharness/prompt.md",
                read_only=True,
                create_host_path=False,
            )
        )
    if experiment_file is not None:
        volumes.append(
            _bind(
                experiment_file,
                "/run/vulnharness/experiment.json",
                read_only=True,
                create_host_path=False,
            )
        )
    if mcp_dir is not None:
        volumes.append(
            _bind(
                mcp_dir,
                "/run/vulnharness/mcp",
                read_only=True,
                create_host_path=False,
            )
        )
    for mount in extra:
        volumes.append(
            _bind(mount.source, mount.target, read_only=mount.read_only, create_host_path=False)
        )
    volumes.append(_bind(target_mount or ref.target, "/workspace/target", read_only=True, create_host_path=False))
    if agents_path is not None:
        volumes.append(_bind(agents_path, "/workspace/AGENTS.md", read_only=True, create_host_path=False))
    volumes.append(
        _bind(
            ref.run_dir / "artifacts",
            "/workspace/artifacts",
            read_only=False,
            create_host_path=True,
        )
    )
    volumes.append(
        _bind(
            ref.run_dir / "trajectory",
            "/var/lib/vulnharness/trajectory",
            read_only=False,
            create_host_path=True,
        )
    )
    service["volumes"] = volumes
    # JSON is a Compose-supported YAML subset. Keep the historical filename so
    # existing run lookup and docker compose -f paths remain compatible.
    return json.dumps({"name": _literal(ref.project), "services": {"vulnharness": service}}, indent=2) + "\n"


def write_compose(
    home: Home,
    ref: RunRef,
    *,
    image: str,
    profile: Path,
    skill_checkouts: list[Path] | tuple[Path, ...] = (),
    files: tuple[HarnessFile, ...] | list[HarnessFile] = (),
    task: str | None = None,
    mounts: list[ExtraMount] | None = None,
    config: dict | None = None,
    model: str | None = None,
    effort: str | None = None,
    experiment_file: Path | None = None,
    mcp_dir: Path | None = None,
    credential_dir: Path | None = None,
    target_mount: Path | None = None,
    agents_path: Path | None = None,
) -> Path:
    ref.engine_dir.mkdir(parents=True, exist_ok=True)
    ref.run_dir.mkdir(parents=True, exist_ok=True)
    (ref.run_dir / "artifacts").mkdir(exist_ok=True)
    (ref.run_dir / "trajectory").mkdir(exist_ok=True)
    profile.mkdir(parents=True, exist_ok=True)
    prompt_file = None
    if task:
        prompt_file = ref.engine_dir / "prompt.md"
        text = task if task.endswith("\n") else task + "\n"
        prompt_file.write_text(text, encoding="utf-8")
    rendered = render_compose(
        home,
        ref,
        image=image,
        profile=profile,
        skill_checkouts=skill_checkouts,
        files=files,
        task=task,
        prompt_file=prompt_file,
        mounts=mounts,
        config=config,
        model=model,
        effort=effort,
        experiment_file=experiment_file,
        mcp_dir=mcp_dir,
        credential_dir=credential_dir,
        target_mount=target_mount,
        agents_path=agents_path,
    )
    ref.compose_file.write_text(rendered, encoding="utf-8")
    return ref.compose_file
