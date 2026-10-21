# Harness image contract

The host launches one original interactive TUI per run, inside tmux. Image adapters own native configuration,
authentication conversion, skills discovery and subagent model routing.
See [experiment input](experiment-file.md) for the user-authored JSON.

| Feature | Pi 0.85.1 | Codex 0.145.0 | OpenCode 1.18.32 |
|---|---|---|---|
| Runtime | Native Pi TUI | Native Codex TUI | Native OpenCode TUI |
| Follow-up | Same TUI/session | Same TUI/thread | Same TUI/session |
| MCP registration | Generated list and native extension | Generated native TOML | Generated native JSON |
| Main model/effort | Config + native events | Config + native rollout | Config + native messages |
| Explicit v4/v5 context | `contextWindow`; native output | Catalog `context_window` + `max_context_window`; native output | `limit.context`; copy resolved native output |
| Required child route | Native model restriction | Native model catalog and default child model | Native agent configuration |
| Credentials | Shared API-key document | Shared API-key document | Shared API-key document |

## Manifest and runtime

`/opt/vulnharness/harness.json` declares the image ID, pinned version, native commands,
credential schema, skills location and trace locations. Official manifests use
`contract: "v3"`: this is a wire-contract revision, not a product edition.
`vulnharness.experiment/v3` identifies capacity-free six-file conditions;
`/v4` adds required hashed per-model capacity from experiment-file/v2.
`/v5` adds the strict provider identity from experiment-file/v3: the hashed
`models` document contains the declared upstream `https` endpoint and `wire`,
while the local route alias and actual dial `base_url` remain run provenance.
Input v1 and a fresh CLI start remain on `/v3`; no capacity is inferred.
Continuing `/v4`/`/v5` retains the declared window of each existing model name
and rejects a new model without a declaration instead of guessing or downgrading.
Historical four-file and `/v2`, `/v3`, `/v4` records remain readable and unchanged. These values
are not rewritten in stored records. Retired ACP manifests can be inspected for
historical evidence, but cannot launch new or resumed runs.

The `native` manifest declares `command`, `attach` and `attach_write` argument
arrays. The command implements `send`, accepting the first prompt as UTF-8 text on
stdin; attachment connects the existing original TUI, read-only by default.
Use `attach --write` for later human input. Startup health has a fresh token and
ready/error phase; it does not describe model acceptance, actual model execution,
turn completion or child execution. One-time submission is recorded before paste
to prevent automatic replay after a crash. No conversation observer, checkpoint,
turn counter or follow-up ledger is required. Judge derives those facts from native
trajectories. Historical sidecars remain readable and are not rewritten.

The shared Images runtime calls two image-local executables, `adapter/prepare`
and `adapter/launch`, under `/opt/vulnharness`. It contains no harness name
registry. A third-party image can implement these scripts in any language;
configuration conversion and native launch/resume are adapter responsibilities.
See the Images repository's `docs/adapter.md` for that optional reusable runtime
boundary. Core still only consumes the existing manifest/startup/send/attach
contract; it does not import image adapters.

For `save`, core serializes saves, briefly pauses the run container, and copies the
fixed evidence directories. It accepts intermediate evidence; saving does not
prove completion or eligibility for the benchmark. A `finally` restore runs even
on copy failure. Compression and atomic
publication happen after the container resumes. Stopped/removed containers need
no pause; an existing operator pause is refused. If Docker cannot restore the
container, save fails visibly and publishes nothing; the operator must recover it.
The two fixed contract paths are copied with `docker cp` when the container exists,
so native root-private files are preserved without changing source permissions or
using sudo. Removed-container exports use the immutable host files and require
ordinary read access.

The adapter generates private native configuration; host-native behavior files
are not mounted. API keys are staged read-only for the declared providers using
`vulnharness.auth/v1`, never included in condition identity, and never written back.
An external gateway owns OAuth refresh. `auth-migrate` preserves original profiles.

MCP is a separate condition factor. The relay must observe real `initialize` and
`tools/list` responses from this session; a leftover log or synthetic list is not
verification. Each run mounts an immutable content-addressed target. The task-owned
`AGENTS.md` is mounted at `/workspace/AGENTS.md`; a target's own root
`AGENTS.md` remains source data and is never promoted. Target and AGENTS
digests live in provenance, not in the six-file condition hash. See
[target-snapshot.md](target-snapshot.md).

Unsupported model routes, transports, or v4/v5 capacity fields fail before the
first prompt. A v4/v5 adapter must apply the declared context window for every
model or refuse the run; it may not substitute catalog windows. For v5, all
three adapters emit the fixed native provider key `vulnharness`; the route alias
is only a host credential/transport selector and changing it must not change
native configuration or behavior. Pi/Codex require `responses`; OpenCode's
pinned openai-compatible provider requires `chat_completions`. The declared wire
is hashed, and an adapter rejects a wire it cannot represent. A dial/upstream
mismatch requires explicit gateway metadata. Output limits,
safety margins, compaction and overflow recovery remain native policy.
OpenCode's schema requires an output field with context, so its adapter resolves
and copies the native output metadata without model inference. It does not
change the global output ceiling. Codex does not invent an output cap.
Equal declared context across Harnesses does not imply equal effective windows,
compaction thresholds, or output budgets. The declaration configures native
window metadata; it is not a gateway-enforced hard input-plus-output ceiling.

Native system prompts, delegation instructions and scheduling belong to the image.
Compilation proves configuration intent, not execution. Actual
child model/effort requires native traces. Pi child effort may be only configured,
not independently confirmed. A Codex child response rejected by the external gateway
does not invalidate observed routing, nor prove successful child completion.

## Building

Build in the separate [vulnharness-images](https://github.com/LioTree/vulnharness-images)
repository with `./build-images.sh`. Each `harnesses/<id>/Dockerfile` installs pinned upstream
software on the base image; there is one launch script and no alternate legacy
builder. Set `VULNHARNESS_PI_TAG`, `VULNHARNESS_CODEX_TAG` and
`VULNHARNESS_OPENCODE_TAG` to unused tags for changed recipes. A recorded image tag
must not be overwritten. New names use `<repository>:<native-version>-vh<packaging-version>`,
for example `vulnharness-codex:0.145.0-vh1.1.0`. Context values belong in the
experiment, not image tags. Use the recorded-image thin-layer build for audited
context-only upgrades; a fresh package installation is not equivalence evidence.

Host launch supports native-TUI images. Historical four-file and ACP-backed conditions can still be
read/exported for audit, but the retired ACP launch path is not available.
Native session files and actual execution image IDs are never replaced during
record normalization. A historical naming/capacity migration must retain the
original condition bytes/hash, a new identity where bytes changed, and the
explicit mapping. Cross-revision equivalence requires separate evidence; it
cannot be inferred from matching normalized names. Users do not select a
product generation.
