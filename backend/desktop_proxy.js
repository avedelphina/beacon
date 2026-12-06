// Claude Desktop starts local MCP servers over stdio and has no field for a bearer header, so a
// token-only Beacon cannot be added to it as a connector. This forwards stdio to /board/mcp.
// No dependencies: Desktop runs it with its own Node. Shipped inside beacon.mcpb (backend/mesh.py).
"use strict";
const http = require("http");
const https = require("https");
const readline = require("readline");
const tls = require("tls");

const url = new URL(process.env.BEACON_URL);
const token = (process.env.BEACON_TOKEN || "").trim().replace(/^Bearer\s+/i, "");
// Node trusts only its bundled roots; a Beacon behind a private CA is in the system store.
const ca = tls.getCACertificates
  ? [...tls.getCACertificates("default"), ...tls.getCACertificates("system")]
  : undefined;
let version;

function post(body) {
  return new Promise((resolve, reject) => {
    const headers = {
      "content-type": "application/json",
      "content-length": Buffer.byteLength(body),
      accept: "application/json, text/event-stream",
      authorization: `Bearer ${token}`,
    };
    if (version) headers["mcp-protocol-version"] = version;
    const lib = url.protocol === "https:" ? https : http;
    const req = lib.request(url, { method: "POST", headers, ca, timeout: 120000 }, (res) => {
      let text = "";
      res.setEncoding("utf8");
      res.on("data", (chunk) => { text += chunk; });
      res.on("end", () => resolve({ status: res.statusCode, text }));
      res.on("error", reject);
    });
    req.on("timeout", () => req.destroy(new Error("Beacon did not answer in 120 s")));
    req.on("error", reject);
    req.end(body);
  });
}

const send = (message) => process.stdout.write(JSON.stringify(message) + "\n");

readline.createInterface({ input: process.stdin }).on("line", async (line) => {
  let message;
  try { message = JSON.parse(line); } catch { return; }
  try {
    const { status, text } = await post(line);
    let reply;
    try { reply = JSON.parse(text); } catch { reply = undefined; }
    if (reply?.jsonrpc && (status < 300 || reply.id === message.id)) {
      if (message.method === "initialize") version = reply.result?.protocolVersion;
      return send(reply);
    }
    if (status === 401) throw new Error("Beacon refused the token. Make a new one on its Agents tab.");
    if (status >= 300 || text.trim()) throw new Error(`Beacon answered ${status}: ${text.slice(0, 200)}`);
  } catch (err) {
    console.error(`beacon: ${err.message}`);
    if (message.id !== undefined && message.method) {
      send({ jsonrpc: "2.0", id: message.id, error: { code: -32000, message: err.message } });
    }
  }
});
