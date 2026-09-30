# vulnharness experiment v2

Schema: `vulnharness.experiment/v2`.

The editable input file is `vulnharness.experiment-file/v1`; it is compiled
into this existing six-file contract. See
[`experiment-file-v1.md`](experiment-file-v1.md) for field semantics, path
resolution, strict CLI conflict rules, and the runnable probe example.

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

A required role whose model or effort differs from main is not an ACP subagent API: each image routes its own native child. Codex 0.145.0 pins one `subagent` role with `agents.default_subagent_model`. Native `spawn_agent` also checks the model catalog. The adapter replaces the built-in catalog with only the declared models, cloned from the pinned upstream `gpt-5.6-sol` entry. Its `multi_agent_version=v2`, `tool_mode=code_mode_only`, and full native `base_instructions` remain intact; cloning `gpt-5.5` instead hid `spawn_agent`. `model/list` must show only the declared slugs before a turn. This model metadata and its native system prompt are part of the new image factor.

In an isolated Codex smoke, `spawn_agent` created a child rollout under `grok-oauth/grok-4.7` effort `high`, while the main rollout was `grok-oauth/grok-4.6` effort `low`; no GPT fallback appeared. The child did **not** complete: the external Grok gateway's `/v1/responses` path returned HTTP 422 because its upstream rejects Codex's `encrypted_content` content part. The adapter's native routing is observed, but this is not evidence of a completed child task or a solved run. The host defaults to `vulnharness-codex:0.145.0-v2`; the old 0.144.1 image and archives remain available and unchanged.

Pi writes a user-level agent file with `model: provider/id:effort` and loads the image's real subagent extension. OpenCode writes `agent.subagent.model` and `variant`. An isolated smoke with main `grok-oauth/grok-4.6` effort `low` and role `grok-oauth/grok-4.7` effort `high` confirmed the Pi child model in `toolResult.details.results[].messages[]`. Pi child effort is configured `high` in the role file and is not independently read back: model confirmed, child effort configured high not independently read back. OpenCode's subagent message recorded variant `high`. The model will not necessarily call the child on every task.

## Adapters

| Harness | ACP entry | Resume | MCP | Model/effort check |
| --- | --- | --- | --- | --- |
| OpenCode 1.18.32 | native `opencode acp` | `loadSession` and `session/resume` if advertised | `session/new` `mcpServers`; connection is accepted only if the probe log shows `initialize` and `tools/list` | advertised config option must read back the requested value |
| Codex 0.145.0 | image adapter over pinned `codex app-server` | `thread/resume` only | config.toml plus `mcpServerStatus/list` and the probe log; a listed-but-unconnected server is a failure | `thread/start` result `model`, `modelProvider`, and `reasoningEffort`; child routing checked from native rollout |
| Pi 0.85.1 | image adapter over pinned `pi --mode rpc` plus an extension that speaks MCP | `vulnharness follow-up` loads the saved session file with `pi --session` and checks `get_messages` for a prior user message before sending only the new human text. A missing session file fails closed. | extension `tools/list` plus the probe log | `set_model` response and `get_available_thinking_levels` |

These Pi and Codex adapters are not native ACP binaries. Live validation counts only when the pinned CLI runs and the MCP server's own log shows the connection. A stub that returns a tool list without that log is a failure.

## Unsupported in this subset

- HTTP and SSE MCP
- MCP `secretRef` and packaged dependencies such as `npx @latest`. A server env other than `VULNHARNESS_MCP_LOG`, a missing `content_sha256`, or an unpinned package command is rejected. This is not a secret-reference or dependency-lock design.
- Treating an incomplete or provider-rejected Codex child rollout as a completed child task
- more than one required child role. Pi and OpenCode pin a single native child slot.
- harness task-template expansion (`{{...}}`)
- mounting a host profile directory or host `models.json`, `config.toml`, or `opencode.json` into a v2 run
- writing back API keys; only `access`, `refresh`, and `expires` may be written back, and only when the harness declares them
- treating differing prompts, skills, routing, or MCP as an image-only comparison. An image-tag change with those other condition files unchanged is an image-only intervention; native system prompts are inside the image factor. Effective model behavior is still displayed and is not assumed equal.

Native subagent roles, role instructions, tool permissions, and delegation are
also part of the image factor. Only the declared main/required-child model and
effort routing is a separate `models` factor; no portable `agents` factor is
needed or supported.

Current image tags for this contract: `vulnharness-pi:0.85.1-v2`, `vulnharness-codex:0.145.0-v2`, and `vulnharness-opencode:1.18.32-v2`. The 0.144.1 Codex image and legacy four-file conditions remain unchanged.
