# vulnharness experiment v2

Schema: `vulnharness.experiment/v2`.

Condition files, hashed in order with exact bytes (no whitespace stripping):

- `schema`
- `image`
- `models` (main id/effort plus required role routing)
- `prompt.md`
- `skills`
- `mcp` (empty server list is valid and is part of the hash)

Not condition factors:

- provider endpoint and extra hosts (recorded on the run)
- image digest and source content
- harness-native system prompts and tool implementations (image factor; not independently alignable)
- credentials

A required role whose model or effort differs from main is rejected. That is an unfinished capability, not support for different subagent models. ACP does not manage subagents, and this subset has no verified per-role slot. Same-model required roles are enforced only by compiling a single-model native catalog and checking the effective main model. A later trace that shows another model invalidates the run.

## Adapters

| Harness | ACP entry | Resume | MCP | Model/effort check |
| --- | --- | --- | --- | --- |
| OpenCode 1.18.32 | native `opencode acp` | `loadSession` and `session/resume` if advertised | `session/new` `mcpServers`; connection is accepted only if the probe log shows `initialize` and `tools/list` | advertised config option must read back the requested value |
| Codex 0.144.1 | image adapter over pinned `codex app-server` | `thread/resume` only | config.toml plus `mcpServerStatus/list` and the probe log; a listed-but-unconnected server is a failure | `thread/start` result `model`, `modelProvider`, and `reasoningEffort` |
| Pi 0.85.1 | image adapter over pinned `pi --mode rpc` plus an extension that speaks MCP | not implemented. The pinned CLI has `--session` and `--continue`, but the ACP adapter does not advertise `loadSession` and fails closed on `session/load` or `session/resume` instead of opening a new session. V2 continued is therefore not implemented and must not be claimed. | extension `tools/list` plus the probe log | `set_model` response and `get_available_thinking_levels` |

These Pi and Codex adapters are not native ACP binaries. Live validation counts only when the pinned CLI runs and the MCP server's own log shows the connection. A stub that returns a tool list without that log is a failure.

## Unsupported in this subset

- HTTP and SSE MCP
- MCP `secretRef` and packaged dependencies such as `npx @latest`. A server env other than `VULNHARNESS_MCP_LOG`, a missing `content_sha256`, or an unpinned package command is rejected. This is not a secret-reference or dependency-lock design.
- a required role model or effort different from main (rejected, not implemented)
- Pi ACP `session/load` / `session/resume`, so V2 continued is not implemented
- harness task-template expansion (`{{...}}`)
- mounting a host profile directory or host `models.json`, `config.toml`, or `opencode.json` into a v2 run
- writing back API keys; only `access`, `refresh`, and `expires` may be written back, and only when the harness declares them
- treating differing prompts, skills, routing, or MCP as an image-only comparison. An image-tag change with those other condition files unchanged is an image-only intervention; native system prompts are inside the image factor. Effective model behavior is still displayed and is not assumed equal.

Image tags for this contract: `vulnharness-pi:0.85.1-v2`, `vulnharness-codex:0.144.1-v2`, `vulnharness-opencode:1.18.32-v2`. Legacy four-file conditions are not rewritten.
