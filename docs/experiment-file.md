# Experiment input

`vulnharness up --experiment-file FILE` is the user-editable entry point for the
experiment inputs with defined, cross-image semantics. It accepts strict
UTF-8 JSON with schema `vulnharness.experiment-file/v1`,
`vulnharness.experiment-file/v2`, or `vulnharness.experiment-file/v3`. JSON is intentional:
it matches the machine records and condition files and has no YAML aliases or
implicit scalar conversions.

Input `/v1` compiles into `vulnharness.experiment/v3`; input `/v2` compiles
into `vulnharness.experiment/v4` with explicit model capacity. Input `/v3`
compiles into the strict `vulnharness.experiment/v5`, whose provider identity is
the declared upstream endpoint; v1/v2 remain readable for historical inputs.
All use the same six condition files (`schema`, `image`, `models`, `prompt.md`, `skills`,
`mcp`) and exact-byte hashing. Existing inputs are never silently upgraded.
Those condition files remain authoritative. The input JSON itself, provider endpoints, source
paths, credentials, runtime, and image digest are not added to the condition
hash.

## Example

See the capacity-free [v1 example](examples/experiment.json), the explicit-capacity
[v2 example](examples/experiment-capacity.json), the strict [v3 example](examples/experiment-strict.json), and their sibling prompt. The v1 example uses a fixed npm filesystem MCP;
replace its `skills` list with the repositories or local checkouts
for your experiment. Keep the input file and prompt outside the source target
directory so the harness cannot read them through `/workspace/target`.

```sh
vulnharness up \
  --target /work/targets/pymatgen-cve-2024-23346 \
  --experiment-file /work/experiments/pymatgen-codex.json \
  --fetch /work/bench/pymatgen/CVE-2024-23346/fetch.sh
```

The `image` must be an installed image listed in
`~/.vulnharness/config.json` under `harnesses[<harness.json id>]` (for example,
`harnesses.codex`). The CLI never supplies this tag.
Machine config is only the local default: image allowlisting, runtime, extra
hosts, and mounts. It is not a second copy of the experiment. The experiment
file owns the condition inputs below.

## Fields and path rules

- `schema`: `vulnharness.experiment-file/v1` (no capacity),
  `vulnharness.experiment-file/v2` (required capacity), or
  `vulnharness.experiment-file/v3` (strict provider identity and required capacity).
- `image`: exact configured image tag; it is written unchanged to the
  `image` condition file.
- `models.main`: `id` (`provider/model`) in `/v1` and `/v2`, or `model` (the
  exact model name) in `/v3`; `effort`; and `capacity` in `/v2` and `/v3`.
- `models.roles.subagent` (optional): one required `id` in `/v1`/`/v2` or
  `model` in `/v3`, `effort`, `required: true`, and `capacity` in `/v2`/`/v3`. This pins only the native
  child model/effort/capacity route; it does not define portable agent behavior.
- `prompt_file`: the literal first prompt. No harness template expansion or
  variable substitution occurs.
- `skills`: Git URLs or local checkout paths. Relative paths resolve against
  the JSON file's directory. This list is the only skill input in file mode;
  `config.json.skills` is not implicitly merged.
- `skills` must resolve to clean Git checkouts with an origin and full commit.
  Untracked/ignored content inside a mounted skill is rejected; commit changes
  before running. Local `file://` repositories work, but are not publicly retrievable.
- `mcp.servers`: stdio only, with an npm or Git `source`:
  npm needs `registry`, `package`, an
  exact `version`, and `bin`; Git needs `url`, a full `commit`, and `entry`.
  The host installs that source in the selected image before the run and
  freezes the resulting `package-lock` (`resolved` URL plus `integrity`) into
  the MCP condition. `npx`, `@latest`, and version ranges are rejected. Only
  `VULNHARNESS_MCP_LOG` is accepted in `env`.
- `providers` in `/v1` and `/v2`: exactly the providers used by the model
  routes, with `base_url` and `wire: "responses"`. Endpoint URLs cannot contain
  credentials, query strings, or fragments. Optional `gateway` metadata
  (`name`, `version`, `routing`) may identify an external gateway; it is
  recorded, not hashed.
- `providers` in `/v3`: exactly one entry. `base_url` is the actual dial URL;
  `upstream_base_url` is the required declared provider endpoint and is part of
  the condition identity; `wire` must be `responses` or `chat_completions`;
  optional `gateway` has `name` and `version`. `gateway` is required whenever the
  normalized dial `base_url` differs from `upstream_base_url`. The map key is a local route alias for credentials and
  native configuration, not provider identity. Dial URL, alias, and gateway
  metadata are provenance, not hashed. `upstream_base_url` must be a public
  `https` DNS URL without credentials, query, fragment, IP literal, localhost,
  or a single-label/private host.

