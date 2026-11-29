# VulnHarness

VulnHarness 是面向 Agent 控制变量实验的容器化运行工具。它将 Pi、OpenCode、Codex、Grok Build 等 Coding Agent 放入隔离容器，以只读方式提供目标材料，直接透传各 Harness 原生配置，并按场次持久化归档产物与完整会话轨迹，便于代码审计、技术写作等复杂任务的并行对照与复盘。

## 架构概览

本仓库采用单仓结构，同时维护 Core CLI 与官方薄镜像：

- **Core（`src/vulnharness/`）**：只负责实验清单解析、输入快照冻结、凭据注入、Docker 容器生命周期、原生 PTY 接入以及运行记录管理，保持 Harness 无关。
- **Images（`images/`）**：提供 `base` 与 `pi`、`opencode`、`codex`、`grok` 薄镜像；各镜像通过精简 `driver.py` 承接原生配置、会话路径固定与恢复，不做模型参数翻译。

Core 与镜像之间仅通过容器内 `/vh/{input,output,private}` 目录与入口命令 `vulnharness-entry` 协作，详见[镜像与运行时契约](docs/images.md)。

## 安装与构建镜像

需要 Python 3.11+、Git 和当前用户可访问的 Docker。在仓库根目录安装 CLI：

```sh
uv venv
source .venv/bin/activate
uv pip install -e .
```

构建基础镜像与所需的 Harness 镜像（示例）：

```sh
make base
make pi
make opencode
make codex
make grok
```

各镜像的精确版本与原生配置示例见[镜像与运行时契约](docs/images.md)。

## 运行第一场实验

在实验目录中准备以下输入：

- `target/`：本次任务要读取的源码、论文或其他材料（只读挂载到容器 `/workspace/target`）。
- `prompt.md`：发送给 Agent 的首条任务说明；要求留存的产物写入 `/workspace/artifacts`。
- 原生配置目录或文件（例如 `pi/models.json` 与 `pi/settings.json`）。
- `experiment.json`：薄容器与运行清单。

### 1. 准备凭据

创建 `~/.vulnharness/auth.json`（`0600`），以扁平键值保存实验所需的 API Key 或网关凭据：

```json
{
  "schema": "vulnharness.auth/v2",
  "secrets": {
    "COMMANDCODE_API_KEY": "YOUR_API_KEY"
  }
}
```

### 2. 准备原生配置与 `experiment.json`

在实验目录下编写 Pi 原生配置 `pi/models.json`：

```json
{
  "providers": {
    "commandcode": {
      "baseUrl": "https://api.commandcode.ai/provider/v1",
      "api": "openai-completions",
      "apiKey": "$COMMANDCODE_API_KEY",
      "models": [
        {
          "id": "deepseek/deepseek-v4.1-flash",
          "reasoning": true,
          "compat": {
            "thinkingFormat": "deepseek",
            "supportsReasoningEffort": true,
            "supportsDeveloperRole": false,
            "maxTokensField": "max_tokens",
            "requiresReasoningContentOnAssistantMessages": true
          }
        }
      ]
    }
  }
}
```

以及 `pi/settings.json`：

```json
{
  "defaultProvider": "commandcode",
  "defaultModel": "deepseek/deepseek-v4.1-flash",
  "defaultThinkingLevel": "low"
}
```

编写 `experiment.json`（完整字段见[实验配置参考](docs/configuration.md)）：

```json
{
  "schema": "vulnharness.experiment/v2",
  "image": "vulnharness-pi:0.2.0",
  "prompt_file": "./prompt.md",
  "config": "./pi",
  "files": [
    { "source": "./AGENTS.md", "target": "/workspace/AGENTS.md" }
  ],
  "secrets": {
    "COMMANDCODE_API_KEY": "COMMANDCODE_API_KEY"
  }
}
```

### 3. 启动与并行对照

启动第一场运行，并用 `--group` 归入同一实验组：

```sh
vulnharness new --experiment ./experiment.json --target ./target --group demo
```

`new` 会在后台创建并启动容器，冻结本次输入快照，返回 `run_id` 和宿主机上的 `run_dir`。需要启动后直接接入界面，可追加 `--attach`。

接入正在运行的原生 TUI：

```sh
vulnharness attach <run-id>
```

按 `Ctrl-]` 再按 `d` 分离终端，容器与 Agent 会继续在后台运行。

要做多变量对照（例如换一份 `AGENTS.md`、换另一套模型配置或换 OpenCode / Codex / Grok 镜像），共用同一 `--target` 和 `--group` 再次执行 `new` 即可：

```sh
vulnharness new --experiment ./experiment.json --target ./target \
  --group demo --file ./AGENTS-v2.md:/workspace/AGENTS.md
```

每场运行在 `~/.vulnharness/runs/<run-id>/` 下各自拥有独立的：
- `input/`：本次冻结的清单、提示词、原生配置与注入文件快照；
- `output/artifacts/`：容器内 `/workspace/artifacts` 产出的结果文件；
- `output/trajectory/`：Harness 原生会话轨迹与运行状态。

## 常用命令

`vulnharness ls` 默认只列出正在运行的任务，`vulnharness ls -a`（`--all`）列出全部；可用 `--group <name>` 过滤指定实验组，或加 `--json` 输出完整元数据。所有视图均按创建时间从新到旧排序。

| 命令 | 作用 |
| --- | --- |
| `vulnharness new` | 冻结输入并创建、启动一场新运行；支持 `--group`、`--prompt`、`--file`、`--auth`、`--attach`。 |
| `vulnharness ls` | 列出运行记录；支持 `-a/--all`、`--group`、`--json`。 |
| `vulnharness inspect <run-id>` | 查看运行的完整元数据、目录与容器状态。 |
| `vulnharness attach <run-id>` | 经 Docker 原生 PTY 接入运行中的 Harness TUI（`Ctrl-] d` 分离）。 |
| `vulnharness stop <run-id>` | 停止并保留容器及其内部可写工作文件。 |
| `vulnharness down <run-id>` | 停止并删除容器，保留 `output/artifacts/` 与 `output/trajectory/`。 |
| `vulnharness resume <run-id>` | 恢复原容器并续接原会话；容器已 `down` 时重建容器、重铺初始文件并续接原会话。 |
| `vulnharness rm <run-id>...` | 停止并删除指定运行（或 `--group <name>`）对应的容器、记录与运行目录。 |

Harness 主进程退出时，容器也会随之停止并保留。

## 通过脚本准备任务材料

除本地 `--target` 目录外，也可用脚本拉取或构建只读材料：

```sh
vulnharness new --experiment ./experiment.json --fetch ./fetch.sh --group demo
```

同一脚本路径对应固定的共享准备目录 `~/.vulnharness/targets/<target-id>/target/`。脚本成功返回 `0` 后，该目录会被只读挂载到容器 `/workspace/target`，后续运行自动复用；并发启动同一脚本时共用一次准备过程。需要重新准备时追加 `--refetch`。`stop`、`down` 和 `resume` 均不会重新执行 `--fetch` 脚本。

## 延伸文档

- [实验配置参考](docs/configuration.md)：`experiment.json` 与 `auth.json` v2 完整规范、生命周期文件持久性、分组与权限边界。
- [镜像与运行时契约](docs/images.md)：Core ↔ Image 接口契约、4 款官方薄镜像（Pi / OpenCode / Codex / Grok Build）的原生配置、多容器 OAuth 共享与 `CLIProxyAPI` 接入指南。
