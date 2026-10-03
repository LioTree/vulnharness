"""Read a harness image contract. The host does not know the CLI inside."""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RESERVED_PREFIXES = ("/run/vulnharness", "/var/lib/vulnharness", "/root/.agents")
RESERVED_EXACT = {
    "/workspace/target",
    "/workspace/artifacts",
    "/var/lib/vulnharness/trajectory",
    "/run/vulnharness/secrets",
    "/run/vulnharness/prompt.md",
    "/root/.agents/skills",
}


@dataclass(frozen=True)
class HarnessFile:
    name: str
    path: str


@dataclass(frozen=True)
class HarnessTrace:
    name: str
    path: str
    kind: str = "dir"


@dataclass(frozen=True)
class CredentialSpec:
    name: str
    writeback: tuple[str, ...] = ()


@dataclass(frozen=True)
class AcpSpec:
    command: tuple[str, ...]


@dataclass(frozen=True)
class NativeSpec:
    command: tuple[str, ...]
    attach: tuple[str, ...]
    attach_write: tuple[str, ...]


@dataclass(frozen=True)
class HarnessManifest:
    id: str
    files: tuple[HarnessFile, ...]
    effort: bool
    version: str = ""
    skills_container: str = ""
    traces: tuple[HarnessTrace, ...] = ()
    contract: str = "v1"
    credentials: tuple[CredentialSpec, ...] = ()
    acp: AcpSpec | None = None
    auth_schema: str = ""
    mcp_recording: str = ""
    native: NativeSpec | None = None

    @property
    def requires(self) -> tuple[str, ...]:
        if self.contract in {"v2", "v3"}:
            return tuple(item.name for item in self.credentials)
        return tuple(item.name for item in self.files)


def _file_name(name: str) -> str:
    if (
        not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or name != Path(name).name
    ):
        raise ValueError(f"harness file name must be a file name, not a path: {name!r}")
    return name


def _container_path(path: str) -> str:
    if not path.startswith("/") or path.startswith("//") or "\n" in path or ".." in Path(path).parts:
        raise ValueError(f"harness file path must be an absolute container path: {path!r}")
    if path in RESERVED_EXACT or path.startswith(RESERVED_PREFIXES):
        raise ValueError(f"harness file path is reserved: {path}")
    return path


def _id(value: str) -> str:
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"harness.json id must be a name, not a path: {value!r}")
    return value