These transport values are recorded in run provenance. In file mode they are
  authoritative. CLI mode uses the previous run snapshot, then `config.json`
  `providers`, then the legacy `providers.json`.
- `environment` (optional): `runtime`, `extra_hosts`, and `mounts`. These are
  not condition factors. Supplying them is an explicit environment choice.

### Strict provider identity (input v3 / condition v5)

The hashed `models` document has this shape:

```json
{
  "provider": {
    "upstream_base_url": "https://api.x.ai/v1",
    "wire": "responses"
  },
  "main": {
    "model": "grok-4.6",
    "effort": "xhigh",
    "capacity": {"context_tokens": 128000}
  },
  "roles": {
    "subagent": {
      "model": "grok-4.6",
      "effort": "xhigh",
      "required": true,
      "capacity": {"context_tokens": 128000}
    }
  }
}
```

The route alias (`providers.<alias>`), the actual dial `base_url`, and the
optional gateway name/version are execution transport/provenance. They are
not in the condition hash. All three adapters use the fixed native provider key
`vulnharness`; changing only the route alias must not change native behavior.
The declared upstream endpoint and `wire` are hashed because they change which
service/protocol receives the model request. The submitter is responsible for
the declaration; this is a grouping identity, not proof of the actual upstream.
A gateway that hides the upstream cannot make a formal v5 run with a guessed
URL. Local/private model endpoints are outside the v5 contract. An invalid
dial URL is rejected; a syntactically non-canonical dial is normalized. A
dial/upstream mismatch without gateway metadata is rejected; the gateway
remains provenance, not a hashed factor.

`upstream_base_url` normalization is syntactic only: lowercase scheme/host,
drop a default `:443`, strip repeated trailing slashes, and preserve path case.
DNS resolution, IP/name equivalence, and CDN aliasing are deliberately not
applied. Dot path segments, userinfo, query strings, fragments and control
characters are rejected.

All three adapters can run v5, but they must declare the wire they actually use:
Pi and Codex accept `responses`; OpenCode's pinned `@ai-sdk/openai-compatible`
provider accepts `chat_completions`. An adapter rejects a wire it cannot
represent, and the wire is hashed. Pi also cannot represent a colon in a differing
required child model name, so that combination fails closed. These are explicit
supported-subset limits, not claims of universal protocol equivalence.

### Explicit model context (input v2 / condition v4)

Every declared main/subagent slot must contain exactly:

```json
"capacity": {"context_tokens": 500000}
```

This is an author-supplied total context window (input plus generated tokens),
not an inferred model property. It is native window metadata for history
management, not a gateway-enforced Token ceiling: native accounting/overflow
handling remains in effect, and no Provider output cap is invented to force
input plus output below this number. It must be a positive JSON integer, not
bool, null, zero, or a string. The same full model ID must have identical capacity
in main and child slots, even at different efforts. The canonical `models`
JSON, including the context number, is hashed. No catalog window is substituted.
Input `/v1` rejects capacity. A fresh CLI start without an experiment file is capacity-free `/v3` and does not infer a window.
Continuing a `/v4` or `/v5` snapshot keeps that schema; v5 inherits capacity by
exact model name and requires the existing provider identity. `--model`, `--effort`, `--thinking`, and `--role`
may change an existing slot, including whitespace-only flags, but each full model ID keeps the
window already declared for that ID. A model ID with no single declared window is rejected;
pass an experiment-file. The CLI does not guess a window or downgrade `/v4`/`/v5`
to `/v3`.

Output limits deliberately remain the pinned Harness's native policy. The v4
input rejects `max_output_tokens` rather than accepting an unenforced setting.
This is **not** an output-budget-aligned comparison or a whole-run Token budget.
Record actual output settings/requests separately; omission is not unlimited.

All adapters apply context to every declared catalog model or refuse the run:

- Pi writes `contextWindow`, omitting `maxTokens` to retain native defaults.
- Codex writes `context_window` and `max_context_window` in its model catalog.
  Native safety margins, compaction rules, output behavior, and the complete
  upstream instruction template remain intact. A declared 500000 yields the
  pinned version's 475000 effective window, not a second external capacity.
- v5 applies the same capacity rules with exact model names; the route alias is
  not used as provider identity.
- OpenCode writes `limit.context`. Its pinned schema also requires `output`,
  so the adapter first resolves native model metadata **without generation**
  and copies the original `limit.output`. For the custom Grok route that value
  is 0, whose native request fallback is 32000; no global ceiling is changed.

