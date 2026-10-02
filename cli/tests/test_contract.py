#!/usr/bin/env python3
"""Experiment contract tests. ACP loopback is not live validation."""

from __future__ import annotations

import json
import os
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
                            "source": {"type": "git", "url": "https://example.invalid/probe.git", "commit": "a" * 40, "entry": "probe.py"},
                            "lock": None,
                            "env": [
                                {
                                    "name": "VULNHARNESS_MCP_LOG",
                                    "value": "/var/lib/vulnharness/trajectory/mcp-probe.jsonl",
                                }
                            ],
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
    def setUp(self) -> None:
        self._template = tempfile.TemporaryDirectory()
        path = Path(self._template.name) / "template.json"
        instructions = "UPSTREAM TEMPLATE " + ("instruction " * 120)
        path.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "slug": "gpt-5.6-sol",
                            "display_name": "gpt-5.6-sol",
                            "description": "upstream",
                            "multi_agent_version": "v2",
                            "tool_mode": "code_mode_only",
                            "base_instructions": instructions,
                            "shell_type": "shell_command",
                            "priority": 7,
                            "visibility": "list",
                            "supported_in_api": True,
                            "supported_reasoning_levels": [
                                {"effort": effort, "description": effort}
                                for effort in ("low", "medium", "high", "xhigh")
                            ],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        self._old_template = os.environ.get("VULNHARNESS_CODEX_MODEL_TEMPLATE")
        os.environ["VULNHARNESS_CODEX_MODEL_TEMPLATE"] = str(path)

    def tearDown(self) -> None:
        if self._old_template is None:
            os.environ.pop("VULNHARNESS_CODEX_MODEL_TEMPLATE", None)
        else:
            os.environ["VULNHARNESS_CODEX_MODEL_TEMPLATE"] = self._old_template
        self._template.cleanup()

    def test_same_input_compiles_without_reading_host_behavior_files(self) -> None:
        spec = experiment()
        pi = compile_for("pi", spec, AUTH)
        codex = compile_for("codex", spec, AUTH)
        opencode = compile_for("opencode", spec, AUTH)
        self.assertNotIn("deepseek", pi["models.json"])
        self.assertNotIn("config.toml", pi)
        self.assertIn('model_catalog_json = "/root/.codex/vulnharness-models.json"', codex["config.toml"])
        catalog = json.loads(codex["vulnharness-models.json"])
        self.assertEqual([item["slug"] for item in catalog["models"]], ["grok-4.6"])
        self.assertTrue(catalog["models"][0]["base_instructions"].startswith("UPSTREAM TEMPLATE"))
        self.assertIn('model = "grok-4.6"', codex["config.toml"])
        self.assertIn('model_provider = "grok-oauth"', codex["config.toml"])
        self.assertNotIn("secret-key", codex["config.toml"])
        parsed = json.loads(opencode["opencode.json"])
        self.assertEqual(parsed["model"], "grok-oauth/grok-4.6")
        self.assertEqual(list(parsed["provider"]), ["grok-oauth"])
        self.assertEqual(parsed["agent"]["subagent"]["model"], "grok-oauth/grok-4.6")
        self.assertEqual(pi["policy"], "single-model-catalog")

    def test_required_different_role_is_compiled_by_each_native_harness(self) -> None:
        spec = experiment(
            roles={"subagent": {"id": "grok-oauth/grok-4.7", "effort": "high", "required": True}}
        )
        codex = compile_for("codex", spec, AUTH)
        self.assertEqual(codex["policy"], "codex-default-subagent-model")
        self.assertIn('default_subagent_model = "grok-4.7"', codex["config.toml"])
        self.assertIn('default_subagent_reasoning_effort = "high"', codex["config.toml"])
        catalog = json.loads(codex["vulnharness-models.json"])
        self.assertEqual([item["slug"] for item in catalog["models"]], ["grok-4.6", "grok-4.7"])
        self.assertNotIn("gpt-5.6-sol", [item["slug"] for item in catalog["models"]])
        self.assertEqual(catalog["models"][0]["multi_agent_version"], "v2")
        self.assertEqual(catalog["models"][1]["tool_mode"], "code_mode_only")
        self.assertEqual(
            catalog["models"][0]["base_instructions"],
            catalog["models"][1]["base_instructions"],
        )
        pi = compile_for("pi", spec, AUTH)
        self.assertEqual(pi["policy"], "pi-subagent-extension")
        self.assertIn("model: grok-oauth/grok-4.7:high", pi["vulnharness-role.md"])
        self.assertIn("grok-4.7", pi["models.json"])
        opencode = json.loads(compile_for("opencode", spec, AUTH)["opencode.json"])
        self.assertEqual(opencode["agent"]["subagent"]["model"], "grok-oauth/grok-4.7")
        self.assertEqual(opencode["agent"]["subagent"]["variant"], "high")
        self.assertIn("grok-4.7", opencode["provider"]["grok-oauth"]["models"])

    def test_codex_catalog_refuses_a_short_template(self) -> None:
        from cli.adapters.codex_catalog import render_catalog

        with self.assertRaises(CompileError):
            render_catalog(
                {
                    "models": [
                        {
                            "slug": "gpt-5.6-sol",
                            "multi_agent_version": "v2",
                            "tool_mode": "code_mode_only",
                            "base_instructions": "short",
                            "shell_type": "shell_command",
                            "priority": 1,
                            "supported_reasoning_levels": [{"effort": "low"}],
                        }
                    ]
                },
                [("grok-4.6", "low")],
            )

    def test_codex_catalog_refuses_a_template_without_spawn_metadata(self) -> None:
        from cli.adapters.codex_catalog import render_catalog

        with self.assertRaises(CompileError):
            render_catalog(
                {
                    "models": [
                        {
                            "slug": "gpt-5.6-sol",
                            "base_instructions": "instruction " * 120,
                            "shell_type": "shell_command",
                            "priority": 1,
                            "multi_agent_version": None,
                            "tool_mode": None,
                            "supported_reasoning_levels": [{"effort": "low"}],
                        }
                    ]
                },
                [("grok-4.6", "low")],
            )

    def test_codex_rejects_unmapped_or_other_provider_child_roles(self) -> None:
        for name, model in (("reviewer", "grok-oauth/grok-4.7"), ("subagent", "other/grok-4.7")):
            with self.subTest(name=name, model=model), self.assertRaises(RoleRoutingError):
                compile_for(
                    "codex",
                    experiment(roles={name: {"id": model, "effort": "high", "required": True}}),
                    AUTH,
                )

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
                    "content_sha256": "b" * 64,
                    "env": [{"name": "VULNHARNESS_MCP_LOG", "value": "/tmp/mcp.jsonl"}],
                }
            ]
        )
        compiled = compile_for("codex", pinned, AUTH)
        self.assertIn("[mcp_servers.probe]", compiled["config.toml"])
        self.assertNotIn("extra-server", compiled["config.toml"])
        acp_only = compile_for("codex", pinned, AUTH, include_mcp=False)
        self.assertNotIn("mcp_servers", acp_only["config.toml"])
        self.assertNotIn("probe", acp_only["config.toml"])
        self.assertIn('model = "grok-4.6"', acp_only["config.toml"])

    def test_codex_acp_glue_maps_native_readback_and_does_not_echo_a_mismatch(self) -> None:
        from cli.acp_client import _find_option
        from cli.adapters.codex_acp_glue import map_acp_message

        compiled = {"provider": "grok-oauth", "model": "grok-4.6", "effort": "low"}
        native = {
            "result": {
                "sessionId": "thread-1",
                "configOptions": [
                    {
                        "id": "model",
                        "currentValue": "grok-4.6",
                        "options": [{"value": "grok-4.6", "name": "grok-4.6"}],
                    },
                    {
                        "id": "reasoning_effort",
                        "currentValue": "low",
                        "options": [{"value": "low", "name": "Low"}],
                    },
                ],
            }
        }
        mapped = map_acp_message(json.loads(json.dumps(native)), compiled)
        model = mapped["result"]["configOptions"][0]
        self.assertEqual(model["currentValue"], "grok-oauth/grok-4.6")
        self.assertEqual(mapped["result"]["_meta"]["vulnharness"]["nativeModel"], "grok-4.6")
        self.assertEqual(mapped["result"]["_meta"]["vulnharness"]["source"], "codex-acp-configOptions")
        mismatch = json.loads(json.dumps(native))
        mismatch["result"]["configOptions"][0]["currentValue"] = "gpt-5.6-sol"
        left = map_acp_message(mismatch, compiled)
        self.assertEqual(left["result"]["configOptions"][0]["currentValue"], "gpt-5.6-sol")
        self.assertNotIn("_meta", left["result"])
        found = _find_option(native["result"]["configOptions"], {"reasoning_effort"}, "effort")
        self.assertEqual(found["currentValue"], "low")

    def test_probe_wait_ignores_old_events_and_fails_closed(self) -> None:
        from cli.adapters.codex_acp_glue import ProbeWaitError, fresh_probe_ready, wait_for_probe_logs

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "mcp-probe.jsonl"
            old = [
                {"event": "initialize"},
                {"event": "tools/list", "tools": ["vulnharness_probe"]},
            ]
            log.write_text("".join(json.dumps(row) + "\n" for row in old), encoding="utf-8")
            self.assertFalse(fresh_probe_ready(str(log), len(old)))
            with self.assertRaises(ProbeWaitError):
                wait_for_probe_logs({str(log): len(old)}, timeout=0)
            with log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"event": "initialize"}) + "\n")
                handle.write(json.dumps({"event": "tools/list", "tools": ["vulnharness_probe"]}) + "\n")
            self.assertTrue(fresh_probe_ready(str(log), len(old)))
            wait_for_probe_logs({str(log): len(old)}, timeout=0)
            log.write_text(log.read_text(encoding="utf-8") + "not-json\n", encoding="utf-8")
            with self.assertRaises(ProbeWaitError):
                fresh_probe_ready(str(log), len(old))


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


