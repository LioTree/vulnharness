# Target snapshots and task AGENTS

A target is task input, not an experiment factor. It is prepared once, hashed,
and shared read-only by every run that uses the same bytes.

## What a run binds

```text
six condition files      experiment factors (image, model, prompt, skills, mcp, schema)
target tree digest       source bytes and ordinary modes/symlinks
AGENTS.md digest         task-owned instruction contract
```

The target and AGENTS digests are recorded in `provenance.json`; they are not
part of the six-file condition hash. Two runs are target-aligned only when both
digests match.

## Storage

```text
~/.vulnharness/targets/
  objects/sha256/<digest>/tree/       immutable prepared tree
  objects/sha256/<digest>/manifest.json
  staging/<uuid>/                     private preparation, never mounted
  agents/sha256/<sha256>              frozen task AGENTS.md
  leases/<digest>/<run-id>            run lease (Phase A)
```

One object serves all read-only runs. No per-run 6 GB copy.

## Commands

```sh
# First use: import a quiescent directory, or run a fetch script in staging
vulnharness up --target ./source --agents ./case/AGENTS.md ...

# Reuse the prepared object without importing again
vulnharness up --target ./source --target-object <digest> --agents ./case/AGENTS.md ...

# A fetch script runs with cwd in fresh staging, not in ./source
vulnharness up --target ./logical-name --fetch ./case/fetch.sh --agents ./case/AGENTS.md ...
```

`--target` remains the logical locator/index key. The container mounts the
prepared object, not the mutable caller directory. A historical run without
`target.json` keeps its original bind and is displayed as unknown, not
backfilled.

Phase A still executes the fetch script on the host. The fresh cwd prevents
ordinary relative writes to the caller tree, but it is **not** a sandbox: an
arbitrary script can use absolute paths, its own directory, external hardlinks
or other host tools. Preparation is trusted; untrusted acquisition and public
reconstruction are Phase B. External hardlinks are materialized into
independent inodes before publication, and background writers in the fetch
process group are terminated, but neither fact makes host execution safe.

## AGENTS

The case-level `AGENTS.md` is mounted read-only at `/workspace/AGENTS.md`.
Target source may contain its own `AGENTS.md`; it stays under
`/workspace/target/` as untrusted audit data and is never promoted to the
workspace root. The launcher bridge only removes a symlink left by the old
image; it never copies target AGENTS.

## Digest policy

`vulnharness.target-tree/v1` covers every published entry: root and empty
directories, file bytes, ordinary `0777` mode bits, and symlink target bytes.
It rejects absolute or escaping symlinks, special files and setuid/setgid/sticky
modes. It ignores mtime, uid/gid, inode identity, xattrs and host paths.

Official recipes should export a source tree without `.git`. A local import
that keeps `.git` hashes it in full; do not describe that tree as reconstructible
from its HEAD commit alone.

## Phase boundary

Phase A (implemented) provides local import, fetch-to-staging, immutable store,
digest provenance, task AGENTS mount, run/project uniqueness, index locking and
mount-overlap checks. It does **not** prove that a third party can reconstruct
the target: that needs a pinned `target.lock.json`, an isolated builder and an
independent matching rebuild (Phase B).
