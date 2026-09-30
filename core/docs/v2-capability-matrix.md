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

In an isolated Codex smoke, `spawn_agent` created a child rollout under `grok-oauth/grok-4.7` effort `high`, while the main rollout was `grok-oauth/grok-4.6` effort `low`; no GPT fallback appeared. The child did **not** complete: the external Grok gateway's `/v1/responses` path returned HTTP 422 because its upstream rejects Codex's `encrypted_content` content part. The adapter's native routing is observed, but this is not evidence of a completed child task or a solved run. The retained `vulnharness-codex:0.145.0-v2` image still has that facade. The host short name is `vulnharness-codex:0.145.0-acp1.1.9-r1`. The scratch below used the retained `0.145.0-acp1.1.9` image. The 0.144.1 image and archives remain unchanged.

Pi writes a user-level agent file with `model: provider/id:effort` and loads the image's real subagent extension. OpenCode writes `agent.subagent.model` and `variant`. An isolated smoke with main `grok-oauth/grok-4.6` effort `low` and role `grok-oauth/grok-4.7` effort `high` confirmed the Pi child model in `toolResult.details.results[].messages[]`. Pi child effort is configured `high` in the role file and is not independently read back: model confirmed, child effort configured high not independently read back. OpenCode's subagent message recorded variant `high`. The model will not necessarily call the child on every task.

## Adapters

| Harness | ACP entry | Resume | MCP | Model/effort check |
| --- | --- | --- | --- | --- |
| OpenCode 1.18.32 | native `opencode acp` | `loadSession` and `session/resume` if advertised | `session/new` `mcpServers`; connection is accepted only if the probe log shows `initialize` and `tools/list` | advertised config option must read back the requested value |
| Codex 0.145.0 + `@agentclientprotocol/codex-acp` 1.1.9 (`992299d7d54c`, tarball sha256 `69bf9e55664300cd0618da8a4eddcce275c2f76cf6d24b03f5d625d659cf85d9`) on tag `vulnharness-codex:0.145.0-acp1.1.9-r1` | published `codex-acp` over pinned `codex` 0.145.0 via `CODEX_PATH`; image glue only maps a matching native model id to `provider/model` and records the native `configOptions` | advertised `loadSession` / `session/resume` | ACP `session/new` and load/resume `mcpServers` only; `config.toml` must not contain `mcp_servers`, or the adapter drops a same-named ACP server | mature adapter `configOptions` `model` and `reasoning_effort`; the glue does not rewrite a mismatch |
| Pi 0.85.1 | image adapter over pinned `pi --mode rpc` plus an extension that speaks MCP | `vulnharness follow-up` loads the saved session file with `pi --session` and checks `get_messages` for a prior user message before sending only the new human text. A missing session file fails closed. | extension `tools/list` plus the probe log | `set_model` response and `get_available_thinking_levels` |

The Pi adapter is not a native ACP binary. The Codex `0.145.0-acp1.1.9` image starts the published adapter, not the older in-tree `codex_acp.py` facade. That facade remains only in the retained `0.145.0-v2` and `0.144.1` images. Live validation still requires the pinned CLI and the MCP server's own log. A stub that returns a tool list without that log is a failure.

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

Current image tags for this contract: `vulnharness-pi:0.85.1-v2`, `vulnharness-codex:0.145.0-acp1.1.9-r1`, and `vulnharness-opencode:1.18.32-v2`. `0.145.0-acp1.1.9` remains the fa6dbe0 image and is not overwritten. The Codex `0.145.0-v2` and `0.144.1` images, and legacy four-file conditions, remain unchanged. r1 keeps the same pinned adapter and Codex CLI; its glue waits for probe events appended after that session's baseline and fails closed on timeout or a corrupt log. Scratch `/tmp/opencode/codex-acp-smoke/home/runs/v2-codex-acp-live/tasks/141c195c1f39/runs/20260930T070011Z` used the retained `0.145.0-acp1.1.9` tag, not r1. ACP `session/new` and later `session/load` both put `mcp_servers.probe` on the Codex app-server request; `config.toml` had no `mcp_servers`. The probe log shows `initialize` and `tools/list` for both turns. The model replied `PARENT` and then `SECOND` on the same session `01a0f11d-2475-7650-8fd0-006425e4645c`, but it did not emit `tools/call`. Native `configOptions` read back `grok-4.6` and `reasoning_effort=low`; the image glue mapped the model id to `grok-oauth/grok-4.6` only after that match. The rollout model is `grok-4.6` with no GPT. This scratch is not scored. An offline `--network none` handshake on the same image also read back `grok-4.6` / `low` and showed only `grok-4.6` and `grok-4.7` in the model option list while a required child role compiled `default_subagent_model=grok-4.7`.