def _trace_name(name: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise ValueError(f"harness trace name must be a single segment: {name!r}")
    return name


def parse_manifest(data: Any) -> HarnessManifest:
    if not isinstance(data, dict):
        raise ValueError("harness.json must be an object")
    harness_id = _id(str(data.get("id") or ""))
    version = str(data.get("version") or "")
    skills = str(data.get("skills_container") or "")
    if skills:
        skills = _container_path(skills)
    raw_traces = data.get("traces", [])
    if not isinstance(raw_traces, list):
        raise ValueError("harness.json traces must be a list")
    traces: list[HarnessTrace] = []
    seen_traces: set[str] = set()
    for item in raw_traces:
        if not isinstance(item, dict):
            raise ValueError("harness.json traces entries must be objects")
        name = _trace_name(str(item.get("name") or ""))
        path = _container_path(str(item.get("path") or ""))
        kind = str(item.get("kind") or "dir")
        if kind not in {"dir", "file"}:
            raise ValueError(f"harness trace kind must be dir or file: {kind!r}")
        if name in seen_traces:
            raise ValueError(f"duplicate harness trace: {name}")
        seen_traces.add(name)
        traces.append(HarnessTrace(name=name, path=path, kind=kind))
    raw_files = data.get("files", [])
    if not isinstance(raw_files, list):
        raise ValueError("harness.json files must be a list")
    files: list[HarnessFile] = []
    seen_names: set[str] = set()
    seen_paths: set[str] = set()
    for item in raw_files:
        if not isinstance(item, dict):
            raise ValueError("harness.json files entries must be objects")
        name = _file_name(str(item.get("name") or ""))
        path = _container_path(str(item.get("path") or ""))
        if name in seen_names or path in seen_paths:
            raise ValueError(f"duplicate harness file: {name} -> {path}")
        seen_names.add(name)
        seen_paths.add(path)
        files.append(HarnessFile(name=name, path=path))
    effort = data.get("effort", False)
    if not isinstance(effort, bool):
        raise ValueError("harness.json effort must be a boolean")
    contract = str(data.get("contract") or "v1")
    if contract not in {"v1", "v2", "v3"}:
        raise ValueError(f"unsupported harness contract: {contract!r}")
    credentials: list[CredentialSpec] = []
    auth_schema = str(data.get("auth_schema") or "")
    if auth_schema not in {"", "vulnharness.auth/v1"}:
        raise ValueError(f"unsupported authentication schema: {auth_schema}")
    raw_credentials = data.get("credentials", [])
    if not isinstance(raw_credentials, list):
        raise ValueError("harness.json credentials must be a list")
    for item in raw_credentials:
        if not isinstance(item, dict):
            raise ValueError("harness.json credentials entries must be objects")
        name = _file_name(str(item.get("name") or ""))
        writeback = item.get("writeback") or []
        if not isinstance(writeback, list) or any(not isinstance(field, str) for field in writeback):
            raise ValueError(f"credential {name} writeback must be a list of fields")
        credentials.append(CredentialSpec(name=name, writeback=tuple(writeback)))
    if auth_schema and (len(credentials) != 1 or credentials[0].name != "auth.json" or credentials[0].writeback):
        raise ValueError("unified API-key authentication requires only auth.json and no credential writeback")
    mcp_recording = str(data.get("mcp_recording") or "")
    if mcp_recording not in {"", "relay-v1"}:
        raise ValueError(f"unsupported MCP recording: {mcp_recording}")
    acp = None
    raw_acp = data.get("acp")
    if raw_acp is not None:
        if not isinstance(raw_acp, dict) or not isinstance(raw_acp.get("command"), list):
            raise ValueError("harness.json acp.command must be a list")
        command = tuple(str(part) for part in raw_acp["command"])
        if not command or any(not part or any(ord(char) < 32 for char in part) for part in command):
            raise ValueError("harness.json acp.command is empty or unsafe")
        acp = AcpSpec(command=command)
    native = None
    if contract == "v3":
        value = data.get("native")
        if not isinstance(value, dict) or acp is not None:
            raise ValueError("native contract requires native commands, without ACP")
        commands = []
        for key in ("command", "attach", "attach_write"):
            command = value.get(key)
            if not isinstance(command, list) or not command or any(not isinstance(part, str) or not part or any(ord(c) < 32 for c in part) for part in command):
                raise ValueError(f"unsafe or missing native.{key}")
            commands.append(tuple(command))
        native = NativeSpec(*commands)
    if contract in {"v2", "v3"}:
        if files:
            raise ValueError("v2 harness.json must not mount host behavior files")
        if not credentials:
            raise ValueError("v2 harness.json needs credentials")
        if contract == "v2" and acp is None:
            raise ValueError("v2 harness.json needs an acp command")
    return HarnessManifest(
        id=harness_id,
        files=tuple(files),
        effort=effort,
        version=version,
        skills_container=skills,
        traces=tuple(traces),
        contract=contract,
        credentials=tuple(credentials),
        acp=acp,
        auth_schema=auth_schema,
        mcp_recording=mcp_recording,
        native=native,
    )


def _container_id(stdout: str) -> str:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise SystemExit("error: docker create returned no container id")
    return lines[-1]


def read_manifest(image: str) -> HarnessManifest:
    """Read /opt/vulnharness/harness.json without running the image entrypoint."""
    create = subprocess.run(
        ["docker", "create", image],
        capture_output=True,
        text=True,
    )
    if create.returncode != 0:
        detail = (create.stderr or create.stdout).strip()
        raise SystemExit(f"error: cannot read harness image {image}: {detail}")
    cid = _container_id(create.stdout)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "harness.json"
            copied = subprocess.run(
                ["docker", "cp", f"{cid}:/opt/vulnharness/harness.json", str(dest)],
                capture_output=True,
                text=True,
            )
            if copied.returncode != 0 or not dest.is_file():
                raise SystemExit(
                    f"error: {image} is not a vulnharness harness image "
                    "(missing /opt/vulnharness/harness.json)"
                )
            try:
                data = json.loads(dest.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"error: {image} harness.json is not valid JSON") from exc
            try:
                return parse_manifest(data)
            except ValueError as exc:
                raise SystemExit(f"error: {image} harness.json: {exc}") from exc
    finally:
        subprocess.run(["docker", "rm", cid], capture_output=True, text=True)
