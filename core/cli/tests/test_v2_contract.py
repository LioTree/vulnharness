#!/usr/bin/env python3
"""V2 contract tests. ACP loopback is a protocol test, not live validation."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from cli.acp_client import AcpClient, AcpError, redact
from cli.adapters.compile import CompileError, RoleRoutingError, compile_for
from cli.condition import condition_bodies, condition_id
from cli.credentials import CredentialError, apply_writeback, stage_run_credentials, sync_staged_writeback
from cli.experiment import (
    SCHEMA,
    ExperimentError,
    condition_bodies_v2,
    condition_id_v2,
    models_document,
    pin_mcp,
    reject_behavior,
)
from cli.mcp_verify import McpVerificationError, verify_probe_log


def experiment(roles=None, mcp=None):
    return {
        "schema": SCHEMA,
        "models": models_document("grok-oauth/grok-4.6", "xhigh", roles or {}),
        "mcp": pin_mcp({"servers": mcp or []}),
        "providers": {
            "grok-oauth": {"base_url": "http://grok-oauth:8317/v1", "wire": "responses"}
        },
    }


AUTH = {"grok-oauth": {"type": "api_key", "key": "secret-key"}, "OPENAI_API_KEY": "secret-key"}


class ConditionV2Test(unittest.TestCase):
    def test_v1_hash_is_unchanged_by_v2_helper(self) -> None:
        files = condition_bodies(
            image="vulnharness-pi:0.85.1",
            model="grok-oauth/grok-4.6",
            effort="xhigh",
            prompt="find it\n",
            skills="skill\n",
        )
        self.assertEqual(condition_id(files), condition_id(dict(files)))
        self.assertNotIn("schema", files)

    def test_v2_distinguishes_mcp_and_does_not_hash_provider_endpoint(self) -> None:
        models = models_document("grok-oauth/grok-4.6", "xhigh", {})
        empty = condition_bodies_v2(
            image="vulnharness-pi:0.85.1-v2",
            models=models,
            prompt="find it\n",
            skills="skill\n",
            mcp=pin_mcp({"servers": []}),
        )
        probe = condition_bodies_v2(
            image="vulnharness-pi:0.85.1-v2",
            models=models,
            prompt="find it\n",
            skills="skill\n",
            mcp=pin_mcp(
                {
                    "servers": [
                        {
                            "name": "probe",
                            "command": "python3",
                            "args": ["/run/vulnharness/mcp/probe.py"],
                            "content_sha256": "a" * 64,
                            "tools": [{"name": "vulnharness_probe", "inputSchema": {"type": "object"}}],
                        }
                    ]
                }
            ),
        )
        self.assertNotEqual(condition_id_v2(empty), condition_id_v2(probe))
        self.assertNotIn("8317", "".join(empty.values()))
        self.assertTrue(empty["schema"].startswith(SCHEMA))
        self.assertEqual(len(condition_id_v2(empty)), 12)

    def test_prompt_whitespace_is_not_stripped(self) -> None:
        models = models_document("grok-oauth/grok-4.6", "xhigh", {})
        spaced = condition_bodies_v2(
            image="img:1", models=models, prompt="find it \n", skills="", mcp={"servers": []}
        )
        plain = condition_bodies_v2(
            image="img:1", models=models, prompt="find it\n", skills="", mcp={"servers": []}
        )
        self.assertNotEqual(condition_id_v2(spaced), condition_id_v2(plain))

    def test_behavior_is_rejected(self) -> None:
        with self.assertRaises(ExperimentError):
            reject_behavior({"system": "be helpful"})

    def test_template_markers_are_rejected(self) -> None:
        with self.assertRaises(ExperimentError):
            condition_bodies_v2(
                image="img:1",
                models=models_document("grok-oauth/grok-4.6", "xhigh", {}),
                prompt="{{hunt}}\n",
                skills="",
                mcp={"servers": []},
            )


class CompileTest(unittest.TestCase):
    def test_same_input_compiles_without_reading_host_behavior_files(self) -> None:
        spec = experiment()
        pi = compile_for("pi", spec, AUTH)
        codex = compile_for("codex", spec, AUTH)
        opencode = compile_for("opencode", spec, AUTH)
        self.assertNotIn("deepseek", pi["models.json"])
        self.assertNotIn("config.toml", pi)
        self.assertIn('model = "grok-4.6"', codex["config.toml"])
        self.assertIn('model_provider = "grok-oauth"', codex["config.toml"])
        self.assertNotIn("secret-key", codex["config.toml"])
        parsed = json.loads(opencode["opencode.json"])
        self.assertEqual(parsed["model"], "grok-oauth/grok-4.6")
        self.assertEqual(list(parsed["provider"]), ["grok-oauth"])
        self.assertEqual(parsed["agent"]["subagent"]["model"], "grok-oauth/grok-4.6")
        self.assertEqual(pi["policy"], "single-model-catalog")

    def test_required_different_role_is_rejected(self) -> None:
        spec = experiment(
            roles={"subagent": {"id": "grok-oauth/grok-4.7", "effort": "xhigh", "required": True}}
        )
        for harness in ("pi", "codex", "opencode"):
            with self.assertRaises(RoleRoutingError):
                compile_for(harness, spec, AUTH)

    def test_missing_credential_does_not_fall_back(self) -> None:
        with self.assertRaises(CompileError):
            compile_for("pi", experiment(), {"other": {"type": "api_key", "key": "nope"}})

    def test_mcp_is_compiled_into_codex_and_not_invented_for_empty(self) -> None:
        empty = compile_for("codex", experiment(), AUTH)
        self.assertNotIn("mcp_servers", empty["config.toml"])
        pinned = experiment(
            mcp=[
                {
                    "name": "probe",
                    "command": "python3",
                    "args": ["/run/vulnharness/mcp/probe.py"],
                    "env": [{"name": "VULNHARNESS_MCP_LOG", "value": "/tmp/mcp.jsonl"}],
                }
            ]
        )
        compiled = compile_for("codex", pinned, AUTH)
        self.assertIn("[mcp_servers.probe]", compiled["config.toml"])
        self.assertNotIn("extra-server", compiled["config.toml"])


class CredentialWritebackTest(unittest.TestCase):
    def test_only_oauth_fields_are_copied_back(self) -> None:
        profile = {"xai": {"type": "oauth", "access": "old", "refresh": "r", "expires": 1}, "grok-oauth": {"key": "k"}}
        container = {
            "xai": {"type": "oauth", "access": "new", "refresh": "r2", "expires": 2, "extra": "no"},
            "grok-oauth": {"key": "changed"},
            "other": {"key": "nope"},
        }
        updated = apply_writeback(profile, container, ["xai.access", "xai.refresh", "xai.expires"])
        self.assertEqual(updated["xai"]["access"], "new")
        self.assertEqual(updated["grok-oauth"]["key"], "k")
        self.assertNotIn("other", updated)
        self.assertNotIn("extra", updated["xai"])

    def test_api_key_writeback_is_rejected(self) -> None:
        with self.assertRaises(CredentialError):
            apply_writeback({}, {}, ["grok-oauth.key"])


class AcpProtocolTest(unittest.TestCase):
    def test_handshake_prompt_and_resume_fail_closed(self) -> None:
        client_in: list[str] = []
        agent_out: list[str] = []
        lock = threading.Lock()

        class Stream:
            def __init__(self, outgoing: list[str], incoming: list[str]) -> None:
                self.outgoing = outgoing
                self.incoming = incoming
                self.buffer = ""

            def write(self, data: str) -> None:
                with lock:
                    self.outgoing.append(data)

            def flush(self) -> None:
                return None

            def readline(self) -> str:
                while True:
                    with lock:
                        if self.incoming:
                            return self.incoming.pop(0)
                    threading.Event().wait(0.01)

        agent_reads = Stream([], client_in)
        client_reads = Stream([], agent_out)

        def agent() -> None:
            while True:
                line = agent_reads.readline()
                if not line:
                    return
                message = json.loads(line)
                method = message.get("method")
                if method == "initialize":
                    agent_out.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "result": {
                                    "protocolVersion": 1,
                                    "agentCapabilities": {"loadSession": False, "sessionCapabilities": {}},
                                },
                            }
                        )
                        + "\n"
                    )
                elif method == "session/new":
                    self.assertEqual(message["params"]["mcpServers"], [])
                    agent_out.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "result": {
                                    "sessionId": "s1",
                                    "configOptions": [
                                        {
                                            "id": "model",
                                            "category": "model",
                                            "currentValue": "other/model",
                                            "options": [
                                                {"value": "other/model", "name": "other"},
                                                {"value": "grok-oauth/grok-4.6", "name": "grok"},
                                            ],
                                        },
                                        {
                                            "id": "effort",
                                            "category": "effort",
                                            "currentValue": "low",
                                            "options": [
                                                {"value": "low", "name": "low"},
                                                {"value": "xhigh", "name": "xhigh"},
                                            ],
                                        },
                                    ],
                                },
                            }
                        )
                        + "\n"
                    )
                elif method == "session/set_config_option":
                    value = message["params"]["value"]
                    options = [
                        {
                            "id": "model",
                            "category": "model",
                            "currentValue": "grok-oauth/grok-4.6" if message["params"]["configId"] == "model" else "other/model",
                            "options": [{"value": "grok-oauth/grok-4.6", "name": "grok"}, {"value": "other/model", "name": "other"}],
                        },
                        {
                            "id": "effort",
                            "category": "effort",
                            "currentValue": value if message["params"]["configId"] == "effort" else "low",
                            "options": [{"value": "low", "name": "low"}, {"value": "xhigh", "name": "xhigh"}],
                        },
                    ]
                    if message["params"]["configId"] == "model":
                        options[0]["currentValue"] = value
                    agent_out.append(
                        json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"configOptions": options}})
                        + "\n"
                    )
                elif method == "session/prompt":
                    agent_out.append(
                        json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": {}}})
                        + "\n"
                    )
                    agent_out.append(
                        json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
                        + "\n"
                    )
                elif method == "session/cancel":
                    return

        # The fake agent reads the client's writes. Wire them by polling.
        class Bridge:
            def __init__(self) -> None:
                self.pending = ""

            def write(self, data: str) -> None:
                agent_out_local.append(data)

            def flush(self) -> None:
                return None

            def readline(self) -> str:
                while not agent_out_local:
                    threading.Event().wait(0.01)
                return agent_out_local.pop(0)

        agent_out_local: list[str] = []
        client_lines: list[str] = []

        class ClientIn:
            def write(self, data: str) -> None:
                client_lines.append(data)

            def flush(self) -> None:
                return None

        class ClientOut:
            def readline(self) -> str:
                while not agent_out_local:
                    threading.Event().wait(0.01)
                return agent_out_local.pop(0)

        def serve() -> None:
            while True:
                while not client_lines:
                    threading.Event().wait(0.01)
                raw = client_lines.pop(0)
                message = json.loads(raw)
                method = message.get("method")
                if method == "initialize":
                    agent_out_local.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "result": {
                                    "protocolVersion": 1,
                                    "agentCapabilities": {"loadSession": False, "sessionCapabilities": {}},
                                },
                            }
                        )
                        + "\n"
                    )
                elif method == "session/load":
                    agent_out_local.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "error": {"code": -32601, "message": "unsupported"},
                            }
                        )
                        + "\n"
                    )
                elif method == "session/new":
                    self.assertEqual(message["params"]["mcpServers"], [{"name": "probe", "command": "python3", "args": [], "env": []}])
                    agent_out_local.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "result": {
                                    "sessionId": "s1",
                                    "configOptions": [
                                        {
                                            "id": "model",
                                            "category": "model",
                                            "currentValue": "other/model",
                                            "options": [
                                                {"value": "other/model"},
                                                {"value": "grok-oauth/grok-4.6"},
                                            ],
                                        },
                                        {
                                            "id": "variant",
                                            "category": "effort",
                                            "currentValue": "low",
                                            "options": [{"value": "low"}, {"value": "xhigh"}],
                                        },
                                    ],
                                },
                            }
                        )
                        + "\n"
                    )
                elif method == "session/set_config_option":
                    current_model = message["params"]["value"] if message["params"]["configId"] == "model" else "grok-oauth/grok-4.6"
                    current_effort = message["params"]["value"] if message["params"]["configId"] == "variant" else "xhigh"
                    agent_out_local.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "result": {
                                    "configOptions": [
                                        {
                                            "id": "model",
                                            "category": "model",
                                            "currentValue": current_model,
                                            "options": [{"value": "grok-oauth/grok-4.6"}, {"value": "other/model"}],
                                        },
                                        {
                                            "id": "variant",
                                            "category": "effort",
                                            "currentValue": current_effort,
                                            "options": [{"value": "low"}, {"value": "xhigh"}],
                                        },
                                    ]
                                },
                            }
                        )
                        + "\n"
                    )
                elif method == "session/prompt":
                    agent_out_local.append(
                        json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
                        + "\n"
                    )
                elif method == "session/cancel":
                    return

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        client = AcpClient(ClientIn(), ClientOut())
        client.initialize()
        with self.assertRaises(AcpError):
            client.load_session("old", "/workspace", [])
        session = client.new_session(
            "/workspace",
            [{"name": "probe", "command": "python3", "args": [], "env": []}],
        )
        verified = client.verify_model_effort(session, "grok-oauth/grok-4.6", "xhigh")
        self.assertEqual(verified["model"], "grok-oauth/grok-4.6")
        self.assertEqual(verified["effort"], "xhigh")
        done = client.prompt("s1", "hello")
        self.assertEqual(done["stopReason"], "end_turn")
        client.cancel("s1")


class McpLogTest(unittest.TestCase):
    def test_missing_connection_is_not_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mcp.jsonl"
            path.write_text('{"event":"initialize"}\n', encoding="utf-8")
            with self.assertRaises(McpVerificationError):
                verify_probe_log(
                    path,
                    [{"name": "vulnharness_probe", "inputSchema": {"type": "object"}}],
                )


class CredentialMountTest(unittest.TestCase):
    def test_v2_compose_mounts_only_the_staged_credential_directory(self) -> None:
        from cli.compose_gen import render_compose
        from cli.home import Home
        from cli.run_store import resolve_run_ref

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = Home(root / "home")
            home.root.mkdir()
            (home.root / "config.json").write_text("{}\n", encoding="utf-8")
            profile = home.profile_dir("pi")
            profile.mkdir(parents=True)
            (profile / "auth.json").write_text('{"grok-oauth":{"key":"secret"}}\n', encoding="utf-8")
            (profile / "models.json").write_text('{"providers":{}}\n', encoding="utf-8")
            (profile / "web-search.json").write_text("{}\n", encoding="utf-8")
            staged = stage_run_credentials(profile, ("auth.json",), root / "credentials")
            self.assertEqual(sorted(path.name for path in staged.iterdir()), ["auth.json"])
            target = root / "src"
            target.mkdir()
            ref = resolve_run_ref(home, target=target, run_id="r1", fresh=True)
            text = render_compose(
                home,
                ref,
                image="vulnharness-pi:0.85.1-v2",
                profile=profile,
                credential_dir=staged,
            )
            self.assertIn(str(staged), text)
            self.assertNotIn(str(profile), text)
            self.assertNotIn("models.json", text)
            self.assertNotIn("config.toml", text)
            self.assertNotIn("opencode.json", text)
            self.assertIn("target: /run/vulnharness/secrets", text)

    def test_writeback_updates_only_allowlisted_oauth_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "auth.json"
            staged = root / "staged.json"
            profile.write_text(
                json.dumps({"xai": {"access": "old", "refresh": "r", "expires": 1, "extra": "keep"}}) + "\n",
                encoding="utf-8",
            )
            staged.write_text(
                json.dumps({"xai": {"access": "new", "refresh": "r2", "expires": 2, "extra": "changed"}}) + "\n",
                encoding="utf-8",
            )
            self.assertFalse(sync_staged_writeback(profile, staged, []))
            self.assertIn("old", profile.read_text())
            sync_staged_writeback(profile, staged, ["xai.access", "xai.refresh", "xai.expires"])
            updated = json.loads(profile.read_text())
            self.assertEqual(updated["xai"]["access"], "new")
            self.assertEqual(updated["xai"]["extra"], "keep")

    def test_acp_log_redacts_secrets_but_keeps_model_readback(self) -> None:
        logged = []
        client = AcpClient(None, None, log=logged.append)  # type: ignore[arg-type]
        client._log = logged.append
        cleaned = redact(
            {
                "configOptions": [{"id": "model", "currentValue": "grok-oauth/grok-4.6"}],
                "auth": {"key": "secret-key", "token": "abc"},
                "note": "Bearer secret",
            }
        )
        self.assertEqual(cleaned["configOptions"][0]["currentValue"], "grok-oauth/grok-4.6")
        self.assertEqual(cleaned["auth"]["key"], "[redacted]")
        self.assertEqual(cleaned["note"], "[redacted]")
        client._log({"direction": "response", "method": "session/set_config_option", "result": cleaned})
        self.assertEqual(logged[-1]["result"]["configOptions"][0]["currentValue"], "grok-oauth/grok-4.6")

    def test_save_copies_acp_transcript_outside_the_trajectory_archive(self) -> None:
        from cli.experiment import condition_bodies_v2, condition_id_v2, write_condition_v2
        from cli.run_store import RunRef
        from cli.save import save_catalog

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = condition_bodies_v2(
                image="vulnharness-pi:0.85.1-v2",
                models={"main": {"id": "grok-oauth/grok-4.6", "effort": "xhigh"}, "roles": {}},
                prompt="inspect\n",
                skills="skill path\n",
                mcp={"servers": []},
            )
            condition_dir = root / "tasks" / condition_id_v2(files)
            write_condition_v2(condition_dir, files)
            run_dir = condition_dir / "runs" / "r1"
            (run_dir / "trajectory").mkdir(parents=True)
            (run_dir / "trajectory" / "trace.txt").write_text("trace\n", encoding="utf-8")
            (run_dir / "acp.jsonl").write_text('{"direction":"response","method":"session/set_config_option"}\n', encoding="utf-8")
            readme = root / "README.md"
            readme.write_text("# Case\n", encoding="utf-8")
            ref = RunRef(
                target=root / "src",
                target_id="t",
                name="t",
                run_id="r1",
                run_dir=run_dir,
                engine_dir=root / "engine",
                project="vh-t-r1",
            )
            (root / "src").mkdir()
            catalog = save_catalog(ref, root / "catalog", readme=readme, condition_dir=condition_dir)
            self.assertEqual(
                (catalog / "acp.jsonl").read_text(encoding="utf-8"),
                (run_dir / "acp.jsonl").read_text(encoding="utf-8"),
            )


if __name__ == "__main__":
    unittest.main()
