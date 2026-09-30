from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from cli.experiment import SCHEMA, models_document, pin_mcp
from cli.compose_gen import write_compose
from cli.harness import read_manifest
from cli.home import Home
from cli.run_store import resolve_run_ref

IMAGES = {
    "pi": os.environ.get("VULNHARNESS_PI_TAG", "vulnharness-pi:0.85.1"),
    "codex": os.environ.get("VULNHARNESS_CODEX_TAG", "vulnharness-codex:0.144.1"),
    "opencode": os.environ.get("VULNHARNESS_OPENCODE_TAG", "vulnharness-opencode:1.18.32"),
}
V2_IMAGES = {
    "pi": os.environ.get("VULNHARNESS_PI_V2_TAG", "vulnharness-pi:0.85.1-v2-r1"),
    "codex": os.environ.get("VULNHARNESS_CODEX_V2_TAG", "vulnharness-codex:0.145.0-acp1.1.9-r2"),
    "opencode": os.environ.get("VULNHARNESS_OPENCODE_V2_TAG", "vulnharness-opencode:1.18.32-v2-r1"),
}
CODEX_FACADE_IMAGE = os.environ.get("VULNHARNESS_CODEX_FACADE_TAG", "vulnharness-codex:0.145.0-v2")
ENABLED = os.environ.get("VULNHARNESS_DOCKER_INTEGRATION") == "1"


