# VulnHarness

VulnHarness 是面向 Coding Agent 多变量并行实验的容器化运行工具。它让 Pi、OpenCode、Codex、Grok Build 等 Agent 在隔离容器中从同一份任务材料出发，使用各自的配置文件运行，并按场次自动归档输入快照、产物与完整会话轨迹。

## 为什么需要 VulnHarness

面对同一个任务，不同的 Harness、模型、提示词或工具组合，往往会带来截然不同的结果。但手动做横向对比非常麻烦，既要保证每次运行的初始状态一致、工作区互不污染，又要同时管理多个后台会话的接入、暂停与恢复；运行结束后，还得把零散的配置、产物和执行轨迹一一对齐。

VulnHarness 将容器隔离、输入快照与生命周期管理集成，从而随时能拉起一组标准化的对照实验，把“凭感觉评估”变成可复现、可复盘的确定结果。

## 安装

需要 Python 3.11+、Git 和当前用户可访问的 Docker。在仓库根目录安装 CLI：

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

构建基础镜像与所需 Harness 镜像（全部镜像与版本说明见[镜像说明](docs/images.md)）：

```sh
make base
make pi PI_VERSION=1.10.0
make codex CODEX_VERSION=0.177.3
```

## 快速开始

假设你要用同一任务对比两份 `AGENTS.md`，或对比 Pi 与 Codex 的表现。典型的实验目录长这样：

```text
my-eval/
├── target/               # 只读任务材料（源码、文档、样本等）
├── prompt.md             # 首条任务说明，约定最终产物写入 /workspace/artifacts
├── AGENTS.md             # 实验指令文件
├── pi/                   # Pi 配置目录
│   └── settings.json
└── experiment.json       # VulnHarness 容器与输入清单
```

### 1. 准备密钥

在 `~/.vulnharness/.env`（建议权限 `0600`）中保存模型服务密钥：

```dotenv
OPENAI_API_KEY=sk-...
```

### 2. 准备配置

`pi/settings.json`：

```json
{
  "defaultProvider": "openai",
  "defaultModel": "gpt-5.4",
  "defaultThinkingLevel": "medium"
}
```

`experiment.json` 描述容器、输入文件和需要注入的密钥名（完整字段见[配置参考](docs/configuration.md)）：

```json
{
  "image": "vulnharness-pi:1.10.0-vh0.2.0",
  "prompt_file": "./prompt.md",
  "config": "./pi",
  "files": [
    { "source": "./AGENTS.md", "target": "/workspace/AGENTS.md" }
  ],
  "secrets": ["OPENAI_API_KEY"]
}
```

### 3. 启动一组并行对照

在 `my-eval/` 目录下启动第一场运行。结果默认保存在 `experiment.json` 同级的 `runs/` 目录；做多组对照时可用 `--runs-dir` 指定统一的输出目录，将同批实验汇总在一起：

```sh
vulnharness new --experiment ./experiment.json --target ./target --runs-dir ./runs/audit-01
```

`--target` 将本地目录只读挂载到 `/workspace/target`。省略时，该目录位于容器内，可由 [setup_script](docs/configuration.md#setup_script) 准备材料，也可以留空。

接着只替换一个变量再启动对照组（例如更换一份 `AGENTS.md`，或换另一份使用 Codex 镜像的配置），指向同一个 `--runs-dir`：

```sh
vulnharness new --experiment ./experiment.json --target ./target \
  --runs-dir ./runs/audit-01 --file ./AGENTS-strict.md:/workspace/AGENTS.md
```

两场运行各自在后台容器里启动，互不干扰。随时接入任意一场的 TUI 观察进展或直接追问：

```sh
vulnharness attach <run-id>
```

按 `Ctrl-\` 断开终端，容器与 Agent 继续在后台运行。运行结束后，直接在工作区的 `./runs/audit-01/<run>/` 下就能对比每场结果：

- `input/`：本次实际使用的冻结配置、提示词与文件快照；
- `output/artifacts/`：容器内 `/workspace/artifacts` 保存的产出物；
- `output/trajectory/`：Harness 会话轨迹。

## 常用命令

| 命令 | 作用 |
| --- | --- |
| `vulnharness new` | 冻结输入并创建运行；支持 `--runs-dir`、`--prompt`、`--file`、`--env-file`、`--attach`。 |
| `vulnharness ls` | 列出正在运行的任务；支持 `-a/--all`、`--runs-dir <dir>`、`--json`，按创建时间倒序。 |
| `vulnharness inspect <run-id>` | 查看运行元数据、目录路径与容器状态。 |
| `vulnharness attach <run-id>` | 接入运行中的容器终端（`Ctrl-\` 断开）。 |
| `vulnharness stop <run-id>` | 停止并保留容器及容器内可写工作文件，可无损 `resume`。 |
| `vulnharness down <run-id>` | 停止并删除容器，保留 `input/`、`output/artifacts/` 与 `output/trajectory/`。 |
| `vulnharness resume <run-id>` | 恢复容器并续接原会话；容器已 `down` 时自动重建容器、重铺初始文件并续接原会话。 |
| `vulnharness rm <run-id>...` | 停止并删除指定运行（或 `--runs-dir <dir>` 下全部运行）对应的容器与本地记录。 |

在界面内退出 Harness 后，容器会保留并退回到交互式 `bash`，方便继续检查现场或手动运行命令；在 `bash` 中执行 `exit`（或在宿主机执行 `vulnharness stop`）后容器才会停止并保留。

## 文档

- [配置参考](docs/configuration.md)：`experiment.json` 完整字段、四类输入原语（`config` / `files` / `mounts` / `setup_script`）、密钥注入与生命周期语义。
- [镜像说明](docs/images.md)：Pi、OpenCode、Codex、Grok Build 镜像用法、多容器认证、嵌套 Docker 与自定义镜像约定。
