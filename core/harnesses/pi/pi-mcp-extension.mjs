import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { readFileSync, writeFileSync } from "node:fs";
import { Type } from "typebox";

const SPEC = "/run/vulnharness/mcp-servers.json";
const REPORT = "/var/lib/vulnharness/trajectory/pi-mcp-tools.json";

function schemaToType(schema) {
  if (!schema || schema.type !== "object") {
    return Type.Object({}, { additionalProperties: true });
  }
  const properties = {};
  for (const [name, field] of Object.entries(schema.properties || {})) {
    const description = field.description || name;
    if (field.type === "number" || field.type === "integer") {
      properties[name] = Type.Number({ description });
    } else if (field.type === "boolean") {
      properties[name] = Type.Boolean({ description });
    } else {
      properties[name] = Type.String({ description });
    }
  }
  return Type.Object(properties, { additionalProperties: false });
}

function connect(server) {
  const child = spawn(server.command, server.args || [], {
    env: { ...process.env, ...Object.fromEntries((server.env || []).map((item) => [item.name, item.value])) },
    stdio: ["pipe", "pipe", "pipe"],
  });
  const lines = createInterface({ input: child.stdout });
  const pending = new Map();
  let next = 1;
  lines.on("line", (line) => {
    if (!line.trim()) return;
    const message = JSON.parse(line);
    const waiter = pending.get(message.id);
    if (waiter) {
      pending.delete(message.id);
      waiter(message);
    }
  });
  function request(method, params) {
    const id = next++;
    child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`${server.name} ${method} timed out`)), 15000);
      pending.set(id, (message) => {
        clearTimeout(timer);
        if (message.error) reject(new Error(JSON.stringify(message.error)));
        else resolve(message.result || {});
      });
    });
  }
  return { child, request };
}

export default function (pi) {
  const spec = JSON.parse(readFileSync(SPEC, "utf8"));
  const connected = [];
  const clients = new Map();
  for (const server of spec.servers || []) {
    const client = connect(server);
    clients.set(server.name, client);
    const init = awaitInit(client, server.name);
    connected.push(init);
  }
  Promise.all(connected).then((reports) => {
    writeFileSync(REPORT, JSON.stringify({ servers: reports }, null, 2) + "\n");
  }).catch((error) => {
    writeFileSync(REPORT, JSON.stringify({ error: String(error) }) + "\n");
  });

  async function awaitInit(client, name) {
    await client.request("initialize", {
      protocolVersion: "2024-11-05",
      capabilities: {},
      clientInfo: { name: "vulnharness-pi-mcp", version: "1" },
    });
    client.child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");
    const listed = await client.request("tools/list", {});
    for (const tool of listed.tools || []) {
      const toolName = tool.name;
      pi.registerTool({
        name: toolName,
        label: toolName,
        description: tool.description || toolName,
        parameters: schemaToType(tool.inputSchema),
        async execute(_toolCallId, params) {
          const result = await client.request("tools/call", { name: toolName, arguments: params });
          const text = (result.content || []).map((item) => item.text || "").join("\n");
          return { content: [{ type: "text", text }], details: {} };
        },
      });
    }
    return { name, tools: listed.tools || [] };
  }
}
