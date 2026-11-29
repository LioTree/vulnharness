import copy
import re
from pathlib import Path

from .util import Error, read


def require(condition, message):
    if not condition:
        raise Error(message)


def source(value, label):
    require(isinstance(value, dict), f"{label}.source must be an object")
    if value.get("type") == "npm":
        require(bool(value.get("package")), f"{label}: npm package is required")
        require(bool(re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?", value.get("version", ""))),
                f"{label}: npm version must be exact (for example 1.0.0)")
    elif value.get("type") == "git":
        require(bool(value.get("url")), f"{label}: Git URL is required")
        require(bool(re.fullmatch(r"[a-fA-F0-9]{40}", value.get("commit", ""))),
                f"{label}: Git commit must be a full 40-character commit")
    else:
        raise Error(f"{label}: source.type must be npm or git")


def inside_path(value, label):
    require(isinstance(value, str) and not Path(value).is_absolute() and ".." not in Path(value).parts,
            f"{label} must be a relative path inside the source")


def load(path, *, prompt=None, agents=None):
    path = Path(path).expanduser().resolve()
    config = read(path)
    require(config.get("schema") == "vulnharness.experiment-file/v1", "Expected schema vulnharness.experiment-file/v1")
    require(bool(config.get("image")), "image is required")
    models = config.get("models", {})
    require(isinstance(models, dict) and isinstance(models.get("main"), dict), "models.main is required")
    roles = models.get("roles", {})
    require(not set(roles) - {"subagent"}, "Only models.roles.subagent is supported")
    providers = config.get("providers", {})
    for name, provider in providers.items():
        require(bool(re.fullmatch(r"[A-Za-z0-9_-]+", name)), f"Invalid provider name: {name}")
        require(provider.get("wire") in ("responses", "chat_completions", "generate_content"),
                f"providers.{name}.wire must be responses, chat_completions, or generate_content")
        require(bool(provider.get("base_url")), f"providers.{name}.base_url is required")
    for role, model in [("main", models["main"]), *roles.items()]:
        require(bool(model.get("model")), f"models.{role}.model is required")
        if "effort" in model:
            require(model["effort"] in ("off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"), f"Invalid effort for {role}")
        capacity = model.get("capacity", {})
        if "context_tokens" in capacity:
            require(type(capacity["context_tokens"]) is int and capacity["context_tokens"] > 0, f"Invalid context_tokens for {role}")
    inputs = {}
    for field, override in (("prompt_file", prompt), ("agents_file", agents)):
        value = override if override is not None else config.get(field)
        if field == "agents_file" and value is None:
            continue
        require(isinstance(value, (str, Path)) and bool(str(value)), f"{field} is required")
        selected = Path(value).expanduser()
        selected = (selected if override is not None else path.parent / selected).resolve()
        require(selected.is_file(), f"{field} not found: {selected}")
        config[field] = str(selected)
        inputs[field] = selected.read_bytes()
    for index, skill in enumerate(config.get("skills", [])):
        source(skill.get("source"), f"skills[{index}]")
        inside_path(skill.get("path", "."), f"skills[{index}].path")
    names = set()
    for server in config.get("mcp", {}).get("servers", []):
        name = server.get("name", "")
        require(bool(re.fullmatch(r"[A-Za-z0-9_-]+", name)), f"Invalid MCP server name: {name}")
        require(name.replace("-", "_") not in names, f"Duplicate MCP server name: {name}")
        names.add(name.replace("-", "_"))
        source(server.get("source"), f"mcp.{name}")
        if server["source"]["type"] == "git":
            inside_path(server["source"].get("entry", "."), f"mcp.{name}.source.entry")
            require(bool(server.get("command")), f"mcp.{name}.command is required for Git sources")
        for stage in ("prepare", "check"):
            for command in server.get(stage, []):
                require(isinstance(command, list) and bool(command) and all(isinstance(x, str) for x in command),
                        f"mcp.{name}.{stage} must be a list of argv arrays")
    environment = config.get("environment", {})
    for mount in environment.get("mounts", []):
        require(isinstance(mount, dict) and bool(mount.get("source")) and bool(mount.get("target")), "environment.mounts requires source and target")
        target = Path(mount["target"])
        require(target.is_absolute(), "Extra mount target must be absolute")
        reserved = [Path("/workspace/target"), Path("/workspace/artifacts"), Path("/workspace/AGENTS.md"), Path("/vh")]
        require(all(target != x and target not in x.parents and x not in target.parents for x in reserved),
                f"Extra mount overlaps a managed path: {target}")
    return copy.deepcopy(config), inputs["prompt_file"], inputs.get("agents_file")


def auth(path, config):
    # Never read historical user Harness configuration or migrate credentials implicitly.
    value = read(path)
    require(value.get("schema") == "vulnharness.auth/v1", f"{path}: expected vulnharness.auth/v1; supply an auth/v1 file with --auth")
    providers = value.get("providers", {})
    selected = {}
    for name in config.get("providers", {}):
        item = providers.get(name)
        require(isinstance(item, dict) and item.get("type") == "api_key" and bool(item.get("key")), f"Missing auth/v1 API key for provider {name}")
        selected[name] = {"type": "api_key", "key": item["key"]}
    return {"schema": "vulnharness.auth/v1", "providers": selected}
