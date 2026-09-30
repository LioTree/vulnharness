#!/usr/bin/env python3
"""Compile native config from the mounted experiment. Does not read host behavior files."""

from __future__ import annotations

import json
import os
from pathlib import Path

from cli.adapters.compile import CompileError, assert_not_mounted, compile_for
from cli.credentials import CredentialError, validate_auth

EXPERIMENT = Path("/run/vulnharness/experiment.json")
AUTH = Path("/run/vulnharness/secrets/auth.json")
HARNESS = Path("/opt/vulnharness/harness.json")
POLICY = Path("/var/lib/vulnharness/trajectory/adapter-policy.json")
CODEX_ENV = Path("/tmp/vulnharness-codex.env")


def main() -> int:
    harness = json.loads(HARNESS.read_text(encoding="utf-8"))["id"]
    mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    try:
        assert_not_mounted(mountinfo, harness)
        experiment = json.loads(EXPERIMENT.read_text(encoding="utf-8"))
        auth = json.loads(AUTH.read_text(encoding="utf-8"))
        harness_doc = json.loads(HARNESS.read_text(encoding="utf-8"))
        if harness_doc.get("auth_schema"):
            validate_auth(auth)
        include_mcp = harness_doc.get("mcp_registration") != "acp-session"
        compiled = compile_for(harness, experiment, auth, include_mcp=include_mcp)
    except (OSError, json.JSONDecodeError, CompileError, CredentialError) as exc:
        print(f"v2 adapter: {exc}", flush=True)
        return 2
    for name, text in compiled.items():
        if name in {"policy", "env", "paths", "policy_extra"}:
            continue
        path = Path(compiled["paths"][name])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o600)
    env = compiled.get("env") or {}
    if env:
        lines = [f"{key}={value}" for key, value in env.items()]
        CODEX_ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(CODEX_ENV, 0o600)
    POLICY.parent.mkdir(parents=True, exist_ok=True)
    POLICY.write_text(
        json.dumps(
            {
                "harness": harness,
                "policy": compiled.get("policy"),
                "behavior": "image-native-not-a-condition-factor",
                "subagent_management": "not-standardized-by-acp",
                "mcp_registration": (
                    "acp-session" if harness_doc.get("mcp_registration") == "acp-session" else "compiled-config"
                ),
                "acp_adapter": harness_doc.get("acp_adapter"),
                **(compiled.get("policy_extra") or {}),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"v2 adapter compiled {harness} policy={compiled.get('policy')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
