# 实验配置参考

`experiment.json` 是描述容器边界与输入材料的薄清单，采用 `vulnharness.experiment/v2` 格式；模型、Provider、推理强度、Skills 与 MCP 等均由各 Harness 原生配置直接承载。

## 完整示例

```json
{
  "schema": "vulnharness.experiment/v2",
  "image": "vulnharness-codex:0.2.0",
  "prompt_file": "./prompt.md",
  "config": "./codex/config.toml",
  "files": [
    { "source": "./AGENTS.md", "target": "/workspace/AGENTS.md" },
    { "source": "./skills", "target": "/workspace/.agents/skills" }
  ],
  "setup_script": "./setup.sh",
  "env": {
    "TZ": "Asia/Shanghai"
  },
  "secrets": {
    "CLIPROXY_GATEWAY_KEY": "CLIPROXY_GATEWAY_KEY"
  },
  "environment": {
    "runtime": "sysbox-runc",
    "extra_hosts": {
      "host.docker.internal": "host-gateway"
    },
    "mounts": [
      { "source": "./reference-docs", "target": "/workspace/reference", "read_only": true }
    ]
  }
}
```

## 字段总览

| 字段 | 必填 | 语义 | 宿主机冻结位置 |
| --- | --- | --- | --- |
| `schema` | 是 | 固定填 `vulnharness.experiment/v2`。 | `input/experiment.json` |
| `image` | 是 | Harness 镜像名及精确 tag（如 `vulnharness-pi:0.2.0`）。 | `run.json` 记录 `image` 与 `image_id` |
| `prompt_file` | 条件必填 | 发送给 Agent 的首条任务说明；与 `new --prompt` 至少提供一项。 | `input/prompt.md` |
| `config` | 否 | Harness 原生配置文件或目录路径。 | `input/native/` |
| `files` | 否 | 首次初始化时可写复制到容器内的文件或目录数组。 | `input/files/` |
| `setup_script` | 否 | 容器首次初始化时执行的准备脚本。 | `input/setup.sh` |
| `env` | 否 | 注入容器的非敏感环境变量对象（键值均为字符串）。 | 随 `input/experiment.json` 冻结 |
| `secrets` | 否 | 容器环境变量名到 `auth.json` 键名的映射对象。 | 仅冻结键名；明文落 `private/env.json` |
| `environment` | 否 | 容器运行时、域名解析与宿主机实时 bind-mount 配置。 | 随 `input/experiment.json` 冻结 |

### 路径解析与命令行覆盖

- `experiment.json` 中的所有相对路径以 **`experiment.json` 所在目录** 为基准解析。
- 命令行传入的相对路径（`--target`、`--fetch`、`--prompt`、`--file`、`--auth`）以 **当前工作目录** 为基准解析。
- 命令行覆盖优先级高于 `experiment.json`：
  - `--prompt <file>` 覆盖 `prompt_file`；
  - `--file <source>:<target>` 可重复传入，按容器内 `target` 路径追加或覆盖 `files` 中同目的地条目；
  - `--auth <file>` 覆盖默认凭据文件 `~/.vulnharness/auth.json`。

## 四类输入的边界

### 1. 原生配置：`config`

`config` 指向一个原生配置文件或目录（例如 Pi 的配置目录 `./pi/`、OpenCode 的 `./opencode.json`、Codex 或 Grok Build 的 `./config.toml`）：

- 冻结阶段保留原始文件名和目录内相对引用结构到 `input/native/`。
- 容器首次初始化时，由运行时/Driver 将其复制到 Harness 对应的可写配置目录（具体目标路径见[镜像与运行时契约](images.md)）。
- 原生配置文件中**不要写入明文密钥**，改为引用 `secrets` 注入的环境变量（如 `$COMMANDCODE_API_KEY`、`env_key` 等）。

### 2. 可写注入文件：`files`

`files` 用于向容器投放指令文件、本地 Skill、数据模板或辅助脚本：

```json
{
  "files": [
    { "source": "./AGENTS.md", "target": "/workspace/AGENTS.md" },
    { "source": "./tools/check.sh", "target": "/workspace/bin/check.sh" }
  ]
}
```

- 每项须提供存在的宿主机 `source` 和容器内绝对路径 `target`。
- Core 在 `new` 时冻结文件快照，容器首次初始化时以**可写副本**物化到目标路径并保留脚本执行权限位（Agent 在会话中编辑 `AGENTS.md` 等文件不会遇到只读文件系统错误，也不会反向修改宿主机源文件）。

### 3. 容器准备脚本：`setup_script`

`setup_script` 在**新容器首次初始化**阶段执行：

- **执行顺序**：完成 `files` 与可写 `config` 物化之后、启动 Harness 之前。
- **运行上下文**：工作目录为 `/workspace`，可读取已物化的 `files` 与原生配置，并接收 `env` 中声明的非敏感变量。
- **失败处理**：脚本以非零状态退出时中止启动，保留容器与 stdout/stderr 日志供排障，并将运行标为初始化失败状态。
- `setup_script` 在独立子 shell 中执行；需要传递给 Harness 进程的环境变量应写在 `env` / `secrets` 或原生配置中，而非在脚本里 `export`。

### 4. 宿主机实时挂载：`environment.mounts`

`environment.mounts` 用于直接 bind-mount 宿主机路径：

```json
{
  "environment": {
    "mounts": [
      { "source": "./extra-data", "target": "/workspace/extra-data" },
      { "source": "~/.vh-shared-auth/grok", "target": "/auth/grok", "read_only": false }
    ]
  }
}
```

