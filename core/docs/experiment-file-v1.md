# Unified V2 experiment input

`vulnharness up --experiment-file FILE` is the user-editable entry point for the
V2 inputs that already have defined, cross-image semantics. It accepts strict
UTF-8 JSON with schema `vulnharness.experiment-file/v1`. JSON is intentional:
it matches the machine records and condition files, has no YAML aliases or
implicit scalar conversions, and makes an exact source-file digest
unambiguous.

The input schema is **not** a new condition schema. It compiles into the
existing `vulnharness.experiment/v2` six-file condition (`schema`, `image`,
`models`, `prompt.md`, `skills`, `mcp`). Those files and their current exact-byte
hashing remain authoritative. The input JSON itself, provider endpoints, source
paths, credentials, runtime, and image digest are not added to the condition
hash.

## Example

See [`examples/experiment-file-v1.json`](examples/experiment-file-v1.json) and
its sibling prompt. The example uses the fixed local MCP probe already shipped
with core; replace its `skills` list with the repositories or local checkouts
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
`harnesses.codex`). Machine config still owns image allowlisting, runtime,
extra hosts, mounts, and profile locations; the experiment file owns the V2
condition inputs below.

## Fields and path rules

- `schema`: exactly `vulnharness.experiment-file/v1`.
- `image`: exact configured image tag; it is written unchanged to the V2
  `image` condition file.
- `models.main`: `id` (`provider/model`) and `effort`.
- `models.roles.subagent` (optional): one required `id`, `effort`, and
  `required: true`. This pins only the V2 native child model/effort route; it
  does not define portable agent behavior.
- `prompt_file`: the literal first prompt. No harness template expansion or
  variable substitution occurs.
- `skills`: Git URLs or local checkout paths. Relative paths resolve against
  the JSON file's directory. This list is the only skill input in file mode;
  `config.json.skills` is not implicitly merged.
- `mcp.servers`: the existing V2 pinned stdio MCP schema. `content_path`, when
  present, resolves relative to the JSON file and its bytes must match the
  declared `content_sha256`. Only `VULNHARNESS_MCP_LOG` is accepted in `env`.
- `providers`: exactly the providers used by the model routes, with `base_url`
  and the currently supported `wire: "responses"`. Endpoint URLs cannot
  contain credentials, query strings, or fragments. These transport values
  override `~/.vulnharness/providers.json` in file mode and are recorded in
  run provenance, not hashed into the condition.

Paths in `prompt_file`, local `skills` entries, and MCP `content_path` are
resolved from the input file, not the process working directory. `~` is
expanded; environment variables are not. The original JSON bytes are copied to
the private run engine directory and their SHA-256 is recorded as
`provenance.json.experiment_input`; they are not mounted in the target and are
not copied into a public case. The effective condition files, `experiment-public.json`,
and provenance are what `save` persists. Credentials are never accepted in
this file: configure OAuth/API secrets in the harness-specific profile and let
the image adapter stage only its declared secret under
`/run/vulnharness/secrets`.

## Conflict and lifecycle rules

`--experiment-file` is authoritative. It cannot be combined with `--harness`,
`--model`, `--effort`, `--thinking`, `--role`, `--mcp-file`, `--prompt-file`, or
`--task`; conflicts fail before fetch or container start. There is no implicit
overlay or precedence rule. Calls using the legacy flags remain supported
without `--experiment-file` and continue using the existing machine/project
defaults.

Pass the same file again to `up` when resuming a file-based V2 run. A changed
input file that resolves to the same six condition files (for example, a
provider endpoint change) requires `--new`; the old run's provider provenance
is not rewritten. `--fetch` is accepted for a fresh run and is refused for an
existing file-based run unless `--new` creates another run. `--new` takes every
V2 factor from the supplied file rather than mixing it with the previous
condition. `follow-up` and `save` operate on the prepared run and do not need
the input file again.

## Deliberately not in V2

V2 has no portable file format for an agent's role description/system
instruction, tools, delegation policy, or prompt-injection precedence. The
loader rejects `agents` and `behavior`; it will not silently hash these under
the existing six-file schema or pretend that different native harness features
are equivalent. The present model role only routes one required native child
model and effort. A new independently aligned `agents` factor and V3 schema,
or a decision to keep such behavior image-native, needs an explicit contract
decision before implementation.

The Codex child route remains distinct from child execution success: the
known external `/v1/responses` rejection of encrypted Codex child content is a
gateway limitation, not evidence that a child task completed.
