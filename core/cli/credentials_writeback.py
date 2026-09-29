#!/usr/bin/env python3
"""Copy allowlisted OAuth refresh fields back to the profile mount. Nothing else."""

from __future__ import annotations

import json
from pathlib import Path

from cli.credentials import apply_writeback

HARNESS = Path("/opt/vulnharness/harness.json")
SECRETS = Path("/run/vulnharness/secrets")
NATIVE = {
    "pi": Path("/root/.pi/agent/auth.json"),
    "codex": Path("/root/.codex/auth.json"),
    "opencode": Path("/root/.local/share/opencode/auth.json"),
}


def main() -> int:
    spec = json.loads(HARNESS.read_text(encoding="utf-8"))
    credentials = spec.get("credentials") or []
    allowlist: list[str] = []
    for item in credentials:
        allowlist.extend(item.get("writeback") or [])
    if not allowlist:
        return 0
    native = NATIVE.get(str(spec.get("id") or ""))
    profile = SECRETS / "auth.json"
    if native is None or not native.is_file() or not profile.is_file():
        print("v2 writeback: credential file missing; refusing to copy the native file", flush=True)
        return 2
    updated = apply_writeback(
        json.loads(profile.read_text(encoding="utf-8")),
        json.loads(native.read_text(encoding="utf-8")),
        allowlist,
    )
    profile.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
