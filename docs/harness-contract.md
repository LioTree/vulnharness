# Harness image contract

The host launches one ACP session per run. Image adapters own native configuration,
authentication conversion, skills discovery and subagent model routing.
See [experiment input](experiment-file.md) for the user-authored JSON.

| Feature | Pi 0.85.1 | Codex 0.145.0 | OpenCode 1.18.32 |
|---|---|---|---|
| ACP | Bridge over Pi RPC | Pinned codex-acp 1.1.9 | Native ACP |
| Follow-up | Saved native session | Load saved thread/rollout | Load saved session |
| MCP registration | ACP server list and native extension | ACP server list | ACP server list |
| Main model/effort | Compile, then read back | Compile, then read back | Compile, then read back |
| Required child route | Native model restriction | Native model catalog and default child model | Native agent configuration |
| Credentials | Shared API-key document | Shared API-key document | Shared API-key document |

## Manifest and runtime

`/opt/vulnharness/harness.json` declares the image ID, pinned version, ACP command,
credential schema, skills location and trace locations. Official manifests use
`contract: "v2"`: this is a wire-contract revision, not a product edition.
`vulnharness.experiment/v3` identifies the current six-file condition format;
historical `/v2` records remain unchanged. These values
remain stable so stored conditions and installed images still work.

The adapter generates private native configuration; host-native behavior files
are not mounted. API keys are staged read-only for the declared providers using
`vulnharness.auth/v1`, never included in condition identity, and never written back.
An external gateway owns OAuth refresh. `auth-migrate` preserves original profiles.

MCP is a separate condition factor. The relay must observe real `initialize` and
`tools/list` responses from this session; a leftover log or synthetic list is not
verification. Unsupported model routes or transports fail before the first prompt.

Native system prompts, delegation instructions and scheduling belong to the image.
ACP model read-back confirms the main configuration, not child execution. Actual
child model/effort requires native traces. Pi child effort may be only configured,
not independently confirmed. A Codex child response rejected by the external gateway
does not invalidate observed routing, nor prove successful child completion.

## Building

Run `./build-images.sh`. Each `harnesses/<id>/Dockerfile` installs pinned upstream
software on the base image; there is one launch script and no alternate legacy
builder. Set `VULNHARNESS_PI_TAG`, `VULNHARNESS_CODEX_TAG` and
`VULNHARNESS_OPENCODE_TAG` to unused tags for changed recipes. A recorded image tag
must not be overwritten. Existing tags with historical suffixes stay unchanged;
new tags do not need a product-generation suffix.

Host launch supports only ACP images. Historical four-file conditions can still be
read/exported for audit, but the retired non-ACP launch path is not available.
Native session files, condition bytes, image identities and archive contents are
never migrated in place. The readiness marker name in installed images is retained
as a compatibility detail; users do not select a product generation.
