# 实验配置参考

`experiment.json` 是一个 JSON 对象。`schema` 填 `vulnharness.experiment-file/v1`，`image` 选用本次运行的 Harness 镜像。可从[首页的第一场实验](../README.md#准备配置)复制一份能运行的配置。

## 模型、服务与子代理

`models.main` 选择主代理。要给子代理单独指定模型或强度，在同一份配置中加入 `models.roles.subagent`。例如，两者使用同一模型，主代理用 `high`，子代理用 `low`：

```json
{
  "models": {
    "main": { "model": "commandcode/deepseek/deepseek-v4.1-flash", "effort": "high" },
    "roles": {
      "subagent": { "model": "commandcode/deepseek/deepseek-v4.1-flash", "effort": "low" }
    }
  }
}
```

| 模型字段 | 含义 |
| --- | --- |
| `model` | 必填。格式为 `服务名/模型名`。只有一个服务时可省略服务名前缀。 |
| `effort` | 可选。省略时采用原生默认值，`off` 表示显式关闭推理。其他可选值为 `minimal`、`low`、`medium`、`high`、`xhigh`、`max`、`ultra`；可用档位取决于服务和模型。 |
| `capacity.context_tokens` | 可选的正整数，供 Harness 管理上下文窗口。例如 `"capacity": {"context_tokens": 64000}`。单次回答的输出长度另由模型和 Harness 决定。 |

要单独比较推理强度，沿用同一镜像、模型、提示词和目标，把 `models.main.effort` 从 `low` 改为 `high`，再执行一次 `new`。

配置子代理只影响它被调用时的行为。省略 `roles.subagent` 时，由原生 Harness 或镜像内的子代理插件选择默认设置。

要接入第二个服务，在 `providers` 中为它取名，在 `auth.json` 的 `providers` 下用同名保存凭据，再把相应角色的 `model` 指向该服务。凭据默认取自 `~/.vulnharness/auth.json`，也可通过 `new --auth` 选择其他凭据文件。`base_url` 是容器实际访问的地址，`wire` 按服务选择 `chat_completions`、`responses` 或 `generate_content`。通过网关连接时，可用 `upstream_base_url` 标明上游地址，供镜像选择兼容设置；省略时按 `base_url` 判断。

Pi Extended 和 OpenCode Vanilla 可用 `generate_content` 直连 Google AI Studio。将下列字段加入实验配置，并在 `auth.json` 中使用同名服务保存 AI Studio 凭据：

```json
{
  "providers": {
    "google-ai-studio": {
      "base_url": "https://generativelanguage.googleapis.com/v1beta",
      "wire": "generate_content"
    }
  },
  "models": {
    "main": { "model": "google-ai-studio/gemma-4-26b-a4b-it" }
  }
}
```

`base_url` 包含 API 版本。对于支持 Google `thinkingLevel` 的模型，可指定模型支持的 `minimal`、`low`、`medium` 或 `high`；其他模型可省略 `effort`，使用服务默认值。

## 任务、指令与文件

| 需要传入的内容 | 配置方式 | 运行时的位置 |
| --- | --- | --- |
| 第一条任务消息 | `prompt_file` 或 `new --prompt`，至少提供一个 | 原文保存在运行目录的 `input/prompt.md` |
| 每场都要遵守的项目约定 | `agents_file` 或 `new --agents`，可选 | 保存到 `input/AGENTS.md`，挂载为容器内的 `/workspace/AGENTS.md` |
| 供 Agent 阅读的目标目录 | `new --target` 或 `new --fetch` | 只读挂载到 `/workspace/target` |
| Agent 生成的产物 | 任务中指定写入 `/workspace/artifacts` | 保存在宿主机运行目录的 `output/artifacts` |

配置文件中的相对路径以配置文件所在目录为准。命令行中的相对路径以当前目录为准；`--prompt` 和 `--agents` 分别优先于对应的配置字段。要沿用已有配置，临时换一份任务和约定：

```sh
vulnharness new --experiment ./experiment.json --target ./target \
  --prompt ./another-prompt.md --agents ./AGENTS.md
```

## Skills 与 MCP

`skills` 和 `mcp.servers` 都是可选数组。Skill 由 Core 在宿主机获取，随运行输入保存，供 Harness 加载。MCP 服务则在容器内获取、准备，通过 stdio 接入 Harness。

两者的 `source` 用同样的方式固定来源：

| `source.type` | 需要填写 | 可选 |
| --- | --- | --- |
| `git` | `url`、完整的 40 位 `commit` | Git MCP 可用 `entry` 指定仓库内的入口文件 |
| `npm` | `package`、精确的 `version` | `registry` 默认为 `https://registry.npmjs.org`；npm MCP 可用 `bin` 选择可执行入口 |

**选择 Skill 目录。** 每个 `skills[]` 条目的 `path` 相对于来源根目录，省略时取 `.`。所选目录或其子目录须包含 `SKILL.md`。例如从一个包含多个 Skill 的仓库中只加载一个：

```json
{
  "skills": [{
    "source": {
      "type": "git",
      "url": "https://github.com/cursor/plugins.git",
      "commit": "bf0c7cd80abdbf7fe47b634978a7d1b4071f71a7"
    },
    "path": "pstack/skills/principle-prove-it-works"
  }]
}
```

**启动 MCP 服务。** 每个 `mcp.servers[]` 条目用 `name` 命名。名称可含字母、数字、连字符和下划线；区分两个服务时，名字仅有连字符和下划线的差异会冲突。

- npm 包只提供一个可执行入口时可省略 `source.bin`；有多个时写明要启动的入口。`args` 依次传给它。
- Git 来源需提供 `command`。例如 `command` 为 `node`、`source.entry` 为 `server.js`、`args` 为 `["--stdio"]` 时，会用 Node 执行指定提交里的脚本并传入 `--stdio`。
- `prepare` 和 `check` 是依次执行的命令列表，每条命令是参数数组。例如 `"prepare": [["npm", "ci"]]` 适用于带锁文件的 Node 项目。两阶段在包或仓库目录中运行，先准备、后检查，失败时中止准备。重建容器也会执行它们。
- `env` 把变量传给准备命令和服务进程。实验配置会随运行保存，模型服务的密钥放在单独的 `auth.json` 中。

## 挂载与原生配置

`environment.mounts` 为目标目录以外的文件增加挂载。例如，只读提供一份项目约定，并允许 Agent 在宿主机的工作目录中写文件：

```json
{
  "environment": {
    "mounts": [
      { "source": "./notes.md", "target": "/workspace/notes.md" },
      { "source": "./scratch", "target": "/workspace/scratch", "read_only": false }
    ]
  }
}
```

宿主机的 `source` 须已存在，容器内的 `target` 填绝对路径，且须避开 `/workspace/target`、`/workspace/artifacts`、`/workspace/AGENTS.md` 和 `/vh` 及其上下级路径。`read_only` 默认为 `true`。可写挂载会直接修改宿主文件，两场运行挂载同一目录时会看到彼此留下的内容。

`environment.runtime` 可指定宿主 Docker 已安装的运行时，省略时采用 Docker 默认值。如果模型网关运行在宿主机上，可设置 `"extra_hosts": {"host.docker.internal": "host-gateway"}`，让容器通过这个主机名访问网关。`extra_hosts` 也接受 Docker 的 `["主机名:地址"]` 格式。

`extra_config` 供镜像补充原生设置。例如 Pi 可用 `{"settings": {"theme": "dark"}}` 设置主题，也支持 `models` 和 `mcp` 原生文档；OpenCode 接受自己的原生配置对象。已由通用字段管理的配置项发生冲突时，镜像会报错。
