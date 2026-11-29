# 镜像与运行时契约

本仓库在 `images/` 下维护基础镜像与官方 Harness 薄镜像。Core 保持 Harness 无关，所有 Harness 相关适配均收口在镜像内的公共 `runtime` 与极薄 `driver.py` 中。

## Core ↔ Image 运行时契约

### 1. 容器目录约定

| 容器路径 | 权限 | 来源 | 说明 |
| --- | --- | --- | --- |
| `/workspace` | rw | 容器本地 | 工作目录；`files` 中指向 `/workspace/...` 的文件在此可写物化。 |
| `/workspace/target` | ro | `--target` 或 `--fetch` 目录 | 只读任务材料。 |
| `/workspace/artifacts` | rw | `runs/<id>/output/artifacts` | Agent 持久化产物目录。 |
| `/vh/input` | ro | `runs/<id>/input` | `new` 时冻结的输入快照（`experiment.json`、`prompt.md`、`native/`、`files/`、`setup.sh`）。 |
| `/vh/output` | rw | `runs/<id>/output` | 轨迹（`trajectory/`）、状态（`status.json`、`session.json`）、可选摘要（`summary.json`）与日志。 |
| `/vh/private` | ro | `runs/<id>/private` | 解析后的密钥（`env.json`）与本次启动控制信息（`launch.json`：`container_state` + `mode`）。 |

### 2. 入口、终端与保活

- 容器由 Core 以 `docker create -i -t` 创建，入口命令固定为 `vulnharness-entry`（以 `tini` 作为 PID 1）。
- **首次容器初始化（`container_state == "fresh"`）**：公共 `runtime` 依次完成：
  1. 将 `/vh/input/files/` 可写铺设到对应目标路径（保留可执行位）；
  2. 将 `/vh/input/native/` 复制到该 Harness 对应的可写配置路径；
  3. 若存在 `/vh/input/setup.sh`，在 `/workspace` 中执行（失败则写错误状态并退出）；
  4. 调用 Harness `driver.py` 校验会话并启动前台 TUI。
- **已有容器恢复（`container_state == "reused"`）**：跳过上述铺设与 `setup.sh`，保留容器内已修改的可写文件与配置，直接由 `driver.py` 恢复原会话。
- **Docker 原生 PTY**：
  - 后台无客户端启动时，`runtime` 在检测到 PTY 尺寸为 `0x0` 时通过 `TIOCSWINSZ` 设为默认尺寸（`140x45`），防止 TUI 初始排版异常；
  - 宿主机 `vulnharness attach` 使用 `docker attach --sig-proxy=false --detach-keys="ctrl-],d"`（避免与 Pi 的 `Ctrl-p` 冲突），将 `Ctrl-] d` 产生的退出码 `1`（`read escape sequence`）识别为正常分离，并在退出时复位宿主机终端并发送 `OSC 7501 state=clear`。
- **退出收尾**：主进程退出时，`runtime` 写回终态并修正 `output/artifacts/` 与 `output/trajectory/` 权限，确保宿主机所有者可直接读取。

### 3. Driver 职责边界与镜像构建规范

每个 Harness 的 `driver.py` 只负责：
1. 固定原生会话与轨迹的落盘位置到 `/vh/output/trajectory/<harness>/`；
2. 禁用客户端自动更新；
3. 按 `launch.json` 决定创建新会话（发送 `/vh/input/prompt.md`）或严格按 `session.json` 恢复原会话（原会话缺失时直接报错，不静默新建空会话或重发首条 prompt）；
4. 不静默放宽用户在原生配置中显式声明的安全/审批策略；
5. 可选产出只读 `output/summary.json`（摘要提取失败不得阻塞运行）。

所有官方 Dockerfile 须**锁定 CLI 精确版本与镜像 tag**，并将 `COPY runtime/` 与 `COPY driver.py` 置于依赖安装之后以复用构建缓存。

## 官方薄镜像一览

