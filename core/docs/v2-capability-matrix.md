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

A required role whose model or effort differs from main is not an ACP subagent API. Codex 0.145.0 can pin one `subagent` role through `agents.default_subagent_model`, but spawn still checks the model catalog. The 0.145.0-v2 adapter replaces that catalog with clones of the pinned `gpt-5.6-sol` entry. `collab_tools_enabled` adds `spawn_agent` only when the selected model's `multi_agent_version` is not `Disabled`; `gpt-5.5` has `null` and therefore hid the tool. `gpt-5.6-sol` has `multi_agent_version=v2` and `tool_mode=code_mode_only`, so the clone keeps those fields and its 17730-character `base_instructions`, changing only the slug. That also changes the system prompt from the earlier `gpt-5.5` template. The cloned entry still advertises efforts `low` through `ultra`; config pins the experiment efforts and does not invent new ones. `model/list` must show only the declared slugs before a turn. A previous scratch using the `gpt-5.5` clone had no `spawn_agent` in the tool list; that was a catalog defect, not a model refusal. After switching the clone to `gpt-5.6-sol`, an isolated scratch listed only `grok-4.6` and `grok-4.7`, and `spawn_agent` was present. A spawn-only turn wrote a child `grok-4.7` effort `high` turn context but no child assistant output; that is not completion. A later wait scratch called `spawn_agent` then `wait_agent`, but Codex rejected `timeout_ms` sent as a float, and the child turn ended with gateway `422` on `/v1/responses` after 8318 ms, with `last_agent_message` null and no child `token_count`. The driver did not kill that child before `task_complete`. The different-model role is therefore not confirmed, and the host Codex tag stays on `0.144.1-v2`. Do not treat TOML or ACP readback as that confirmation. Codex 0.144.1 remains unchanged and still has no such slot. Pi writes a user-level agent file with `model: provider/id:effort` and loads the image's real subagent extension. OpenCode writes `agent.subagent.model` and `variant`. An isolated smoke with main `grok-oauth/grok-4.6` effort `low` and role `grok-oauth/grok-4.7` effort `high` confirmed the Pi child model in `toolResult.details.results[].messages[]`. Pi child effort is configured `high` in the role file and is not independently read back: model confirmed, child effort configured high not independently read back. That is not an ACP child-effort readback. OpenCode's subagent message recorded variant `high`. The model will not necessarily call the child on every task.

## Adapters

| Harness | ACP entry | Resume | MCP | Model/effort check |
| --- | --- | --- | --- | --- |
| OpenCode 1.18.32 | native `opencode acp` | `loadSession` and `session/resume` if advertised | `session/new` `mcpServers`; connection is accepted only if the probe log shows `initialize` and `tools/list` | advertised config option must read back the requested value |
| Codex 0.144.1 | image adapter over pinned `codex app-server` | `thread/resume` only | config.toml plus `mcpServerStatus/list` and the probe log; a listed-but-unconnected server is a failure | `thread/start` result `model`, `modelProvider`, and `reasoningEffort` |
| Pi 0.85.1 | image adapter over pinned `pi --mode rpc` plus an extension that speaks MCP | `vulnharness follow-up` loads the saved session file with `pi --session` and checks `get_messages` for a prior user message before sending only the new human text. A missing session file fails closed. | extension `tools/list` plus the probe log | `set_model` response and `get_available_thinking_levels` |

These Pi and Codex adapters are not native ACP binaries. Live validation counts only when the pinned CLI runs and the MCP server's own log shows the connection. A stub that returns a tool list without that log is a failure.

## Unsupported in this subset

- HTTP and SSE MCP
- MCP `secretRef` and packaged dependencies such as `npx @latest`. A server env other than `VULNHARNESS_MCP_LOG`, a missing `content_sha256`, or an unpinned package command is rejected. This is not a secret-reference or dependency-lock design.
- Codex required role whose model or effort differs from main (spawn model is caller-selected; rejected, not implemented)
- more than one required child role. Pi and OpenCode pin a single native child slot.
- harness task-template expansion (`{{...}}`)
- mounting a host profile directory or host `models.json`, `config.toml`, or `opencode.json` into a v2 run
- writing back API keys; only `access`, `refresh`, and `expires` may be written back, and only when the harness declares them
- treating differing prompts, skills, routing, or MCP as an image-only comparison. An image-tag change with those other condition files unchanged is an image-only intervention; native system prompts are inside the image factor. Effective model behavior is still displayed and is not assumed equal.

Image tags for this contract: `vulnharness-pi:0.85.1-v2`, `vulnharness-codex:0.144.1-v2`, `vulnharness-opencode:1.18.32-v2`. Legacy four-file conditions are not rewritten.
