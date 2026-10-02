# Identity and content versions

New runs use `vulnharness.experiment/v3`; this is a data format, not a product
generation. The six condition files retain their exact-byte hash algorithm.
Historical four-file and `/v2` conditions remain unchanged.

* Condition: image tag, model routing, first prompt, committed Skills, and
  declared MCP source/lock/launch configuration.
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
