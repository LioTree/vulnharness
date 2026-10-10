# vulnharness

Run vulnerability-discovery experiments in pinned harness images with one host CLI.
Each condition fixes image, model routing, first prompt, skills and MCP; source,
runtime and provider transport are recorded separately on the run.

```sh
bin/vulnharness up --target /work/target --experiment-file /work/experiment.json
bin/vulnharness attach --target /work/target
bin/vulnharness attach --target /work/target --write  # enter later prompts in the native TUI
bin/vulnharness save --target /work/target /work/bench/project/case
```

- [Experiment file and lifecycle](docs/experiment-file.md)
- [Harness image contract](docs/harness-contract.md)
- [Example input](docs/examples/experiment.json)

`config.json` holds machine defaults. `auth.json` holds provider API keys; OAuth
refresh belongs to an external gateway. Each run freezes its effective config in
`~/.vulnharness/engine/<run>/experiment.json`. Nothing is generated in the target.

Official images, native configuration compilers, TUI launchers and image tests
live in [vulnharness-images](https://github.com/LioTree/vulnharness-images).
Run that repository's `build-images.sh`, then explicitly configure immutable image tags in `~/.vulnharness/config.json`. The CLI has no built-in harness or image default and never selects `latest`: an empty `harnesses` map is an error until the operator names each image. Any contract-compliant local or registry image can be used.

Each container keeps the original interactive Pi, Codex or OpenCode TUI in tmux.
`attach` is read-only by default; `attach --write` explicitly transfers keyboard
control to the existing TUI. It never creates a second agent. ACP is not used.
Saved evidence is judged separately in vulnharness-bench. Historical condition
files and archives remain readable; retired images are not launched.

`save` captures raw evidence, including intermediate runs. It briefly pauses the running container,
copies evidence to a temporary snapshot, then resumes it before compression.
Only a complete archive is published; failures leave no final run directory and
can be retried. A container already paused by an operator is not resumed by us.
