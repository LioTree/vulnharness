# VulnHarness

VulnHarness 是面向 Agent 控制变量实验 的容器化运行工具。它将 Pi Teams、Codex、OpenCode 等 Harness 放进隔离容器中，锁定 目标环境、模型、智能体框架、提示词、Skills 与 MCP 等核心变量，确保每次对照只改变指定变量，并完整留存原始会话轨迹，用于代码审计等复杂任务的横向评测。

## 为什么需要 VulnHarness

**同一个代码审计任务，换一套 Harness，结果会怎样？** 也可以固定 Harness，比较模型、提示词、Skills 或 MCP 工具对成功率、耗时与 Token 消耗的影响。

手动控制变量进行实验往往非常繁琐：改一项配置很简单，但要让每次重复运行都从相同的目标状态和独立会话开始，管理多组不同 Harness 实验的启动、中断与恢复，再将每场运行的配置、轨迹和产物准确对应起来，需要不少额外工作。VulnHarness 将这些重复操作统一管理，让研究者更方便地把一次尝试扩展为一组可比较的实验。

[VulnHarness Bench](https://github.com/LioTree/vulnharness-bench) 用于分享实验配置、会话轨迹、产物和核验结果。

## 实验配置与 Harness 镜像

VulnHarness 用一份统一配置文件 `experiment.json` 定义实验方案：选择哪个 Harness 镜像、使用什么模型与推理强度、传入什么提示词，以及加载哪些 Skills 和 MCP 工具。

每个 Harness 镜像提供特定版本的 Harness 及其基础运行依赖，负责将统一配置转换为该 Harness 的原生配置，并处理启动、终端接入和会话恢复。

## 安装

需要 Python 3.11+、Git 和当前用户可访问的 Docker。在 Core 仓库根目录执行：

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

下文先用 Pi 镜像 `vulnharness-pi-extended:0.1.0`。如需构建，在 [Images 仓库](https://github.com/LioTree/vulnharness-images)的根目录依次执行 `make base` 和 `make pi-extended`。

## 运行一个实验

在自己的实验目录中准备三项输入：

- `target/`：本次任务要用的源码、数据或其他材料。
- `prompt.md`：给 Agent 的任务说明。容器内的材料在 `/workspace/target`，需要留存的产物写入 `/workspace/artifacts`。
- `experiment.json`：本次使用的镜像与模型配置，格式见下文。

### 准备配置

用 `mkdir -p ~/.vulnharness` 创建配置目录，在 `~/.vulnharness/auth.json` 中填入 CommandCode API key。

```json
{
  "schema": "vulnharness.auth/v1",
  "providers": {
    "commandcode": { "type": "api_key", "key": "YOUR_API_KEY" }
  }
}
```

将下面的配置保存为 `experiment.json`。更换模型服务时，按[配置参考](docs/configuration.md)调整 `providers` 和 `models.main`。

```json
{
  "schema": "vulnharness.experiment-file/v1",
  "image": "vulnharness-pi-extended:0.1.0",
  "models": {
    "main": { "model": "commandcode/deepseek/deepseek-v4.1-flash", "effort": "low" }
  },
  "providers": {
    "commandcode": {
      "base_url": "https://api.commandcode.ai/provider/v1",
      "wire": "chat_completions",
      "upstream_base_url": "https://api.deepseek.com"
    }
  },
  "prompt_file": "./prompt.md"
}
```

### 启动与对照

在实验目录中启动第一场运行：

```sh
vulnharness new --experiment ./experiment.json --target ./target
```

`new` 将目标目录只读挂载到容器，返回运行 ID（`run_id`）和宿主机上的运行目录（`run_dir`）。用 `vulnharness attach <run-id>` 接入原生界面。按 `Ctrl-b` 再按 `d` 断开，运行会继续。

要与 OpenCode 对照，先准备好镜像（可在 Images 仓库执行 `make opencode`）。在实验目录中只改 `experiment.json` 的 `image` 为 `vulnharness-opencode:0.1.0`，再执行同一条 `new` 命令。

两次运行各有自己的 `run_dir`。打开 `input/experiment.json` 核对每场使用的配置，在 `output/artifacts/` 比较产物，在 `output/trajectory/` 查看各自的会话轨迹。

### 查看、接入、停止与恢复

`vulnharness ls` 只列出正在运行的任务，`vulnharness ls -a`（`--all`）列出全部。两种模式都按创建时间从新到旧排序，也可以加 `--json`。

列表显示运行 ID、镜像、实验目录名、距创建的时间和状态。运行中的容器在 `STATUS` 列显示本次启动后的时长（如 `Up 5 minutes`）。需要完整路径、精确创建时间或最近一次成功启动时间，使用 `vulnharness ls --json`。

| 命令 | 作用 |
| --- | --- |
| `vulnharness inspect <run-id>` | 查看运行状态和目录。 |
| `vulnharness attach <run-id>` | 接入正在运行的 Harness 界面。 |
| `vulnharness stop <run-id>` | 停止并保留容器。 |
| `vulnharness down <run-id>` | 停止并删除容器，保留会话与产物。 |
| `vulnharness resume <run-id>` | 重新启动原容器，接续会话。原容器已删除时，重建容器并挂载原目标和会话数据。 |

Harness 进程退出时，容器也会停止并保留。

### 通过脚本准备任务材料

```sh
vulnharness new --experiment ./experiment.json --fetch ./fetch.sh
```

同一脚本路径使用固定的准备目录 `~/.vulnharness/targets/<target-id>/target/`，`<target-id>` 由 Core 按脚本的宿主机绝对路径分配。脚本在该目录中准备代码、数据、配置等任务材料，成功返回 `0`，失败返回非零退出码。Core 仅在成功后记录准备完成及实际执行的脚本，并将该目录只读挂载到容器的 `/workspace/target`。

后续运行自动复用已准备的目录；脚本失败或目录被删除时重新执行。同一目标的并发启动共用一次准备过程，其余运行等待准备完成。需要重新准备时，在使用 `--fetch` 的 `new` 命令中添加 `--refetch`。

fetch 准备的任务材料保存在上述共享目录中，`stop`、`down` 和 `resume` 均不重新执行脚本。复用这些材料的运行在导出时也会带上实际使用的 `fetch.sh`。