Changing context can change when the unmodified Harness compacts, how much
history it sends, or how it clamps output. Those are intervention effects,
not additional algorithm changes. Before running, verify the selected windows
leave usable space under each native reserve/output policy; a positive integer
alone does not prove every small window is operationally usable.

v3 retains its previous behavior. v5 uses the strict provider identity above;
historical records may be normalized only
with original conditions/hashes and actual execution image IDs preserved in a
migration audit; renaming does not itself prove behavioral equivalence.

Paths in `prompt_file` and local `skills` entries are
resolved from the input file, not the process working directory. `~` is
expanded; environment variables are not. Runs do not copy the raw input
and do not create `project.json`. They freeze one effective
`engine/<run>/experiment.json` (factors, first prompt, skill sources and pins,
and the run environment). Only the input path/schema are recorded; no redundant
input-file hash is stored.
`experiment-public.json` is that same effective config without credential
material. Credentials are never accepted in this file.

## Conflict and lifecycle rules

`--experiment-file` is authoritative. It cannot be combined with `--harness`,
`--model`, `--effort`, `--thinking`, `--role`, `--mcp-file`, `--prompt-file`, or
`--task`; conflicts fail before fetch or container start. There is no implicit
overlay or precedence rule. CLI factor flags remain supported without
`--experiment-file`, using machine defaults and the frozen run snapshot.

Resume uses the run snapshot. A file-mode run can be continued from the CLI
once `experiment.json` exists; the input file is required again only when that
snapshot is missing. A change to the effective config, including provider
transport, requires `--new`. The old run's provenance is not rewritten.
Resume also refuses when the condition directory name, saved experiment,
provenance, or public record disagree, or when the saved schema is unknown or
the JSON has duplicate keys. That refusal does not rewrite the index, run
record, or compose file, and normalized history is not exempt.
`--fetch` is accepted for a fresh run and is refused for an existing run unless
`--new` creates another run. `--new` of the same condition keeps that run's
environment and dependency locks even if the machine defaults changed. Pass
`--refresh-environment` to take the current defaults; on an existing run that
flag is rejected and `--new` is required. `attach` and `save` operate on the
prepared run and do not need the input file again.

## Authentication

Official images read `~/.vulnharness/auth.json` (`vulnharness.auth/v1`):
`providers.<name> = {"type": "api_key", "key": "..."}`. Each run stages only
the providers declared by that experiment, mode `0600`, read-only. The image
adapter converts that document into the harness-native auth file. Official
images do not accept OAuth tokens and do not write credentials back.
`vulnharness auth-migrate` copies legacy profile API keys into the shared file
without deleting the old profiles; conflicting keys fail closed and one
provider's key is never used for another. Prefer an external gateway as the
only OAuth refresher, including when more than one gateway is involved, and
give containers only the gateway API key.

## MCP sources

New conditions contain only source, lock, launch parameters and declared tool
schemas. Prepared-directory digests live in the run snapshot/provenance and
cache receipts, not in the MCP factor. Different images can produce different
installation trees without changing the declared MCP identity. Each run still
verifies its own prepared tree. Historical `/v2` conditions and local-script
pins remain readable and are never rewritten. New runs reject `content_path`;
even a one-file server must use an npm package or a committed Git repository.

Preparation runs in the selected image's Node before any model call. The saved
source and lock are enough to rebuild the server; a local cache is only an
optimization and a tampered cache fails closed. npm install scripts run during
preparation because the package is the program the experiment selected; that
step has no credentials. A removed npm release fails clearly and is not
replaced by a newer version. A Git checkout with `package.json` must already
commit `package-lock.json`. Python servers can use the dependencies already in
the image; this contract does not fetch Python packages. Only stdio servers
are supported. The generic relay records each server's real `initialize` and
`tools/list` responses, including paginated tool lists, and verification
compares those schemas with the frozen list. HTTP and SSE MCP are outside this
contract.

## Scope

Subagent role descriptions, system instructions, tool permissions, and native
delegation behavior belong to the harness image factor by design; the
experiment does not attempt to align them across harnesses. The loader rejects
`agents` and `behavior` rather than silently treating them as portable inputs.
The `models.roles.subagent` entry independently pins only the required child
model, effort, and (in v2 inputs) capacity, not the child's behavior. No separate agent-definition factor
is planned for this contract.

Configuration receipts prove routing intent, not child execution. Verify actual
parent and child traces and completed tool results; a parent reply or an idle
screen alone does not establish child completion. Native TUI attachment is
read-only by default. Later human input is entered directly in that TUI.
