# Experiment input

`vulnharness up --experiment-file FILE` is the user-editable entry point for the
experiment inputs with defined, cross-image semantics. It accepts strict
UTF-8 JSON with schema `vulnharness.experiment-file/v1`. JSON is intentional:
it matches the machine records and condition files and has no YAML aliases or
implicit scalar conversions.

The input schema is **not** a new condition schema. It compiles into the
`vulnharness.experiment/v3` six-file condition (`schema`, `image`,
`models`, `prompt.md`, `skills`, `mcp`). Those files and their current exact-byte
hashing remain authoritative. The input JSON itself, provider endpoints, source
paths, credentials, runtime, and image digest are not added to the condition
hash.

## Example

See [`examples/experiment.json`](examples/experiment.json) and
its sibling prompt. The example uses a fixed npm filesystem MCP;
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
`harnesses.codex`, for example `vulnharness-codex:0.145.0-native3`).
Machine config is only the local default: image allowlisting, runtime, extra
hosts, and mounts. It is not a second copy of the experiment. The experiment
file owns the condition inputs below.

## Fields and path rules

- `schema`: exactly `vulnharness.experiment-file/v1`.
- `image`: exact configured image tag; it is written unchanged to the
  `image` condition file.
- `models.main`: `id` (`provider/model`) and `effort`.
- `models.roles.subagent` (optional): one required `id`, `effort`, and
  `required: true`. This pins only the native child model/effort route; it
  does not define portable agent behavior.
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
- `providers`: exactly the providers used by the model routes, with `base_url`
  and the currently supported `wire: "responses"`. Endpoint URLs cannot
  contain credentials, query strings, or fragments. Optional `gateway`
  metadata (`name`, `version`, `routing`) may identify an external gateway; it
  is recorded, not hashed. These transport values are recorded in run
  provenance, not hashed into the condition. In file mode they are authoritative.
  CLI mode uses the previous run snapshot, then `config.json` `providers`, then
  the legacy `providers.json`.
- `environment` (optional): `runtime`, `extra_hosts`, and `mounts`. These are
  not condition factors. Supplying them is an explicit environment choice.

Paths in `prompt_file`, local `skills` entries, and MCP `content_path` are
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
`--fetch` is accepted for a fresh run and is refused for an existing run unless
`--new` creates another run. `--new` of the same condition keeps that run's
environment and dependency locks even if the machine defaults changed. Pass
`--refresh-environment` to take the current defaults; on an existing run that
flag is rejected and `--new` is required. `follow-up` and `save` operate on the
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
model and effort, not the child's behavior. No separate agent-definition factor
is planned for this contract.

Configuration receipts prove routing intent, not child execution. Verify actual
parent and child traces and completed tool results; a parent reply or an idle
screen alone does not establish child completion. Native TUI attachment is
read-only by default. Human follow-up is serial: wait until the preceding turn
finishes before submitting another prompt.