| 镜像 | Harness 与基线版本 | 原生配置落点 | 轨迹目录 | 会话与恢复机制 |
| --- | --- | --- | --- | --- |
| `vulnharness-base` | Ubuntu 24.04 + `tini` + Python + Git + 嵌套 Docker CLI/Daemon | — | — | 所有 Harness 镜像的公共底座 |
| `vulnharness-pi` | Pi `1.5.2+` | Agent 目录（`models.json`、`settings.json`） | `/vh/output/trajectory/pi/sessions/` | Driver 固定 `--session-dir` 与会话 ID，恢复时核对 JSONL 表头 |
| `vulnharness-opencode` | OpenCode `2.2.7+` | `opencode.json`（支持 JSONC 与 `provider/model#variant`） | `/vh/output/trajectory/opencode/`（含 `opencode.db`） | 固定 `OPENCODE_DB`，校验显式请求模型并在 `session_v2` 核对旧 ID |
| `vulnharness-codex` | Codex `0.170.0+` | `$CODEX_HOME/config.toml` | `/vh/output/trajectory/codex/sessions/` | 兼容 `.jsonl` 与 `.jsonl.zst` 压缩 rollout 及 SQLite 状态 |
| `vulnharness-grok` | Grok Build `1.0.92+`（静态链接单二进制） | `$GROK_HOME/config.toml` | `/vh/output/trajectory/grok/sessions/` | Driver 预设 UUID，以固定 cwd 执行 `grok -s <uuid>` 新建、`grok -r <uuid>` 恢复 |

> **关于 Pi 扩展**：官方默认仅提供薄镜像 `vulnharness-pi`。常用自包含扩展通过原生 `settings.json` 的 `packages` 或 `files`/`mounts` 加载；需要预装多个复杂 peer 依赖扩展时，可基于 `vulnharness-pi` 编写固定版本的派生镜像。

## 多容器 OAuth 与代理网关接入

在容器内同时运行多个同类型 Harness 时，认证方式按客户端原生锁能力选用：

| Harness | 推荐多容器认证方式 | 关键约束与注意事项 |
| --- | --- | --- |
| **Grok Build** | 1. 共享宿主机可写认证父目录 + `GROK_AUTH_PATH`<br>2. `XAI_API_KEY` 或 `CLIProxyAPI` | 必须挂载**父目录**（如 `/auth/grok`，`read_only: false`），供同级 `auth.json.lock` 与原子 `rename` 在网络刷新期间全程持锁；接入自定义网关时须同时固定 `models.session_summary` 与 `models.prompt_suggestion`。 |
| **Pi** | 1. 共享宿主机可写认证父目录（`PI_CODING_AGENT_DIR`）<br>2. API Key 或 `CLIProxyAPI` | 共享父目录以保留 `proper-lockfile` 跨进程锁；每场运行通过独立的 `/workspace/.pi/settings.json` 与 `--session-dir` 隔离设置与会话。接入 `CLIProxyAPI` 时覆写内置 `openai`（带 `/v1`），不可对内置 `openai-codex` 传普通网关 key。 |
| **OpenCode** | 1. API Key 或 `CLIProxyAPI`<br>2. 共享 OAuth 时同挂数据库目录与 `state/locks` | OpenCode `2.2.7` 的 `credential` 与 `session_v2` 共用 `opencode.db`（WAL），跨容器并发刷新需共享同一 DB 与锁目录；分享轨迹前须剥离凭据。接入 `CLIProxyAPI` 时显式固定 `agents.title.model`，避免后台标题请求发往未路由的小模型。 |
| **Codex** | 1. 常规并发走 `CLIProxyAPI`（API-key 模式）<br>2. 需 100% 原生时单容器独占登录 / 独立 `device-auth` / 企业 `CODEX_ACCESS_TOKEN` | Codex `0.170.0` 网络刷新阶段不持跨进程锁，不可把同一登录快照复制给多个并发容器。接 `CLIProxyAPI` 须使用顶层 `openai_base_url` + `forced_login_method = "api"`，不可写 `[model_providers.openai].base_url`。 |
| **Google 模型** | Google AI Studio API Key / Vertex AI | 容器内统一走 API Key 或云身份路径，不挂载 Google 个人桌面 OAuth 登录态。 |