@unittest.skipUnless(ENABLED, "set VULNHARNESS_DOCKER_INTEGRATION=1 to use local Docker images")
class DockerIntegrationTest(unittest.TestCase):
    def test_shipped_images_contract_and_compose_are_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for harness, image in IMAGES.items():
                with self.subTest(harness=harness):
                    inspect = subprocess.run(
                        ["docker", "image", "inspect", image], capture_output=True, text=True
                    )
                    if inspect.returncode != 0:
                        self.skipTest(f"local image is not available: {image}")
                    manifest = read_manifest(image)
                    self.assertEqual(manifest.id, harness)
                    home = Home(root / f"home-{harness}")
                    target = root / f"target-{harness}"
                    target.mkdir()
                    profile = home.profile_dir(manifest.id)
                    profile.mkdir(parents=True)
                    for name in manifest.requires:
                        (profile / name).write_text("{}\n", encoding="utf-8")
                    ref = resolve_run_ref(
                        home,
                        target=target,
                        run_id="integration",
                        fresh=True,
                        condition_id="integration",
                    )
                    write_compose(
                        home,
                        ref,
                        image=image,
                        profile=profile,
                        files=manifest.files,
                        config={"runtime": "sysbox-runc", "extra_hosts": [], "mounts": []},
                        model="integration/model",
                    )
                    config = subprocess.run(
                        ["docker", "compose", "-f", str(ref.compose_file), "config", "--services"],
                        cwd=ref.engine_dir,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(config.returncode, 0, config.stderr)
                    self.assertEqual(config.stdout.strip(), "vulnharness")

    def test_codex_image_adapts_only_the_matching_provider_model(self) -> None:
        image = IMAGES["codex"]
        inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
        if inspect.returncode != 0:
            self.skipTest(f"local image is not available: {image}")
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.toml"
            config.write_text('model_provider = "grok-oauth"\n', encoding="utf-8")
            command = [
                "docker", "run", "--rm", "-v", f"{config}:/tmp/codex-config.toml:ro",
                "--entrypoint", "python3", image, "/opt/vulnharness/codex_model.py",
            ]
            translated = subprocess.run(
                [*command, "grok-oauth/grok-4.6", "/tmp/codex-config.toml"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(translated.returncode, 0, translated.stderr)
            self.assertEqual(translated.stdout.strip(), "grok-4.6")
            mismatch = subprocess.run(
                [*command, "other/grok-4.6", "/tmp/codex-config.toml"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("does not match", mismatch.stderr)

    def test_all_adapters_resume_saved_session_without_initial_prompt_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shims = root / "bin"
            shims.mkdir()
            tmux = shims / "tmux"
            tmux.write_text(
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  has-session) test -e \"$TMUX_STATE\" ;;\n"
                "  new-session) touch \"$TMUX_STATE\"; printf '%s\\n' \"$@\" >> \"$TMUX_LOG\" ;;\n"
                "  kill-session) rm -f \"$TMUX_STATE\" ;;\n"
                "  *) exit 2 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            tmux.chmod(0o755)
            codex_config = root / "codex-config.toml"
            codex_config.write_text('model_provider = "grok-oauth"\n', encoding="utf-8")

            for harness, image in IMAGES.items():
                with self.subTest(harness=harness):
                    inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
                    if inspect.returncode != 0:
                        self.skipTest(f"local image is not available: {image}")
                    runtime = root / harness
                    trajectory = runtime / "trajectory"
                    command_dir = runtime / "launch"
                    trajectory.mkdir(parents=True)
                    command_dir.mkdir()
                    (trajectory / ".vulnharness-initial-prompt-started").write_text("\n")
                    (command_dir / "first-prompt.md").write_text("DO NOT REPLAY THIS INITIAL PROMPT\n")
                    command_name = {"pi": "leader-command.sh", "codex": "command.sh", "opencode": "command.sh"}[harness]
                    docker_args = [
                            "docker", "run", "--rm", "--runtime", "sysbox-runc",
                            "-v", f"{trajectory}:/var/lib/vulnharness/trajectory",
                            "-v", f"{command_dir}:/tmp/vulnharness-launch",
                            "-v", f"{shims}:/tmp/test-bin:ro",
                            "-e", "PATH=/tmp/test-bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                            "-e", "WORKSPACE_ROOT=/workspace",
                            "-e", "VULNHARNESS_RUNTIME_DIR=/tmp/vulnharness-launch",
                            "-e", "VULNHARNESS_PROMPT_FILE=/tmp/vulnharness-launch/first-prompt.md",
                            "-e", "VULNHARNESS_MODEL=grok-oauth/grok-4.6",
                            "-e", "VULNHARNESS_EFFORT=xhigh",
                            "-e", "VULNHARNESS_RUN_META_DIR=",
                            "-e", f"TMUX_STATE=/tmp/vulnharness-launch/tmux-state",
                            "-e", f"TMUX_LOG=/tmp/vulnharness-launch/tmux.log",
                    ]
                    if harness == "codex":
                        docker_args.extend(["-v", f"{codex_config}:/root/.codex/config.toml:ro"])
                    docker_args.extend([
                            "--entrypoint", "/bin/bash", image,
                            "-c",
                            "mkdir -p /root/.agents/skills /root/.codex/state "
                            "/root/.local/share/opencode /root/.local/state/opencode "
                            "/root/.config/opencode /var/lib/vulnharness/trajectory; "
                            "timeout --signal=TERM --kill-after=1 0.5 /opt/vulnharness/launch.sh",
                        ])
                    run = subprocess.run(
                        docker_args,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertIn(run.returncode, (0, 124), run.stderr + run.stdout)
                    command = command_dir / command_name
                    self.assertTrue(command.is_file(), run.stderr + run.stdout)
                    contents = command.read_text(encoding="utf-8")
                    self.assertNotIn("DO NOT REPLAY THIS INITIAL PROMPT", contents)
                    if harness == "pi":
                        self.assertIn("pi --approve --name vulnharness", contents)
                        self.assertIn("--continue", contents)
                        self.assertIn("--model grok-oauth/grok-4.6", contents)
                    elif harness == "codex":
                        self.assertIn("resume --last", contents)
                        self.assertNotIn("exec --skip-git-repo-check", contents)
                        self.assertIn("-m grok-4.6", contents)
                        self.assertNotIn("grok-oauth/grok-4.6", contents)
                    else:
                        self.assertIn("opencode --continue --pure --auto", contents)
                        self.assertNotIn("opencode run", contents)
                        self.assertIn("grok-oauth/grok-4.6", contents)

    def test_v2_experiment_compiles_in_each_local_image_without_network(self) -> None:
        self._compile_without_network(V2_IMAGES)

    def test_codex_facade_image_still_compiles_mcp_servers(self) -> None:
        self._compile_without_network({"codex": CODEX_FACADE_IMAGE})

    def _compile_without_network(self, images: dict[str, str]) -> None:
        probe = Path(__file__).resolve().parents[2] / "mcp" / "probe.py"
        probe_bytes = probe.read_bytes()
        mcp = pin_mcp(
            {
                "servers": [
                    {
                        "name": "probe",
                        "command": "python3",
                        "args": ["/run/vulnharness/mcp/probe.py"],
                        "content_sha256": hashlib.sha256(probe_bytes).hexdigest(),
                        "env": [
                            {
                                "name": "VULNHARNESS_MCP_LOG",
                                "value": "/var/lib/vulnharness/trajectory/mcp-probe.jsonl",
                            }
                        ],
                        "tools": [
                            {
                                "name": "vulnharness_probe",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "nonce": {
                                            "type": "string",
                                            "description": "Caller-supplied nonce",
                                        }
                                    },
                                    "required": ["nonce"],
                                    "additionalProperties": False,
                                },
                            }
                        ],
                    }
                ]
            }
        )
        models = models_document(
            "grok-oauth/grok-4.6",
            "low",
            {"subagent": {"id": "grok-oauth/grok-4.7", "effort": "high", "required": True}},
        )
        verify_source = """\
import json, sys, tomllib
from pathlib import Path
harness = sys.argv[1]
if harness == "pi":
    model_config = json.loads(Path("/root/.pi/agent/models.json").read_text())
    models = model_config["providers"]["grok-oauth"]["models"]
    assert {item["id"] for item in models} == {"grok-4.6", "grok-4.7"}
    role = Path("/root/.pi/agent/agents/vulnharness-role.md").read_text()
    assert "model: grok-oauth/grok-4.7:high" in role
elif harness == "codex":
    config = tomllib.loads(Path("/root/.codex/config.toml").read_text())
    assert config["model_provider"] == "grok-oauth"
    assert config["model"] == "grok-4.6" and config["model_reasoning_effort"] == "low"
    assert config["agents"]["default_subagent_model"] == "grok-4.7"
    assert config["agents"]["default_subagent_reasoning_effort"] == "high"
    registration = json.loads(Path("/opt/vulnharness/harness.json").read_text()).get("mcp_registration")
    if registration == "acp-session":
        assert "mcp_servers" not in config
    else:
        assert config["mcp_servers"]["probe"]["command"] == "python3"
    catalog = json.loads(Path("/root/.codex/vulnharness-models.json").read_text())
    assert {item["slug"] for item in catalog["models"]} == {"grok-4.6", "grok-4.7"}
elif harness == "opencode":
    config = json.loads(Path("/root/.config/opencode/opencode.json").read_text())
    assert config["provider"]["grok-oauth"]["models"].keys() == {"grok-4.6", "grok-4.7"}
    assert config["agent"]["build"] == {"model": "grok-oauth/grok-4.6", "variant": "low"}
    assert config["agent"]["subagent"]["model"] == "grok-oauth/grok-4.7"
    assert config["agent"]["subagent"]["variant"] == "high"
else:
    raise AssertionError(harness)
policy = json.loads(Path("/var/lib/vulnharness/trajectory/adapter-policy.json").read_text())
assert policy["harness"] == harness
assert policy["behavior"] == "image-native-not-a-condition-factor"
print("offline-native-config-ok " + harness)
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_config = root / "run-config"
            secrets_dir = run_config / "secrets"
            secrets_dir.mkdir(parents=True)
            (secrets_dir / "auth.json").write_text(
                json.dumps(
                    {
                        "schema": "vulnharness.auth/v1",
                        "providers": {"grok-oauth": {"type": "api_key", "key": "offline-dummy-not-a-credential"}},
                    }
                ),
                encoding="utf-8",
            )
            experiment_path = root / "experiment.json"
            experiment_path.write_text(
                json.dumps(
                    {
                        "schema": SCHEMA,
                        "image": "unittest-image",
                        "models": models,
                        "mcp": mcp,
                        "providers": {
                            "grok-oauth": {
                                "base_url": "http://offline.invalid/v1",
                                "wire": "responses",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            (run_config / "experiment.json").write_bytes(experiment_path.read_bytes())
            verify_path = root / "verify.py"
            verify_path.write_text(verify_source, encoding="utf-8")
            for harness, image in images.items():
                with self.subTest(harness=harness, image=image):
                    inspect = subprocess.run(
                        ["docker", "image", "inspect", image], capture_output=True, text=True
                    )
                    if inspect.returncode != 0:
                        self.skipTest(f"local V2 image is not available: {image}")
                    trajectory = root / f"trajectory-{harness}"
                    trajectory.mkdir()
                    command = [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        "none",
                        "-v",
                        f"{run_config}:/run/vulnharness:ro",
                        "--mount",
                        f"type=bind,src={trajectory},dst=/var/lib/vulnharness/trajectory",
                        "--mount",
                        f"type=bind,src={verify_path},dst=/tmp/verify.py,readonly",
                        "--entrypoint",
                        "/bin/sh",
                        image,
                        "-c",
                        f"python3 /opt/vulnharness/cli/adapters/compile_entry.py && python3 /tmp/verify.py {harness}",
                    ]
                    result = subprocess.run(command, capture_output=True, text=True, timeout=45)
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    self.assertIn(f"offline-native-config-ok {harness}", result.stdout)
                    self.assertNotIn("offline-dummy-not-a-credential", result.stdout + result.stderr)


    def test_codex_acp_handshake_uses_request_mcp_without_network(self) -> None:
        image = V2_IMAGES["codex"]
        inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
        if inspect.returncode != 0:
            self.skipTest(f"local V2 image is not available: {image}")
        probe = Path(__file__).resolve().parents[2] / "mcp" / "probe.py"
        name = f"vh-codex-acp-handshake-{os.getpid()}"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_config = root / "run-config"
            secrets = run_config / "secrets"
            secrets.mkdir(parents=True)
            (secrets / "auth.json").write_text(
                json.dumps(
                    {
                        "schema": "vulnharness.auth/v1",
                        "providers": {"grok-oauth": {"type": "api_key", "key": "offline-dummy-not-a-credential"}},
                    }
                ),
                encoding="utf-8",
            )
            (run_config / "experiment.json").write_text(
                json.dumps(
                    {
                        "schema": SCHEMA,
                        "image": image,
                        "models": models_document("grok-oauth/grok-4.6", "low", None),
                        "mcp": {"servers": []},
                        "providers": {
                            "grok-oauth": {"base_url": "http://offline.invalid/v1", "wire": "responses"}
                        },
                    }
                ),
                encoding="utf-8",
            )
            trajectory = root / "trajectory"
            trajectory.mkdir()
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)
            started = subprocess.run(
                [
                    "docker", "run", "-d", "--name", name, "--network", "none",
                    "-v", f"{run_config}:/run/vulnharness:ro",
                    "-v", f"{probe}:/tmp/probe.py:ro",
                    "-v", f"{trajectory}:/var/lib/vulnharness/trajectory",
                    "--entrypoint", "/opt/vulnharness/launch.sh",
                    image,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(started.returncode, 0, started.stderr)
            try:
                toml = ""
                for _ in range(20):
                    shown = subprocess.run(
                        ["docker", "exec", name, "python3", "-c",
                         "from pathlib import Path; print(Path('/root/.codex/config.toml').read_text())"],
                        capture_output=True,
                        text=True,
                    )
                    if shown.returncode == 0:
                        toml = shown.stdout
                        break
                    time.sleep(0.25)
                self.assertIn('model = "grok-4.6"', toml)
                self.assertNotIn("mcp_servers", toml)
                self.assertNotIn("from-acp", toml)
                session = _acp_handshake(name)
                result = session["result"]
                options = {item["id"]: item.get("currentValue") for item in result["configOptions"]}
                self.assertEqual(options["model"], "grok-oauth/grok-4.6")
                self.assertEqual(options["reasoning_effort"], "low")
                native = result["_meta"]["vulnharness"]
                self.assertEqual(native["nativeModel"], "grok-4.6")
                self.assertEqual(native["nativeEffort"], "low")
                self.assertEqual(native["source"], "codex-acp-configOptions")
                rows = [
                    json.loads(line)
                    for line in (trajectory / "mcp-probe.jsonl").read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                self.assertIn("initialize", [row.get("event") for row in rows])
                listed = [row for row in rows if row.get("event") == "tools/list"]
                self.assertEqual(listed[-1].get("tools"), ["vulnharness_probe"])
                log = (trajectory / "codex-acp-logs" / "app-server.log").read_text(encoding="utf-8", errors="replace")
                self.assertIn('"mcp_servers"', log)
                self.assertIn("from-acp", log)
                self.assertNotIn("turn/start", log)
                self.assertNotIn("offline-dummy-not-a-credential", json.dumps(session))
            finally:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)
                subprocess.run(
                    [
                        "docker", "run", "--rm", "--network", "none",
                        "-v", f"{root}:/cleanup",
                        "--entrypoint", "rm",
                        "vulnharness-base",
                        "-rf", "/cleanup/trajectory",
                    ],
                    capture_output=True,
                    text=True,
                )


def _acp_handshake(container: str) -> dict:
    import time as time_mod

    proc = subprocess.Popen(
        ["docker", "exec", "-i", container, "python3", "-m", "cli.adapters.codex_acp_glue"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdin and proc.stdout

    def send(message: dict) -> None:
        assert proc.stdin
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def read_until(want_id: int, timeout: float = 60) -> dict:
        assert proc.stdout
        deadline = time_mod.monotonic() + timeout
        while time_mod.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            message = json.loads(line)
            if message.get("method") == "session/request_permission" and "id" in message:
                option = ((message.get("params") or {}).get("options") or [{}])[0].get("optionId")
                send({"jsonrpc": "2.0", "id": message["id"], "result": {"outcome": {"outcome": "selected", "optionId": option}}})
                continue
            if message.get("id") == want_id and "method" not in message:
                return message
        raise AssertionError("ACP handshake timed out before session/new")

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False}, "terminal": False}}})
        init = read_until(1)
        if "error" in init:
            raise AssertionError(init["error"])
        agent = init["result"]["agentInfo"]
        if agent.get("name") != "@agentclientprotocol/codex-acp" or agent.get("version") != "1.1.9":
            raise AssertionError(agent)
        send({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "session/new",
            "params": {
                "cwd": "/workspace",
                "mcpServers": [{
                    "name": "from-acp",
                    "command": "python3",
                    "args": ["/tmp/probe.py"],
                    "env": [{"name": "VULNHARNESS_MCP_LOG", "value": "/var/lib/vulnharness/trajectory/mcp-probe.jsonl"}],
                }],
            },
        })
        session = read_until(2, timeout=60)
        if "error" in session:
            raise AssertionError(session["error"])
        return session
    finally:
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
