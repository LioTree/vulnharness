# 镜像说明

VulnHarness 在 `images/` 目录中维护基础镜像与 4 个 Harness 镜像。`vulnharness-base` 使用 VulnHarness 底座版本（如 `0.2.0`）；各 Harness 镜像在构建时**必须显式指定对应的 Harness 版本**（不支持留空或 `latest`），默认生成 `<harness_ver>-vh<vh_ver>` 格式的 tag（如 `vulnharness-codex:0.177.3-vh0.2.0`），便于多版本并存对照与实验溯源。

## 镜像列表

| 镜像 | 构建命令 | 查询上游版本 | `config` 接收内容 | 轨迹目录 |
| --- | --- | --- | --- | --- |
| `vulnharness-base` | `make base` | — | — | 公共底座（Ubuntu 24.04、Python、Git、Docker CLI/Daemon） |
| `vulnharness-pi` | `make pi PI_VERSION=<ver>` | `npm view @earendil-works/pi-coding-agent version` | Pi 配置目录或文件（`settings.json`、`models.json` 等） | `output/trajectory/pi/` |
| `vulnharness-opencode` | `make opencode OPENCODE_VERSION=<ver>` | `npm view @opencode/cli version` | `opencode.json`（支持 JSONC）或配置目录 | `output/trajectory/opencode/` |
| `vulnharness-codex` | `make codex CODEX_VERSION=<ver>` | `npm view @openai/codex version` | `config.toml` 或配置目录 | `output/trajectory/codex/` |
| `vulnharness-grok` | `make grok GROK_VERSION=<ver>` | `curl -fsSL https://x.ai/cli/stable` | `config.toml` 或配置目录 | `output/trajectory/grok/` |

- 构建全部镜像：`make all PI_VERSION=<ver> OPENCODE_VERSION=<ver> CODEX_VERSION=<ver> GROK_VERSION=<ver>`，可通过 `BUILD_ARGS` 追加额外的 `docker build` 参数（如 `BUILD_ARGS="--no-cache"`）。

## 各镜像使用说明

### Pi（`vulnharness-pi`）

- **配置**：`config` 传入包含 `settings.json` / `models.json` 的目录（或单个文件），物化到 Pi 的可写 Agent 配置目录；密钥通过 `secrets` 注入并在 `models.json` 中用 `$ENV_NAME` 引用。
- **项目指令与扩展**：项目级 `AGENTS.md`、Skills 和本地扩展可通过 `files` 或 `mounts` 投放；远程扩展在 `settings.json` 的 `packages` 中声明。如需预装带复杂依赖的固定扩展组合，可基于 `vulnharness-pi` 构建派生镜像。
- **会话与恢复**：镜像固定会话目录至 `output/trajectory/pi/sessions/`，禁用自动更新，`resume` 时按已记录的会话 ID 打开对应 JSONL 文件。

### OpenCode（`vulnharness-opencode`）

- **配置**：`config` 传入 `opencode.json`（支持 JSONC 与 `provider/model#variant` 语法）或配置目录，模型、工具权限与 MCP 均按 `opencode.json` 配置生效。
- **自定义网关提示**：若指向只提供单个主模型的自定义网关，建议在 `opencode.json` 中显式设置 `agents.title.model`，避免后台标题生成请求发往默认小模型。
- **会话与恢复**：镜像固定 `OPENCODE_DB` 位于 `output/trajectory/opencode/opencode.db`，`resume` 时核对原会话 ID 存在后再续接。

### Codex（`vulnharness-codex`）

- **配置**：`config` 传入 `config.toml` 或配置目录，物化到可写的 `$CODEX_HOME`。指向自定义 OpenAI 兼容网关时，使用顶层 `openai_base_url` 并设置 `forced_login_method = "api"`，不要覆写保留段 `[model_providers.openai]`。
- **项目指令与工具**：支持 `/workspace/AGENTS.md`、`.agents/skills` 与 `[mcp_servers]` 配置。
- **会话与恢复**：会话 rollout 持久化在 `output/trajectory/codex/sessions/`（同时兼容 `.jsonl` 与 `.jsonl.zst` 压缩格式），`resume` 时自动续接原线程。

### Grok Build（`vulnharness-grok`）

