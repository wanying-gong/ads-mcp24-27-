// Independent verification that our server honours the capability it advertises.
//
// Everything else in this repo checks the notification with code we wrote (Rust test over
// a duplex pipe, Python verifier over stdio). This one uses the **official
// @modelcontextprotocol/typescript-sdk client**, i.e. a different implementation of the
// protocol — which is what a real MCP host (VS Code, Claude Desktop, …) is. If our
// framing of `notifications/tools/list_changed` were subtly wrong, our own clients could
// still pass while an editor silently never refreshed.
//
// Needs the SDK on disk (kept out of the repo; it is a verification dependency, not ours):
//
//   mkdir -p /tmp/ads-mcp-npm && cd /tmp/ads-mcp-npm && npm i @modelcontextprotocol/sdk
//
// Then, with a live ADS session published under HOME:
//
//   node tools/mcp_notify_check.mjs --server mcp/target/debug/ads-mcp-classic \
//       --surface split --session <pid>
//
// Exit code 0 = the third-party client saw exactly the notifications we promised.

import { pathToFileURL } from "node:url";

// ESM ignores NODE_PATH, and dropping node_modules into this repo would make a third
// party's dependency look like ours — so the SDK is loaded by absolute path instead.
const sdkDir = process.env.ADS_MCP_SDK_DIR || "/tmp/ads-mcp-npm/node_modules";
// The package's exports map exposes ./client; inside the tarball that is dist/esm/…,
// and older layouts put it at client/… — try both so this works across SDK versions.
const pkg = "@modelcontextprotocol/sdk";
// The package's exports map exposes ./client; inside the tarball that lives under
// dist/esm/, older layouts put it at the top level — try both so this works across
// SDK versions.
const loadModule = async (rel) => {
  for (const candidate of [`${pkg}/dist/esm/${rel}.js`, `${pkg}/${rel}.js`]) {
    try {
      return await import(pathToFileURL(`${sdkDir}/${candidate}`).href);
    } catch (err) {
      if (err?.code !== "ERR_MODULE_NOT_FOUND") throw err;
    }
  }
  console.error(
    `cannot find ${pkg}/${rel} under ${sdkDir}\ninstall the official SDK once:\n` +
    `  mkdir -p ${sdkDir.replace(/\/node_modules$/, "")} && cd ${sdkDir.replace(/\/node_modules$/, "")} && npm i @modelcontextprotocol/sdk\n` +
    `or point ADS_MCP_SDK_DIR at an existing node_modules.`,
  );
  process.exit(2);
};
const { Client } = await loadModule("client/index");
const { StdioClientTransport } = await loadModule("client/stdio");
// The SDK's setNotificationHandler wants its own zod schema, not a bare {method}.
const { ToolListChangedNotificationSchema } = await loadModule("types");

function arg(name, fallback = undefined) {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith("--") ? process.argv[i + 1] : fallback;
}
const flag = (name) => process.argv.includes(`--${name}`);

const server = arg("server", "mcp/target/debug/ads-mcp-classic");
const surface = arg("surface", "split");
const sessionId = arg("session");
const binary = arg("worker-python");

const results = [];
const check = (ok, label, detail = "") => {
  results.push({ ok, label });
  console.log(`  [${ok ? "PASS" : "FAIL"}] ${label}${detail ? `  (${detail})` : ""}`);
};

const env = { ...process.env };
if (binary) env.ADS_MCP_PYTHON = binary;

const transport = new StdioClientTransport({
  command: server,
  args: ["--surface", surface],
  env,
});
const client = new Client({ name: "ads-mcp-notify-check", version: "1.0.0" });

// This is the whole point of the script: a handler installed by a *foreign* client
// implementation, fired by our server.
const seen = [];
client.setNotificationHandler(ToolListChangedNotificationSchema, async () => {
  seen.push("tools/list_changed");
});

await client.connect(transport);
console.log(`connected to ${server} (--surface ${surface})\n`);

const names = async () => (await client.listTools()).tools.map((t) => t.name);

const before = await names();
if (surface === "split") {
  check(!before.includes("execute_python"), "idle split surface hides execute_python", before.join(","));
} else {
  check(before.length === 8, "native surface publishes the 8 stock tools", String(before.length));
}
check(seen.length === 0, "no notification before anything changed", seen.join(","));

let expected = 0;
if (sessionId) {
  const res = await client.callTool({ name: "connect_session", arguments: { session_id: Number(sessionId) } });
  const text = res.content?.[0]?.text ?? "";
  check(!res.isError, "connect_session succeeded", text.replace(/\s+/g, " ").slice(0, 90));
  if (surface === "split") expected += 1;
  await new Promise((r) => setTimeout(r, 800)); // let the pushed notification land
  check(seen.length === expected,
        `third-party client received ${expected} notification(s) after connect`, seen.join(",") || "none");
  const attached = await names();
  if (surface === "split") {
    check(attached.includes("execute_python") && attached.join() !== before.join(),
          "the list that changed is the one the client now sees", attached.join(","));
  }

  const disc = await client.callTool({ name: "disconnect_session", arguments: {} });
  check(!disc.isError, "disconnect_session succeeded", disc.content?.[0]?.text?.slice(0, 60));
  if (surface === "split") expected += 1;
  await new Promise((r) => setTimeout(r, 800));
  check(seen.length === expected,
        `and ${expected} after disconnect`, seen.join(",") || "none");
} else {
  console.log("  (no --session given: checked the handshake and the static surface only)");
}

await client.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} passed`);
process.exit(failed.length ? 1 : 0);
