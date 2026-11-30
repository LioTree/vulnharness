---
name: verify-image-behavior
description: 新增 Harness 镜像或修改 driver、共享运行时、基础镜像时，确定受影响的镜像和行为，通过 Core 运行真实 LLM 实验并核对结果。
---

# 验收 Harness 镜像的运行行为

新增 Harness 镜像或改变镜像运行行为时，**必须通过真实 LLM 集成测试**。用本次代码构建所选 Harness 的最新镜像，从 `vulnharness` CLI 启动实验，让 Harness 调用真实模型，验证受影响的用户行为。

运行前，根据本次需求列出要验的用户行为，每项写明：在什么条件下，用户做什么，应看到什么结果。

- **新增独立镜像**：只验新镜像。逐项对照[配置参考](../../../docs/configuration.md)与[镜像说明](../../../docs/images.md)，核对镜像需支持的输入与生命周期行为：`config` 可写物化、`files` 首次铺设、`setup_script` 执行与失败中止、轨迹目录落盘、`stop → resume` 与 `down → resume` 续接原会话且不重发首条 prompt、就绪后退出 TUI 退回 `bash` 且能继续 `resume`、权限与审批策略不被静默放宽。
- **修改已有镜像**：只验改动涉及的行为。若改到共享运行时、基础镜像或 Core 与镜像的接口，沿调用和构建关系找出受影响的镜像，分别验各自受影响的路径。

**按能独立出错的行为设计实验。** 同一机制下能独立失效的分支，分别写出触发它的输入和能判定对错的结果。逐项问：“如果镜像忽略这个输入或走错分支，我的检查还会通过吗？”如果会，就换输入或观察点。

跟到 Harness 实际消费输入的位置，从请求、会话轨迹、命令输出或产物核对结果。一次实验可以验证多项，只要每项都有可单独核对的证据。

**回到运行前的清单，逐项判定。** 把每项预期与本次实际输入和观察结果对照。结果不符记为失败；没有触发行为或证据不足的项要补测，仍缺证据就记为未验证。范围内有失败或未验证项，本次验收就不能通过。

## 例：`stop → resume` 与 `down → resume` 的文件与会话行为

首轮通过 `files` 投放 `/workspace/AGENTS.md`（写入标记 A），并让模型在首轮同时完成三件事：记住一个随机口令、把 `/workspace/AGENTS.md` 改写为标记 B、向 `/workspace/artifacts/out.txt` 写入产物。

1. 执行 `vulnharness stop` → `vulnharness resume`：核对 `/workspace/AGENTS.md` 仍为标记 B、会话能答出首轮口令且首条 prompt 未重复发送。
2. 执行 `vulnharness down` → `vulnharness resume`：核对 `/workspace/AGENTS.md` 恢复为初始快照标记 A、`output/artifacts/out.txt` 仍在、会话仍能答出首轮口令且首条 prompt 未重复发送。

## 例：退出 TUI 退回 `bash` 与权限边界

1. 在工作目录外准备一处可写挂载，让 Harness 写入指定标记并读回，确认未要求人工审批（若用户在配置中显式设置了审批限制，则验证限制未被静默放宽）。
2. 就绪后退出 TUI，确认终端复位并落入容器交互式 `bash`（容器未退出），此时从宿主机执行 `vulnharness resume` 能重新拉起原会话。
