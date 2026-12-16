# 配置参考

`experiment.json` 描述单次实验使用的镜像、输入材料、准备脚本与容器环境。模型、Provider、推理强度等由各 Harness 自己的配置文件管理，Skills、指令文件与额外依赖可按需通过 `config`、`files`、`mounts` 或 `setup_script` 传入。

## 完整示例

```json
{
  "image": "vulnharness-codex:0.177.3-vh0.2.0",
  "prompt_file": "./prompt.md",
  "config": "./codex/config.toml",
  "files": [
    { "source": "./AGENTS.md", "target": "/workspace/AGENTS.md" },
    { "source": "./skills", "target": "/workspace/.agents/skills" }
  ],
  "mounts": [
    { "source": "./large-corpus", "target": "/workspace/corpus" }
  ],
  "setup_script": "./setup.sh",
  "env": {
    "TZ": "Asia/Shanghai"
  },
  "secrets": [
    "OPENAI_API_KEY"
  ],
  "docker_args": [
    "--runtime=sysbox-runc",
    "--add-host=host.docker.internal:host-gateway",
    "--shm-size=2g",
    "-p",
    "127.0.0.1::6080"
  ]
}
```

## 字段总览

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `image` | 是 | Harness 镜像名与明确 tag（如 `vulnharness-pi:1.10.0-vh0.2.0`）。 |
| `prompt_file` | 条件必填 | 首条任务提示词文件；与 `new --prompt` 至少提供一项。 |
| `config` | 否 | Harness 配置文件或配置目录路径。 |
| `files` | 否 | 冻结并在新容器内铺设为可写副本的文件或目录列表。 |
| `mounts` | 否 | 直接绑定挂载进容器的宿主机路径列表。 |
| `setup_script` | 否 | 新容器首次启动 Harness 前执行的准备脚本。 |
| `env` | 否 | 注入容器的非敏感环境变量（键值对，值均为字符串）。 |
| `secrets` | 否 | 从 `.env` 凭据文件解析并注入容器的敏感环境变量列表。 |
| `docker_args` | 否 | 追加给 `docker create` 的参数，每个参数为一个非空字符串。 |

## 四类输入怎么选

`--target` 和 `mounts` 让多个 Run 共享宿主机上的任务材料，例如源码、文档或数据集。Run 只记录挂载信息。如果这些材料后来被修改或删除，就无法从 Run 中找回当时的内容。

要在重建容器时获取实验当时的材料，可以用 `setup_script` 按固定版本下载，替代相应的挂载。每个 Run 都会保存当时的脚本，无需重复存储整份材料。如果需要离线恢复，用 `files` 保存材料副本。

| 字段 | 是否冻结快照 | 容器内可写 | 典型用途 |
| --- | --- | --- | --- |
| `config` | 是（`input/native/`） | 是（由镜像复制到配置目录） | Harness 配置文件或目录（密钥通过 `secrets` 注入，不要写明文）。 |
| `files` | 是（`input/files/`） | 是（新容器内独立副本） | 影响实验变量的指令文件（`AGENTS.md`/`CLAUDE.md`）、本地 Skill、辅助脚本。 |
| `mounts` | 否（宿主机实时路径） | 默认只读，可配 `read_only: false` | 大体积只读数据集、跨容器共享目录或持久化外部状态。 |
| `setup_script` | 是（`input/setup.sh`） | — | 新容器内的环境准备（安装额外依赖、初始化工具或服务）。 |

### `config`

`config` 可指向单个配置文件（如 `config.toml`、`opencode.json`）或整个配置目录（如 `./pi/`）。启动时按原结构冻结，容器首次初始化时复制到对应 Harness 的可写配置位置，保留原始文件名和内部相对引用。各镜像的目标配置路径见[镜像说明](images.md)。

### `files`

```json
{
  "files": [
    { "source": "./AGENTS.md", "target": "/workspace/AGENTS.md" },
    { "source": "./bin/check.sh", "target": "/workspace/bin/check.sh" }
  ]
}
```

每项包含宿主机上已存在的 `source` 和容器内绝对路径 `target`。容器首次初始化时将快照复制为普通可写文件（保留脚本可执行权限位）：Agent 在会话中修改这些文件不会报错，也不会反向改动宿主机原件。

### `mounts`

```json
{
  "mounts": [
    { "source": "./docs", "target": "/workspace/docs" },
    { "source": "./shared-cache", "target": "/cache", "read_only": false }
  ]
}
```

`read_only` 默认为 `true`。可写挂载会直接修改宿主机对应路径，多个容器挂载同一可写目录时会看到彼此的写入。

### `setup_script`

`setup_script` 在新容器完成 `files` 与 `config` 物化之后、启动 Harness 之前运行：

- 工作目录为 `/workspace`，可读取已放入的 `files`、`config` 以及 `env` 中的变量。
- 脚本非零退出会中止启动，保留容器和标准输出/错误日志供排障。
- 脚本在独立子 shell 中执行；需提供给 Harness 进程的环境变量请写在 `env` 或 `secrets` 中。

若要由脚本准备任务材料，在 `experiment.json` 中设置 `"setup_script": "./setup.sh"`，启动时省略 `--target`：

```sh
vulnharness new --experiment ./experiment.json
```

此时 `/workspace/target` 是容器内的可写目录。例如，在实验的 `env` 中将 `SOURCE_URL` 设为固定版本的归档地址，将 `SOURCE_SHA256` 设为该版本的校验值。以下 `setup.sh` 校验下载内容后再解压：

