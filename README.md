# vulnharness

Run vulnerability-discovery experiments in pinned harness images with one host CLI.
Each condition fixes image, model routing, first prompt, skills and MCP; source,
runtime and provider transport are recorded separately on the run.

```sh
bin/vulnharness up --target /work/target --experiment-file /work/experiment.json
bin/vulnharness attach --target /work/target
bin/vulnharness follow-up --target /work/target --text-file /work/follow-up.md
bin/vulnharness save --target /work/target /work/bench/project/case
```

- [Experiment file and lifecycle](docs/experiment-file.md)
- [Harness image contract](docs/harness-contract.md)
- [Example input](docs/examples/experiment.json)

`config.json` holds machine defaults. `auth.json` holds provider API keys; OAuth
refresh belongs to an external gateway. Each run freezes its effective config in
`~/.vulnharness/engine/<run>/experiment.json`. Nothing is generated in the target.

Build images with `./build-images.sh`. Recorded image tags and schema identifiers
are immutable data-format identities, not separate user-facing product editions.
There is one supported ACP launch path. Saved evidence is judged in vulnharness-bench.