- **配置**：`config` 传入 `config.toml` 或配置目录，物化到可写的 `$GROK_HOME`（建议配置 `[cli] auto_update = false`）。接入自定义 `base_url` 时，建议同时指定 `models.session_summary` 与 `models.prompt_suggestion`。
- **项目指令与工具**：支持 `/workspace/AGENTS.md`、`CLAUDE.md`、`.agents/skills` 与 `[mcp_servers]` 配置。
- **会话与恢复**：镜像在新建时为运行分配固定 UUID，并将 `$GROK_HOME/sessions/` 持久化至 `output/trajectory/grok/sessions/`，`resume` 时按同一 UUID 续接原会话。

## OAuth 与多容器认证

除最简单的 API Key（通过 `.env` + `secrets` 注入）外，也可以在容器内使用各 Harness 的 OAuth 账号登录。由于 OAuth 的 `refresh_token` 往往会在刷新时轮转失效，**不要直接把同一份登录文件复制给多个并行容器**；应按各 Harness 的锁机制选择对应方式：

- **Pi**：支持跨容器并发刷新。将宿主机上专用的可写认证**父目录**通过 `mounts`（`read_only: false`）挂入容器，并在 `env` 中设置 `PI_CODING_AGENT_DIR` 指向该目录；每场运行的不同设置可通过 `files` 放到项目级 `/workspace/.pi/settings.json` 隔离。
- **Grok Build**：支持跨容器并发刷新。将宿主机上专用的可写认证**父目录**通过 `mounts`（`read_only: false`）挂入容器，并在 `env` 中设置 `GROK_AUTH_PATH` 指向该目录下的 `auth.json`（务必挂载父目录而非单个文件，确保同级锁文件和原子写回生效）。
- **OpenCode**：OAuth 凭据与会话记录共用同一个 `opencode.db`，多容器共用数据库会破坏按场独立归档与会话隔离。多容器并发建议使用 API Key 或兼容网关；仅单容器独立登录时在容器内使用 OAuth（对外分享轨迹前注意清理数据库内的凭据表）。
- **Codex**：网络刷新阶段缺少跨容器文件锁。多容器并发建议使用 API Key（或本地兼容网关）、工作区 `CODEX_ACCESS_TOKEN`，或为持久容器分别执行 `codex login --device-auth`。

以 Grok Build 多容器共享 OAuth 登录目录为例，可在 `experiment.json` 中这样配置：

```json
{
  "env": {
    "GROK_AUTH_PATH": "/auth/grok/auth.json"
  },
  "mounts": [
    { "source": "~/.vh-auth/grok", "target": "/auth/grok", "read_only": false }
  ]
}
```

## 容器嵌套

镜像均包含 Docker Daemon、CLI 与 Compose。需要在容器内构建或运行嵌套容器时，在 `experiment.json` 中设置：

```json
{
  "docker_args": ["--runtime=sysbox-runc"]
}
```

其他 Docker 参数（如 `--add-host=host.docker.internal:host-gateway`、`--shm-size=2g` 或 `"-p", "127.0.0.1::6080"`）也可写入 [`docker_args`](configuration.md#docker_args)。映射后的宿主机端口可用 `vulnharness inspect <run-id>` 查看。

建议在需要环境任务指令中约定将环境复现文件（如 `Dockerfile`、`docker-compose.yaml`）保存在 `/workspace/artifacts`，以便在 `down` 删除容器后仍能快速重建环境并节省存储空间。

## 制作自定义镜像

你可以基于 `vulnharness-base` 封装任意 Coding Agent，只需遵守以下容器契约即可直接被 Core 调度：

1. 提供入口命令 `vulnharness-entry`，在首次初始化容器时依次物化 `/vh/input/files/`、`/vh/input/native/` 并执行 `/vh/input/setup.sh`（若存在），再启动前台交互式 TUI；初始化失败直接非零退出，就绪后 TUI 退出时复位终端并退回交互式 `bash`。
2. 提供空的可写目录 `/workspace/target`。指定 `--target` 时，Core 在此只读挂载宿主机目录。`/workspace/artifacts` 为持久化产物目录。
3. 从 `/vh/private` 读取注入的敏感环境变量与运行模式（新建或恢复），不将密钥写入可分享输出。
4. 将原生轨迹、就绪状态（`status.json`）与会话标识（`session.json`）写入 `/vh/output`，并在进程退出时保证宿主机所有者对输出目录可读。