```bash
set -eu
curl -fsSL "$SOURCE_URL" -o /tmp/source.tar.gz
printf '%s  %s\n' "$SOURCE_SHA256" /tmp/source.tar.gz | sha256sum -c -
tar -xzf /tmp/source.tar.gz -C /workspace/target
```

`stop` 后恢复会保留目标目录的内容。`down` 后恢复会重跑已保存的脚本，因此示例中的归档仍需可下载。

指定 `--target` 时，脚本和 Harness 看到的是同一个只读挂载的宿主机目录。

### `docker_args`

参数按数组顺序传给 Docker；例如 `["-p", "127.0.0.1::6080"]` 将容器的 6080 端口映射到宿主机回环地址上的动态端口。用 `vulnharness inspect <run-id>` 查看 `container_state.ports`。`down` 后 `resume` 会复用冻结的参数，动态端口可能变化。

挂载、环境变量与密钥仍分别使用 `mounts`、`env` 和 `secrets`。VulnHarness 保留 `--name`、`--entrypoint`、`--rm` 和 `io.vulnharness.run` 标签。

## 路径解析、覆盖与冲突校验

- **相对路径基准**：`experiment.json` 内的相对路径以该文件所在目录为基准；命令行参数（`--target`、`--runs-dir`、`--prompt`、`--file`、`--env-file`）以当前工作目录为基准。
- **命令行覆盖**：
  - `--prompt <file>` 覆盖 `prompt_file`；
  - `--file <source>:<target>` 可多次传入，按容器内 `target` 路径新增或覆盖 `files` 中同目的地条目；
  - `--env-file <file>` 覆盖默认密钥文件 `~/.vulnharness/.env`。
- **路径冲突检查**：`files` 与 `mounts` 的目标路径须为绝对路径，不能相互重叠，也不能指向 `/workspace/target`、`/workspace/artifacts` 或 `/vh` 及其上下级路径；运行输出目录不能位于 `--target` 目录内部。

## 密钥与 `.env` 文件

默认从 `~/.vulnharness/.env`（建议权限 `0600`）读取敏感环境变量，采用标准 `KEY=VALUE` 格式：

```dotenv
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...
GEMINI_API_KEY=AIza...
```

在 `experiment.json` 的 `secrets` 中列出需要注入容器的变量名：

```json
{
  "secrets": [
    "OPENAI_API_KEY",
    "XAI_API_KEY=MY_WORK_XAI_KEY"
  ]
}
```

- 写 `"VAR"` 表示同名注入；写 `"CONTAINER_VAR=SOURCE_VAR"` 表示从 `.env` 中的 `SOURCE_VAR` 读取并作为容器内的 `CONTAINER_VAR` 注入。
- `secrets` 声明的任一键在 `.env` 中缺失时会直接报错，防止空密钥进入容器。
- 冻结快照 `input/experiment.json` 仅保存映射声明，不写入明文密钥。密钥轮换后，可在 `resume --env-file <file>` 时提供更新后的凭据文件。

如果你希望在容器内直接使用各 Harness 的 **OAuth 订阅账号登录**（而非 API Key），请参考[镜像说明中的 OAuth 与多容器认证](images.md#oauth-与多容器认证)。

## 生命周期与文件持久性

| 操作 | 容器内可写文件与配置 | `setup_script` | 产物与会话 |
| --- | --- | --- | --- |
| `new` | 按快照铺设 `files` 与 `config` | 执行 | 新建会话并发送首条 prompt |
| `stop` → `resume` | 完整保留容器内已修改的文件与配置 | 不重跑 | 续接原会话，不重发首条 prompt |
| `down` → `resume` | 重建容器，按初始快照重铺 `files` 与 `config` | 重新执行 | 保留 `output/artifacts/` 与 `output/trajectory/` 并续接原会话；未写入 `artifacts/` 的临时文件会丢失 |

`new` 在初始化或 `setup_script` 阶段失败时容器会直接退出并报错，`resume` 会拒绝未建立有效会话的运行。就绪后在界面内退出 Harness 会退回容器 `bash`（不停止容器），在 `bash` 中执行 `exit` 才停止并保留容器；处于 `bash` 态的容器也可以直接通过宿主机 `vulnharness resume <run-id>` 重新拉起原会话。

## 运行目录与结果存放

每场运行默认保存在 **`<experiment.json 所在目录>/runs/<实验目录名>-<短ID>/`**。多场对照实验分布在不同子目录时，可通过 `new --runs-dir <dir>` 将它们汇总到同一个目录下：

```text
my-eval/runs/audit-01/
├── .gitignore                 # 自动创建目录时写入 "*"（不覆盖已有文件）
├── pi-a1b2/
│   ├── run.json               # 元数据：run_id、image、image_id、experiment_dir、target、events
│   ├── input/                 # new 时冻结的输入快照（experiment.json、prompt.md、native/、files/、setup.sh）
│   └── output/
│       ├── artifacts/         # 对应容器内 /workspace/artifacts 的产物
│       └── trajectory/        # Harness 会话轨迹、日志与状态信息
└── codex-9c0d/
    └── ...
```

- **凭据与全局索引分离**：解析后的私密环境文件保存在 `~/.vulnharness/private/<run-id>/`（`0700`），不写入运行目录；`~/.vulnharness/index.json` 维护全局运行索引，因此在宿主机任意目录都能直接执行 `ls`、`attach`、`stop`、`down`、`resume`、`rm`。
- **按目录批量查看与清理**：

```sh
vulnharness ls --runs-dir ./runs/audit-01 -a
vulnharness rm --runs-dir ./runs/audit-01
```