class VerifyOnlyAndProbeTests(unittest.TestCase):
    def test_verify_only_does_not_persist_a_session_or_claim_prompt_started(self) -> None:
        from argparse import Namespace

        from cli.acp_driver import run

        class Fake:
            pending_permission = None

            def initialize(self):
                return {"agentCapabilities": {"loadSession": False}}

            def new_session(self, cwd, servers):
                return {"sessionId": "temp", "configOptions": []}

            def verify_model_effort(self, session, model, effort, session_id=""):
                return {"model": model, "effort": effort}

            def prompt(self, session_id, text):
                raise AssertionError("verify-only must not send session/prompt")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            experiment_path = root / "experiment.json"
            experiment_path.write_text(
                json.dumps({"models": {"main": {"id": "grok-oauth/grok-4.6", "effort": "xhigh"}}, "mcp": {"servers": []}}),
                encoding="utf-8",
            )
            args = Namespace(
                run_dir=str(root),
                experiment=str(experiment_path),
                mcp_log=str(root / "missing.jsonl"),
                prompt=str(root / "prompt.md"),
                container="unused",
                command_json="[]",
                resume=False,
                verify_only=True,
                status_token="tok",
                status_file="",
            )
            self.assertEqual(run(args, opener=Fake), 0)
            self.assertFalse((root / "acp-session.json").exists())
            status = json.loads((root / "acp-status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "verified")
            self.assertEqual(status["token"], "tok")
            self.assertFalse(status["session_persisted"])

    def test_verify_only_keeps_an_existing_session_file(self) -> None:
        from argparse import Namespace

        from cli.acp_driver import run

        class Fake:
            def initialize(self):
                return {"agentCapabilities": {}}

            def new_session(self, cwd, servers):
                return {"sessionId": "new", "configOptions": []}

            def verify_model_effort(self, session, model, effort, session_id=""):
                return {"model": model, "effort": effort}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = '{"sessionId": "real", "how": "session/new"}\n'
            (root / "acp-session.json").write_text(original, encoding="utf-8")
            (root / "acp-status.json").write_text(
                json.dumps({"phase": "prompt-started", "verified": True, "token": "old"}) + "\n",
                encoding="utf-8",
            )
            experiment_path = root / "experiment.json"
            experiment_path.write_text(
                json.dumps({"models": {"main": {"id": "grok-oauth/grok-4.6", "effort": "xhigh"}}, "mcp": {"servers": []}}),
                encoding="utf-8",
            )
            sidecar = root / "acp-verify.json"
            args = Namespace(
                run_dir=str(root),
                experiment=str(experiment_path),
                mcp_log=str(root / "missing.jsonl"),
                prompt=str(root / "prompt.md"),
                container="unused",
                command_json="[]",
                resume=False,
                verify_only=True,
                status_token="new",
                status_file=str(sidecar),
            )
            self.assertEqual(run(args, opener=Fake), 0)
            self.assertEqual((root / "acp-session.json").read_text(encoding="utf-8"), original)
            self.assertEqual(json.loads((root / "acp-status.json").read_text())["phase"], "prompt-started")
            self.assertEqual(json.loads(sidecar.read_text())["phase"], "verified")

    def test_wait_ignores_a_stale_prompt_status(self) -> None:
        from cli.main import _wait_acp, prompt_already_running

        self.assertFalse(
            prompt_already_running(True, {"phase": "verified"}, verify_only=False, fresh=False)
        )
        self.assertFalse(
            prompt_already_running(True, {"phase": "prompt-started"}, verify_only=True, fresh=False)
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "acp-status.json"
            path.write_text(json.dumps({"phase": "prompt-started", "verified": True, "token": "old"}) + "\n")
            with self.assertRaises(SystemExit):
                _wait_acp(path, token="fresh", accept={"prompt-started", "verified", "error"}, timeout=0)

    def test_stale_probe_log_is_not_this_session(self) -> None:
        from cli.mcp_verify import McpVerificationError, verify_probe_log

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mcp-probe.jsonl"
            old = {
                "event": "tools/list",
                "tools": ["vulnharness_probe"],
                "schema": {"type": "object"},
            }
            path.write_text(
                json.dumps({"event": "initialize"}) + "\n" + json.dumps(old) + "\n",
                encoding="utf-8",
            )
            expected = [{"name": "vulnharness_probe", "inputSchema": {"type": "object"}}]
            with self.assertRaises(McpVerificationError):
                verify_probe_log(path, expected, offset=2)
            self.assertEqual(path.read_text(encoding="utf-8").count("initialize"), 1)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"event": "initialize"}) + "\n")
                handle.write(json.dumps(old) + "\n")
            fresh = verify_probe_log(path, expected, offset=2)
            self.assertEqual([row["event"] for row in fresh], ["initialize", "tools/list"])
            self.assertEqual(path.read_text(encoding="utf-8").count("initialize"), 2)

    def test_mcp_basename_collision_and_secret_env_fail_closed(self) -> None:
        from cli.experiment import ExperimentError, pin_mcp
        from cli.launch import stage_mcp, staged_mcp_matches

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "a" / "probe.py"
            second = root / "b" / "probe.py"
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_text("print('a')\n", encoding="utf-8")
            second.write_text("print('b')\n", encoding="utf-8")
            with self.assertRaises(ExperimentError):
                stage_mcp(
                    {
                        "servers": [
                            {"name": "one", "content_path": str(first), "command": "python3"},
                            {"name": "two", "content_path": str(second), "command": "python3"},
                        ]
                    },
                    root / "mcp",
                )
            pinned = stage_mcp(
                {"servers": [{"name": "one", "content_path": str(first), "command": "python3"}]},
                root / "only",
            )
            self.assertTrue(staged_mcp_matches(root / "only", pinned))
            self.assertEqual(pinned["servers"][0]["args"], ["/run/vulnharness/mcp/probe.py"])
            digest = pinned["servers"][0]["content_sha256"]
            self.assertEqual(len(digest), 64)
            (root / "only" / "probe.py").write_text("changed\n", encoding="utf-8")
            self.assertFalse(staged_mcp_matches(root / "only", pinned))
        with self.assertRaises(ExperimentError):
            pin_mcp(
                {
                    "servers": [
                        {
                            "name": "probe",
                            "command": "python3",
                            "args": ["/run/vulnharness/mcp/probe.py"],
                            "content_sha256": "c" * 64,
                            "env": [{"name": "API_KEY", "value": "secret"}],
                        }
                    ]
                }
            )
        with self.assertRaises(ExperimentError):
            pin_mcp(
                {
                    "servers": [
                        {
                            "name": "probe",
                            "command": "npx",
                            "args": ["-y", "pkg@latest"],
                            "content_sha256": "d" * 64,
                        }
                    ]
                }
            )

    def test_resume_follow_up_sends_only_the_new_human_text(self) -> None:
        from argparse import Namespace

        from cli.acp_driver import run

        sent = []

        class Fake:
            pending_permission = None

            def initialize(self):
                return {"agentCapabilities": {"loadSession": True, "sessionCapabilities": {"resume": {}}}}

            def can_load(self):
                return True

            def load_session(self, session_id, cwd, servers):
                return {"sessionId": session_id, "configOptions": []}

            def verify_model_effort(self, session, model, effort, session_id=""):
                return {"model": model, "effort": effort}

            def prompt(self, session_id, text):
                sent.append(text)
                return {"stopReason": "end_turn"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "acp-session.json").write_text('{"sessionId": "real", "how": "session/new"}\n', encoding="utf-8")
            (root / "first.md").write_text("FIRST\n", encoding="utf-8")
            follow = root / "second.md"
            follow.write_text("SECOND\n", encoding="utf-8")
            experiment_path = root / "experiment.json"
            experiment_path.write_text(
                json.dumps({"models": {"main": {"id": "grok-oauth/grok-4.6", "effort": "low"}}, "mcp": {"servers": []}}),
                encoding="utf-8",
            )
            args = Namespace(
                run_dir=str(root),
                experiment=str(experiment_path),
                mcp_log=str(root / "missing.jsonl"),
                prompt=str(root / "first.md"),
                container="unused",
                command_json="[]",
                resume=True,
                verify_only=False,
                status_token="tok",
                status_file="",
                follow_up=str(follow),
            )
            self.assertEqual(run(args, opener=Fake), 0)
            self.assertEqual(sent, ["SECOND\n"])
            status = json.loads((root / "acp-status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "follow-up-finished")
            self.assertEqual(status["sessionId"], "real")
            self.assertFalse((root / "human-followups.jsonl").exists())

    def test_cli_verify_only_no_start_does_not_launch_or_prompt(self) -> None:
        from unittest.mock import patch

        from cli.harness import AcpSpec, CredentialSpec, HarnessManifest
        from cli.main import main

        manifest = HarnessManifest(
            id="pi",
            files=(),
            effort=True,
            contract="v2",
            credentials=(CredentialSpec("auth.json"),),
            acp=AcpSpec(("python3", "-m", "cli.adapters.pi_acp")),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            (home / "profiles" / "pi").mkdir(parents=True)
            (home / "profiles" / "pi" / "auth.json").write_text("{}\n", encoding="utf-8")
            (home / "providers.json").write_text(
                json.dumps({"providers": {"grok-oauth": {"base_url": "http://grok-oauth:8317/v1", "wire": "responses"}}}),
                encoding="utf-8",
            )
            (home / "config.json").write_text(
                json.dumps({"harnesses": {"pi": "vulnharness-pi:test"}, "skills": [], "runtime": "", "extra_hosts": [], "mounts": []}),
                encoding="utf-8",
            )
            target = root / "src"
            target.mkdir()
            with patch("cli.main.read_manifest", return_value=manifest), patch(
                "cli.main.image_digest", return_value=""
            ), patch("cli.main.compose_run") as compose:
                code = main(
                    [
                        "up",
                        "--home",
                        str(home),
                        "--target",
                        str(target),
                        "--harness",
                        "pi",
                        "--model",
                        "grok-oauth/grok-4.6",
                        "--effort",
                        "xhigh",
                        "--no-start",
                        "--verify-only",
                    ]
                )
            self.assertEqual(code, 0)
            compose.assert_not_called()
            self.assertFalse(list((home / "runs").rglob("acp-session.json")))
            self.assertFalse(list((home / "runs").rglob("acp-status.json")))


class FollowUpLedgerTests(unittest.TestCase):
    def test_ledger_waits_for_stop_reason_and_allows_duplicate_text(self) -> None:
        from cli.followup import FollowUpError, commit_followup_ledger, follow_up_ready

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(FollowUpError):
                follow_up_ready({"phase": "prompt-started"})
            with self.assertRaises(FollowUpError):
                commit_followup_ledger(
                    root,
                    text="SECOND\n",
                    session_id="real",
                    status={"phase": "error", "sessionId": "real"},
                )
            self.assertFalse((root / "human-followups.jsonl").exists())
            with self.assertRaises(FollowUpError):
                commit_followup_ledger(
                    root,
                    text="SECOND\n",
                    session_id="real",
                    status={"phase": "follow-up-finished", "stopReason": "end_turn", "sessionId": "other"},
                )
            self.assertFalse((root / "human-followups.jsonl").exists())
            done = {"phase": "follow-up-finished", "stopReason": "end_turn", "sessionId": "real"}
            commit_followup_ledger(root, text="SECOND\n", session_id="real", status=done)
            commit_followup_ledger(root, text="SECOND\n", session_id="real", status=done)
            lines = (root / "human-followups.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            from cli.followup import successful_prompt_count

            transcript = (
                '{"direction":"response","method":"session/prompt","result":{"stopReason":"end_turn"}}\n'
                '{"direction":"request","method":"session/prompt","params":{"text":"failed"}}\n'
            )
            self.assertEqual(successful_prompt_count(transcript), 1)

    def test_concurrent_follow_up_does_not_send_to_another_session(self) -> None:
        import threading

        from cli.followup import FollowUpError, acquire_follow_up_lock, follow_up_ready, release_follow_up_lock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "acp-status.json").write_text('{"phase": "prompt-finished"}\n', encoding="utf-8")
            sent = []
            started = threading.Event()

            def hold(session_id: str) -> None:
                lock = acquire_follow_up_lock(root)
                follow_up_ready(json.loads((root / "acp-status.json").read_text(encoding="utf-8")))
                sent.append(session_id)
                started.set()
                threading.Event().wait(0.2)
                release_follow_up_lock(lock)

            worker = threading.Thread(target=hold, args=("real",))
            worker.start()
            self.assertTrue(started.wait(1))
            with self.assertRaises(FollowUpError):
                lock = acquire_follow_up_lock(root)
                release_follow_up_lock(lock)
                sent.append("other")
            worker.join()
            self.assertEqual(sent, ["real"])

    def test_driver_refuses_a_different_resumed_session(self) -> None:
        from argparse import Namespace

        from cli.acp_driver import run

        sent = []

        class Fake:
            pending_permission = None

            def initialize(self):
                return {"agentCapabilities": {"loadSession": True}}

            def can_load(self):
                return True

            def load_session(self, session_id, cwd, servers):
                return {"sessionId": "other", "configOptions": []}

            def verify_model_effort(self, session, model, effort, session_id=""):
                return {"model": model, "effort": effort}

            def prompt(self, session_id, text):
                sent.append(session_id)
                return {"stopReason": "end_turn"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "acp-session.json").write_text('{"sessionId": "real"}\n', encoding="utf-8")
            (root / "second.md").write_text("SECOND\n", encoding="utf-8")
            experiment_path = root / "experiment.json"
            experiment_path.write_text(
                json.dumps({"models": {"main": {"id": "grok-oauth/grok-4.6", "effort": "low"}}, "mcp": {"servers": []}}),
                encoding="utf-8",
            )
            args = Namespace(
                run_dir=str(root),
                experiment=str(experiment_path),
                mcp_log=str(root / "missing.jsonl"),
                prompt=str(root / "first.md"),
                container="unused",
                command_json="[]",
                resume=True,
                verify_only=False,
                status_token="tok",
                status_file="",
                follow_up=str(root / "second.md"),
            )
            self.assertEqual(run(args, opener=Fake), 2)
            self.assertEqual(sent, [])
            self.assertFalse((root / "human-followups.jsonl").exists())

    def test_save_copies_matching_ledger_and_refuses_inflight_or_mismatch(self) -> None:
        from cli.experiment import condition_bodies_v2, condition_id_v2, write_condition_v2
        from cli.followup import acquire_follow_up_lock, release_follow_up_lock
        from cli.run_store import RunRef
        from cli.save import save_catalog

        def layout(root: Path, *, status: str, transcript: str, ledger: str | None):
            files = condition_bodies_v2(
                image="vulnharness-pi:0.85.1-v2",
                models={"main": {"id": "grok-oauth/grok-4.6", "effort": "xhigh"}, "roles": {}},
                prompt="FIRST\n",
                skills="skill path\n",
                mcp={"servers": []},
            )
            condition_dir = root / "tasks" / condition_id_v2(files)
            write_condition_v2(condition_dir, files)
            run_dir = condition_dir / "runs" / "r1"
            (run_dir / "trajectory").mkdir(parents=True)
            (run_dir / "trajectory" / "trace.txt").write_text("trace\n", encoding="utf-8")
            (run_dir / "acp-status.json").write_text(status, encoding="utf-8")
            (run_dir / "acp-session.json").write_text('{"sessionId": "real"}\n', encoding="utf-8")
            (run_dir / "acp.jsonl").write_text(transcript, encoding="utf-8")
            if ledger is not None:
                (run_dir / "human-followups.jsonl").write_text(ledger, encoding="utf-8")
            (root / "README.md").write_text("# Case\n", encoding="utf-8")
            (root / "src").mkdir()
            ref = RunRef(
                target=root / "src",
                target_id="t",
                name="t",
                run_id="r1",
                run_dir=run_dir,
                engine_dir=root / "engine",
                project="vh-t-r1",
            )
            return ref, condition_dir

        prompt = (
            '{"direction":"response","method":"session/prompt","result":{"stopReason":"end_turn"}}\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref, condition_dir = layout(root, status='{"phase":"prompt-finished"}\n', transcript=prompt, ledger=None)
            catalog = save_catalog(ref, root / "catalog", readme=root / "README.md", condition_dir=condition_dir)
            self.assertFalse((catalog / "human-followups.jsonl").exists())
            self.assertFalse((catalog / "result").exists())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = '{"text":"SECOND\\n","sessionId":"real","stopReason":"end_turn"}\n'
            ref, condition_dir = layout(
                root,
                status='{"phase":"follow-up-finished"}\n',
                transcript=prompt + prompt,
                ledger=ledger,
            )
            catalog = save_catalog(ref, root / "catalog", readme=root / "README.md", condition_dir=condition_dir)
            self.assertEqual((catalog / "human-followups.jsonl").read_text(encoding="utf-8"), ledger)
            self.assertFalse((catalog / "interaction").exists())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref, condition_dir = layout(
                root,
                status='{"phase":"prompt-started"}\n',
                transcript=prompt,
                ledger=None,
            )
            with self.assertRaises(SystemExit):
                save_catalog(ref, root / "catalog", readme=root / "README.md", condition_dir=condition_dir)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref, condition_dir = layout(
                root,
                status='{"phase":"prompt-finished"}\n',
                transcript=prompt,
                ledger='{"text":"SECOND\\n","sessionId":"real","stopReason":"end_turn"}\n',
            )
            with self.assertRaises(SystemExit):
                save_catalog(ref, root / "catalog", readme=root / "README.md", condition_dir=condition_dir)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref, condition_dir = layout(root, status='{"phase":"prompt-finished"}\n', transcript=prompt, ledger=None)
            held = acquire_follow_up_lock(ref.run_dir)
            try:
                with self.assertRaises(SystemExit):
                    save_catalog(ref, root / "catalog", readme=root / "README.md", condition_dir=condition_dir)
            finally:
                release_follow_up_lock(held)


if __name__ == "__main__":
    unittest.main()
