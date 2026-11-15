# VulnHarness

VulnHarness 是面向 Agent 控制变量实验 的容器化运行工具。它将 Pi Teams、Codex、OpenCode 等 Harness 放进隔离容器中，锁定 目标环境、模型、智能体框架、提示词、Skills 与 MCP 等核心变量，确保每次对照只改变指定变量，并完整留存原始会话轨迹，用于代码审计、漏洞利用等复杂任务的横向评测。

## 为什么需要 VulnHarness

在评估 Agent 漏洞挖掘效果时，我们会想要知道：**面对同一个任务目标，换一个模型、换一套 Harness、引入一组代码审计 Skill、挂载一个静态分析 MCP 工具，或者改写初始提示词，任务的成功率、耗时与 Token 消耗会发生什么变化？**

手动控制变量进行实验往往非常繁琐：改一项配置很简单，但要让每次重复运行都从相同的目标状态和独立会话开始，管理多组不同 Harness 实验的启动、中断与恢复，再将每场运行的配置、轨迹和产物准确对应起来，需要不少额外工作。VulnHarness 将这些重复操作统一管理，让研究者更方便地把一次尝试扩展为一组可比较的实验。

## 实验配置与 Harness 镜像

VulnHarness 用一份统一配置文件 `experiment.json` 定义实验方案：选择哪个 Harness 镜像、使用什么模型与推理强度、传入什么提示词，以及加载哪些 Skills 和 MCP 工具。

每个 Harness 镜像提供特定版本的 Harness 及其基础运行依赖，负责将统一配置转换为该 Harness 的原生配置，并处理启动、终端接入和会话恢复。

## 安装

需要 Python 3.11+、Git，以及当前用户可访问的 Docker。

在 Core 仓库根目录执行：

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

按 [Images 仓库说明](https://github.com/LioTree/vulnharness-images) 准备一个 Harness 镜像。下例使用 Pi Teams，以及支持嵌套 Docker 的 `sysbox-runc` 运行时；使用前需在 Docker 中配置该运行时。

## 运行一个实验

### 准备配置

将模型凭据保存在 `~/.vulnharness/auth.json`：

```json
{
  "schema": "vulnharness.auth/v1",
  "providers": {
    "deepseek": {
      "type": "api_key",
      "key": "YOUR_API_KEY"
    }
  }
}
```

在实验目录中创建 `experiment.json`，例如：

```json
{
  "schema": "vulnharness.experiment-file/v1",
  "image": "vulnharness-pi-teams:YOUR_TAG",
  "models": {
    "main": {
      "model": "YOUR_MODEL",
      "effort": "high",
      "capacity": { "context_tokens": 128000 }
    }
  },
  "providers": {
    "deepseek": {
      "base_url": "https://api.deepseek.com",
      "upstream_base_url": "https://api.deepseek.com",
      "wire": "chat_completions"
    }
  },
  "prompt_file": "./prompt.md",
  "agents_file": "./AGENTS.md",
  "skills": [
    {
      "source": {
        "type": "npm",
        "registry": "https://registry.npmjs.org",
        "package": "@example/audit-skills",
        "version": "1.0.0"
      },
      "path": "skills/code-audit"
    },
    {
      "source": {
        "type": "git",
        "url": "https://example.com/team/audit-skills.git",
        "commit": "0123456789abcdef0123456789abcdef01234567"
      },
      "path": "skills/exploit-review"
    }
  ],
  "mcp": {
    "servers": [
      {
        "name": "npm-example",
        "source": {
          "type": "npm",
          "registry": "https://registry.npmjs.org",
          "package": "@example/audit-mcp",
          "version": "1.0.0",
          "bin": "audit-mcp"
        },
        "args": ["--stdio"]
      },
      {
        "name": "git-example",
        "source": {
          "type": "git",
          "url": "https://example.com/team/audit-mcp.git",
          "commit": "0123456789abcdef0123456789abcdef01234567",
          "entry": "server.js"
        },
        "command": "node",
        "args": ["--stdio"]
      }
    ]
  },
  "environment": { "runtime": "sysbox-runc" }
}
```

按此配置应当在`experiment.json`同一目录创建 `prompt.md`，如：

```text
审计 /workspace/target 中的源码，寻找可利用的漏洞。
将分析记录、复现脚本、环境构建文件与结果保存到 /workspace/artifacts。
```

`agents_file` 可选，用于加载 AGENTS.md。配置中的文件路径相对于 `experiment.json` 所在目录。

### 启动运行

用 `--target` 挂载任务需要的文件目录，例如代码审计的目标源码。Core 将该宿主目录直接只读挂载到容器的 `/workspace/target`。多场实验可以共享同一目录，各自保存会话和产物。

也可用 `--fetch` 指定准备脚本。同一脚本路径使用固定的准备目录 `~/.vulnharness/targets/<target-id>/target/`，`<target-id>` 由 Core 按脚本的宿主机绝对路径分配。脚本在该目录中准备代码、数据、配置等任务材料，成功返回 `0`，失败返回非零退出码。Core 仅在成功后记录准备完成及实际执行的脚本，并将该目录只读挂载到容器的 `/workspace/target`。

后续运行自动复用已准备的目录；脚本失败或目录被删除时重新执行。同一目标的并发启动共用一次准备过程，其余运行等待准备完成。需要重新准备时，在使用 `--fetch` 的 `new` 命令中添加 `--refetch`。

```sh
# 使用已有任务材料目录
vulnharness new --experiment ./experiment.json --target ./target

# 临时覆盖配置中的提示词和 AGENTS.md
vulnharness new --experiment ./experiment.json --target ./target \
  --prompt ./another-prompt.md --agents ./another-AGENTS.md

# 通过脚本准备任务材料
vulnharness new --experiment ./experiment.json --fetch ./fetch.sh
# 命令行参数中的相对路径以执行命令时的当前目录为基准。
```

每次执行 `new` 都创建一次独立运行（run），并返回它的 `<run-id>` 和运行目录路径。运行目录是这次实验数据在宿主机上的保存位置：

```text
~/.vulnharness/runs/<run-id>/
├── input/              # 本次使用的实验配置、提示词等输入
└── output/             # Harness 会话记录与输出
    └── artifacts/      # 对应容器内的 /workspace/artifacts
```

同一份 `experiment.json` 可以启动多次运行，每次都有自己的 ID 和运行目录。

fetch 准备的任务材料保存在上述共享目录中，`stop`、`down` 和 `resume` 均不重新执行脚本。复用这些材料的运行在导出时也会带上实际使用的 `fetch.sh`。

### 查看、接入、停止与恢复

用 `ls` 查看已有运行的 ID 和状态，其余命令使用对应的 `<run-id>`：

```sh
# 列出已有运行的 ID 和状态
vulnharness ls

# 查看指定运行的状态
vulnharness inspect <run-id>

# 接入 Harness 原生交互界面
vulnharness attach <run-id>

# 停止运行，保留容器、会话与产物
vulnharness stop <run-id>

# 停止并删除容器，保留会话与产物
vulnharness down <run-id>

# 恢复原会话
vulnharness resume <run-id>
```

`attach` 接入正在运行的 Harness 交互界面，其运行在tmux中，按 `Ctrl-b` 再按 `d` 断开连接。

Harness 进程退出或执行 `stop` 后，容器停止并保留。`down` 停止并删除容器，保留会话和产物。`resume` 重新启动原容器；原容器已被删除时，将创建新容器，重新挂载原目标目录和会话数据从而恢复原会话。
