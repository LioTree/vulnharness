/** Test-only scripted provider. Real Pi dispatches the unmodified Teams tools.
 * Registered only by pi_teams_smoke's project mount; never enabled in a run.
 */
import { createAssistantMessageEventStream } from "@earendil-works/pi-ai";
import { appendFileSync, readFileSync } from "node:fs";

const experiment = JSON.parse(readFileSync("/run/vulnharness/experiment.json", "utf8"));
const main = experiment.models.main;
const [provider, modelId] = main.id.split("/");
const team = "vh-offline-smoke";
const marker = "VH_CHILD_NO_MODEL_COMPLETE";
const child = !!process.env.PI_AGENT_NAME;
const explicitOverride = process.env.VH_SMOKE_OVERRIDE === "1";
const overrideModel = main.id.endsWith("grok-4.6") ? "grok-oauth/grok-4.7" : "grok-oauth/grok-4.6";

export default function (pi: any) {
  const catalog = JSON.parse(readFileSync("/root/.pi/agent/models.json", "utf8"));
  // Preserve the compiled model IDs/thinking map; replace inference ONLY in this
  // network-disabled test container. No ACP server or Teams tool is simulated.
  pi.registerProvider(provider, {
    api: "vh-no-model",
    baseUrl: "http://offline.invalid/v1",
    apiKey: "offline-dummy-not-a-credential",
    models: catalog.providers[provider].models.map((model: any) => ({
      ...model, api: "vh-no-model",
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    })),
    streamSimple(model: any, context: any) {
      const stream = createAssistantMessageEventStream();
      const results = context.messages.filter((message: any) => message.role === "toolResult");
      const failed = results.find((message: any) => message.isError);
      const done = (name: string) => results.some((message: any) => message.toolName === name);
      let tool: string | undefined;
      let args: any;
      if (!failed && child) {
        const userText = context.messages.filter((message: any) => message.role === "user")
          .flatMap((message: any) => typeof message.content === "string" ? [message.content] : message.content.map((part: any) => part.text || "")).join("\n");
        const taskId = userText.match(/assigned task (\S+):/i)?.[1];
        if (!done("task_complete")) {
          tool = "task_complete";
          args = { team_name: team, task_id: taskId, summary: marker };
        } else if (!done("team_message")) {
          tool = "team_message";
          args = { team_name: team, to: "team-lead", content: marker };
        }
      } else if (!failed) {
        if (!done("team_create")) {
          tool = "team_create";
          args = { team_name: team };
        } else if (!done("delegate_task")) {
          tool = "delegate_task";
          args = {
            team_name: team, teammate_name: "offline-child", cwd: "/workspace",
            task_subject: "No-model terminal integration smoke",
            task_description: "Deterministic local fixture: complete this task and report to the lead.",
            ...(explicitOverride ? { model: overrideModel, thinking: "low" } : {}),
          };
        } else if (!results.some((message: any) => message.toolName === "team_wait" &&
          message.details?.outcome === "message" && JSON.stringify(message.details.messages).includes(marker))) {
          if (results.filter((message: any) => message.toolName === "team_wait").length < 5) {
            tool = "team_wait";
            args = { team_name: team, timeout_seconds: 15 };
          }
        }
      }
      const output: any = {
        role: "assistant", api: model.api, provider: model.provider, model: model.id,
        timestamp: Date.now(), stopReason: tool ? "toolUse" : "stop",
        content: tool ? [{ type: "toolCall", id: `smoke-${results.length}`, name: tool, arguments: args }] :
          [{ type: "text", text: failed ? "NO_MODEL_SMOKE_TOOL_FAILED" : "NO_MODEL_SMOKE_COMPLETE" }],
        usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } },
      };
      appendFileSync("/var/lib/vulnharness/trajectory/smoke-provider.jsonl", JSON.stringify({
        mode: "local-scripted-not-LLM", role: child ? "child" : "lead", tool: tool || null,
        model: `${model.provider}/${model.id}`, effort: pi.getThinkingLevel(),
      }) + "\n");
      stream.push({ type: "start", partial: output });
      if (tool) stream.push({ type: "toolcall_end", contentIndex: 0, toolCall: output.content[0], partial: output });
      stream.push({ type: "done", reason: output.stopReason, message: output });
      stream.end();
      return stream;
    },
  });
  pi.on("session_start", (_event: any, ctx: any) => {
    pi.appendEntry("vh-no-model-smoke", {
      role: child ? "child" : "lead", pid: process.pid,
      model: `${ctx.model?.provider}/${ctx.model?.id}`, effort: pi.getThinkingLevel(),
      sessionFile: ctx.sessionManager.getSessionFile(),
      TMUX: process.env.TMUX, TMUX_PANE: process.env.TMUX_PANE,
      stdinTTY: !!process.stdin.isTTY, stdoutTTY: !!process.stdout.isTTY,
    });
  });
}