- `read_only` 默认为 `true`。
- 与 `files` 的核心区别：`mounts` 是**实时直通宿主机路径**，不做快照冻结；可写挂载会直接修改宿主机目录，典型用途是多个同类型容器共享带跨进程锁的 OAuth 认证父目录（见[镜像与运行时契约](images.md#多容器-oauth-与代理网关接入)）。

### 路径冲突校验

Core 在创建运行前会拒绝以下非法目的地：
- 指向或嵌套在平台保留路径下：`/workspace/target`、`/workspace/artifacts`、`/vh`。
- `files` 内部、`mounts` 内部以及 `files` 与 `mounts` 之间的目标路径相互重叠。
- `config` 目录中夹带原生 `sessions` 目录或企图遮蔽轨迹挂载路径。

## 凭据管理：`auth.json` 与 `secrets`

默认凭据文件为 `~/.vulnharness/auth.json`（推荐权限 `0600`），采用扁平键值结构：

```json
{
  "schema": "vulnharness.auth/v2",
  "secrets": {
    "COMMANDCODE_API_KEY": "sk-...",
    "CLIPROXY_GATEWAY_KEY": "gw-...",
    "GEMINI_API_KEY": "AIza...",
    "XAI_API_KEY": "xai-..."
  }
}
```

在 `experiment.json` 中通过 `secrets` 声明映射关系：

```json
{
  "secrets": {
    "OPENAI_API_KEY": "CLIPROXY_GATEWAY_KEY"
  }
}
```

- 键为容器内环境变量名，值为 `auth.json` 的 `secrets` 中的键名；两者相同时直接写同名映射即可。
- Core 启动前从 `auth.json` 解析真实值写入运行目录的 `private/env.json`（权限 `0600`），`input/experiment.json` 中不留任何明文密钥。
- `resume` 时可通过 `--auth` 重新提供轮转后的凭据文件，更新 `private/env.json`。

## 容器环境选项：`environment`

| 字段 | 说明 |
| --- | --- |
| `runtime` | 可选。指定宿主机已安装的 Docker runtime（如 `sysbox-runc` 用于嵌套 Docker）；省略时使用 Docker 默认运行时。 |
| `extra_hosts` | 可选。添加容器 `/etc/hosts` 条目，支持对象（`{"host.docker.internal": "host-gateway"}`）或字符串数组（`["host.docker.internal:host-gateway"]`）。 |
| `mounts` | 可选。宿主机实时 bind-mount 列表。 |

## 容器状态与会话生命周期

Core 将**容器是否新建**（`fresh | reused`）与**会话动作**（`new | resume`）分开记录，写入控制文件 `private/launch.json`：

| 命令路径 | 容器状态 | 会话动作 | `files` / `config` 与 `setup_script` 行为 |
| --- | --- | --- | --- |
| `vulnharness new` | `fresh` | `new` | 铺设 `files` 与可写 `config` → 执行 `setup_script` → 创建新会话并发送首条 prompt。 |
| `stop` → `resume` | `reused` | `resume` | 保留原容器内已修改的可写文件与配置，**不重跑** `setup_script` → 按原会话 ID 续接，不重发首条 prompt。 |
| `down` → `resume` | `fresh` | `resume` | 重建容器 → 重铺初始 `files` 与可写 `config` → 执行 `setup_script` → 重新挂载原 `output/artifacts` 与 `output/trajectory` → 按原会话 ID 续接（此前未落盘到 `artifacts/` 的普通临时工作文件会丢失）。 |

若 `new` 阶段在 `setup_script` 失败而尚未建立有效会话，`resume` 会明确拒绝并提示排查失败日志或重新 `new`。

## 运行目录、分组与权限边界

每场运行固定保存在 `~/.vulnharness/runs/<run-id>/`：

```text
~/.vulnharness/runs/<run-id>/
├── run.json            # 元数据：group、image、image_id、experiment_dir、target、events
├── input/              # new 时一次性冻结（只读挂载到 /vh/input）
│   ├── experiment.json
│   ├── prompt.md
│   ├── native/
│   ├── files/
│   └── setup.sh
├── output/             # 读写挂载到 /vh/output
│   ├── artifacts/      # 同时挂载到 /workspace/artifacts
│   ├── trajectory/     # Harness 原生会话与状态
│   ├── status.json     # 运行就绪与状态
│   ├── session.json    # 原生会话 ID 记录
│   └── summary.json    # 可选只读摘要（提取失败不阻塞运行）
└── private/            # 0700，只读挂载到 /vh/private
    ├── env.json        # 0600，解析后的 secrets
    └── launch.json     # 容器状态与启动模式控制信息
```

- **逻辑分组**：`new --group <name>` 将分组名记录在 `run.json`，底层目录始终保持稳定的 `runs/<run-id>` 路径（不创建跨目录符号链接，兼容 Orca 等对符号链接有工作区边界限制的工具）。可通过 `vulnharness ls --group <name> -a` 查看整组对照结果，用 `vulnharness rm --group <name>` 批量清理。
- **权限边界**：`runs/<run-id>` 与 `private/` 限制为宿主机所有者可访问（`0700`）；镜像在退出收尾时确保 `output/artifacts/` 与 `output/trajectory/` 对宿主机所有者可读。若轨迹目录包含原生凭据数据库（例如 OpenCode `opencode.db`），对外分享轨迹前须自行剥离凭据表。