## 常用原生配置示例

以下示例假设宿主机运行了 `CLIProxyAPI`（监听 `8317`），并在 `experiment.json` 中配置了 `extra_hosts: {"host.docker.internal": "host-gateway"}` 与 `secrets: {"CLIPROXY_GATEWAY_KEY": "CLIPROXY_GATEWAY_KEY"}`。

### Pi 覆写内置 Provider（`pi/models.json`）

```json
{
  "providers": {
    "openai": {
      "baseUrl": "http://host.docker.internal:8317/v1",
      "apiKey": "$CLIPROXY_GATEWAY_KEY"
    },
    "anthropic": {
      "baseUrl": "http://host.docker.internal:8317",
      "apiKey": "$CLIPROXY_GATEWAY_KEY"
    },
    "google": {
      "baseUrl": "http://host.docker.internal:8317/v1beta",
      "apiKey": "$CLIPROXY_GATEWAY_KEY"
    }
  }
}
```

> 随包目录未收录的新模型 ID 需在对应 provider 的 `models[]` 中显式声明 `id`、`api`、`input`、`reasoning`、`contextWindow` 与 `maxTokens`。

### OpenCode 覆写内置 OpenAI（`opencode.json`）

```json
{
  "model": { "providerID": "openai", "model": "gpt-6.1-sol" },
  "providers": {
    "openai": {
      "env": ["CLIPROXY_GATEWAY_KEY"],
      "settings": {
        "baseURL": "http://host.docker.internal:8317/v1",
        "transport": "http"
      }
    }
  },
  "agents": {
    "title": { "model": { "providerID": "openai", "model": "gpt-6.1-sol" } }
  }
}
```

> OpenCode 覆写 `anthropic` 时基址须带 `/v1`，覆写 `google` 时带 `/v1beta`。

### Codex 覆写内置 OpenAI（`codex/config.toml`）

```toml
model = "gpt-6.2-sol"
model_provider = "openai"
openai_base_url = "http://host.docker.internal:8317/v1"
forced_login_method = "api"
```

### Grok Build 接入自定义网关（`grok/config.toml`）

```toml
[cli]
auto_update = false

[models]
default = "gateway-main"
session_summary = "gateway-main"
prompt_suggestion = "gateway-main"

[model.gateway-main]
model = "gpt-6.2-sol"
base_url = "http://host.docker.internal:8317/v1"
env_key = "CLIPROXY_GATEWAY_KEY"
api_backend = "chat_completions"
```

若使用 Grok Build 原生账号多容器共享登录，在 `experiment.json` 中挂载可写认证父目录并设置 `GROK_AUTH_PATH`：

```json
{
  "env": {
    "GROK_AUTH_PATH": "/auth/grok/auth.json"
  },
  "environment": {
    "mounts": [
      { "source": "~/.vh-shared-auth/grok", "target": "/auth/grok", "read_only": false }
    ]
  }
}
```

## 容器嵌套与自定义镜像

- **容器嵌套**：`vulnharness-base` 内置 Docker Daemon、CLI 与 Compose；在 `experiment.json` 中设置 `"environment": {"runtime": "sysbox-runc"}` 即可在容器内运行嵌套 Docker。建议在 `AGENTS.md` 中约定将环境复现文件（`Dockerfile` / `docker-compose.yaml`）保存在 `/workspace/artifacts`，便于 `down` 后快速重建。
- **自定义镜像**：任何基于 `vulnharness-base`、遵守上述 `/vh/{input,output,private}` 契约并提供 `vulnharness-entry` 的镜像均可直接由 Core 调度，无需修改 Core 代码。
