# Identity and content versions

Explicit-capacity inputs (`vulnharness.experiment-file/v2`) use condition
`vulnharness.experiment/v4`. Strict provider inputs
(`vulnharness.experiment-file/v3`) use `vulnharness.experiment/v5`.
Capacity-free input `/v1` and a fresh CLI start use condition `/v3`.
Continuing `/v4`/`/v5` retains declared per-model windows; it does not infer a
new window or drop the hashed one. These are data formats, not product
generations. All use six condition files and the same exact-byte hash algorithm.
Historical four-file, `/v2`, `/v3`, and `/v4` conditions remain readable and unchanged.

* Task input (separate from the condition): an immutable target tree digest
  plus the task-owned `AGENTS.md` digest. They are recorded in provenance and
  never enter the six-file condition hash.
* Condition: image tag, model routing (including explicit per-model context
  capacity in `/v4` and `/v5`), first prompt, committed Skills, and declared
  MCP source/lock/launch configuration. In `/v5` the hashed provider identity is
  the declared public upstream `https` endpoint plus `wire`; the local route
  alias and actual dial URL are run evidence. Context comes from hashed numbers,
  never catalog defaults. Output policy remains image-native; actual output
  requests and provider transport are run evidence, not claims of aligned
  output caps.
* Run: actual image digest and MCP prepared-tree digest. Installation receipts
  do not change MCP condition identity. Rebuilding under another image reuses
  dependency locks but does not enforce that image's old installation digest.
* Skills: clean Git origin/commit/path. No new dirty Skills digest or redundant
  per-skill checksum is published.
* MCP: npm exact versions with dependency locks, or full Git commits. Local
  single-file inputs are historical only. Python dependencies come from the
  image; only stdio transport is supported.
* Evidence: use Git/LFS versions where available. Hashing during extraction or
  cache checks remains an internal integrity check, not a new experiment factor.
* Target-path hashes/cache keys remain internal indexing tools.

The input JSON is not hashed independently; effective configuration is frozen
in `engine/<run>/experiment.json`. Credentials never enter conditions.
