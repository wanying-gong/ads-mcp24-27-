// Drives the official MCP Inspector web UI and screenshots the states that matter for
// P4-M3 (notifications/tools/list_changed): the idle split tool list, the list after
// connect_session, and the list after disconnect_session.
//
// Why a browser at all: tools/tools_list_changed.rs (Rust, our own peer),
// tools/verify_rust_server.py (our own client) and tools/mcp_notify_check.mjs (official TS
// SDK) already prove the notification arrives. None of them prove the human-visible part —
// that a real host refreshes the list it is holding. That is the failure mode where every
// scripted client passes while the editor keeps a stale tool list, and it is what this
// checks. It is asserted, not just photographed: every screenshot is paired with the
// `tools/list` **response JSON the Inspector actually received**, read out of its protocol
// panel and parsed — not with whatever text happens to be visible on screen.
//
// Verification deps stay outside the repo (same discipline as tools/mcp_notify_check.mjs):
//
//   mkdir -p /tmp/ads-mcp-npm && cd /tmp/ads-mcp-npm \
//     && npm i @modelcontextprotocol/inspector puppeteer-core
//
// Usage:
//   node tools/drive_inspector.mjs <inspector-url> <out-dir> <session-pid>
//
// Start the Inspector first:
//   node /tmp/ads-mcp-npm/node_modules/.bin/mcp-inspector --web \
//     --config /tmp/ads-mcp-npm/inspector-config.json --server ads-classic-split --transport stdio
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const [, , url, outDir, sessionPid] = process.argv;
if (!url || !outDir || !sessionPid) {
  console.error('usage: node drive_inspector.mjs <inspector-url> <out-dir> <session-pid>');
  process.exit(2);
}
fs.mkdirSync(outDir, { recursive: true });

const npmDir = process.env.ADS_MCP_NPM_DIR || '/tmp/ads-mcp-npm';
let puppeteer;
try {
  ({ default: puppeteer } = await import(
    pathToFileURL(
      path.join(npmDir, 'node_modules', 'puppeteer-core', 'lib', 'puppeteer', 'puppeteer-core.js'),
    ).href,
  ));
} catch (e) {
  console.error(
    `cannot load puppeteer-core from ${npmDir}/node_modules (${e.message})\n` +
      'install the verification deps: mkdir -p /tmp/ads-mcp-npm && cd /tmp/ads-mcp-npm && ' +
      'npm i @modelcontextprotocol/inspector puppeteer-core',
  );
  process.exit(2);
}
const chrome = process.env.ADS_MCP_CHROME || '/usr/bin/google-chrome';
if (!fs.existsSync(chrome)) {
  console.error(`no browser at ${chrome} — set ADS_MCP_CHROME`);
  process.exit(2);
}

const b = await puppeteer.launch({
  executablePath: chrome,
  headless: 'new',
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});
const p = await b.newPage();
await p.setViewport({ width: 1600, height: 1050, deviceScaleFactor: 1 });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let failures = 0;
const expect = (cond, label, detail = '') => {
  console.log(`  [${cond ? 'PASS' : 'FAIL'}] ${label}${detail ? `  (${detail})` : ''}`);
  if (!cond) failures += 1;
};

async function clickText(text, { nth = 0 } = {}) {
  const ok = await p.evaluate((t, n) => {
    const leaves = [...document.querySelectorAll('*')].filter(
      (x) => x.children.length === 0 && (x.textContent || '').trim() === t,
    );
    const uniq = [...new Set(leaves.map((el) => el.closest('button') || el.closest('[role=button]') || el))];
    if (uniq.length <= n) return false;
    uniq[n].click();
    return true;
  }, text, nth);
  await sleep(1000);
  return ok;
}

async function shot(name) {
  const file = path.join(outDir, name);
  await p.screenshot({ path: file, fullPage: true });
  console.log(`  [shot] ${file}`);
}

// The tool names from the newest `tools/list` **response** the Inspector received. The
// protocol panel materialises payloads only once a message row is expanded, so instead of
// scraping the visible DOM we ask the Inspector to **export** its message log and parse that:
// it is the protocol traffic as the host recorded it, which a stale UI cannot fake.
async function exportProtocolLog(tag) {
  const dir = path.join(outDir, '_exports');
  fs.mkdirSync(dir, { recursive: true });
  const before = new Set(fs.readdirSync(dir));
  const cdp = await p.target().createCDPSession();
  await cdp.send('Page.setDownloadBehavior', { behavior: 'allow', downloadPath: dir });
  // The Messages/Protocol panel's own Export button, not the Servers panel's one.
  const clicked = await p.evaluate(() => {
    const heading = [...document.querySelectorAll('*')].find(
      (x) => x.children.length === 0 && (x.textContent || '').trim() === 'Messages',
    );
    let node = heading;
    for (let up = 0; node && up < 6; up += 1, node = node.parentElement) {
      const btn = [...(node?.querySelectorAll('button') || [])].find(
        (x) => (x.innerText || '').trim() === 'Export',
      );
      if (btn) { btn.click(); return true; }
    }
    return false;
  });
  if (!clicked) return { error: 'protocol Export button not found' };
  let file = null;
  for (let i = 0; i < 40 && !file; i += 1) {
    await sleep(250);
    const fresh = fs.readdirSync(dir).filter((f) => !before.has(f) && !f.endsWith('.crdownload'));
    if (fresh.length) file = path.join(dir, fresh[0]);
  }
  if (!file) return { error: 'no export file appeared' };
  const text = fs.readFileSync(file, 'utf8');
  fs.renameSync(file, path.join(dir, `${tag}.json`));
  try {
    return { json: JSON.parse(text) };
  } catch (e) {
    return { error: `export not JSON (${e.message}): ${text.slice(0, 80)}` };
  }
}

// Tool names in the last tools/list result of an exported protocol log. Entries look like
// `{id, timestamp, direction, origin, message, response, duration}` — the reply lives in
// `response.result`, not `message.result` (measured against Inspector v2.11.0).
function toolsFromExport(entries) {
  let last = null;
  for (const e of entries || []) {
    const result = e?.response?.result ?? e?.message?.result;
    if (result && Array.isArray(result.tools)) last = result.tools.map((t) => t.name);
  }
  return last;
}

function notifCountFromExport(entries) {
  return (entries || []).filter((e) => {
    const m = e?.message?.method ?? e?.method;
    return m === 'notifications/tools/list_changed';
  }).length;
}

// The tool list is fetched when the Tools tab opens. Receiving tools/list_changed does **not**
// make the Inspector re-list: measured on v2.11.0 it flags the list stale ("List updated" +
// a Refresh button) and waits. So re-listing means clicking that Refresh — flipping tabs
// shows the stale list and made this harness report a false failure.
async function refetchTools() {
  const clicked = await p.evaluate(() => {
    const heading = [...document.querySelectorAll('*')].find(
      (x) => x.children.length === 0 && /^Tools \(\d+\)$/.test((x.textContent || '').trim()),
    );
    let node = heading;
    for (let up = 0; node && up < 6; up += 1, node = node.parentElement) {
      const btn = [...(node?.querySelectorAll('button') || [])].find(
        (x) => (x.innerText || '').trim() === 'Refresh',
      );
      if (btn) { btn.click(); return true; }
    }
    return false;
  });
  if (!clicked) {
    await clickText('Servers');
    await sleep(600);
    await clickText('Tools');
  }
  await sleep(2500);
  return clicked;
}

// The human-visible half of the evidence: after the notification the host marks its tool list
// stale instead of silently keeping it. Nothing else in this repo can observe that.
async function staleBadgeSeen() {
  return p.evaluate(() => /List updated/i.test(document.body.innerText));
}

async function runTool(name, args) {
  if (!(await clickText(name))) throw new Error(`tool ${name} not selectable in the left list`);
  await sleep(800);
  if (args) {
    const filled = await p.evaluate((a) => {
      // Anchor on the field's own label, then walk up: the input is a **sibling** of the
      // label block, not a descendant (and "last input on the page" once typed the value
      // into the protocol panel's search box).
      const leaf = [...document.querySelectorAll('*')].find((x) => {
        // The field label is `session_id` as a **direct text node** with the required-field
        // asterisk in a child <span>, so "element with no children" never matches it.
        const own = [...x.childNodes].filter((n) => n.nodeType === 3)
          .map((n) => n.textContent).join('').trim().replace(/\*$/, '').trim();
        return own === a.label;
      });
      if (!leaf) return 'no label';
      for (let node = leaf, up = 0; node && up < 5; up += 1, node = node.parentElement) {
        const box = [...(node.parentElement?.querySelectorAll('input,textarea,select') || [])]
          .find((i) => !['checkbox', 'radio', 'hidden'].includes(i.type) &&
            (i.getAttribute('aria-label') || '') !== 'Search');
        if (box) {
          const proto = box.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement : window.HTMLInputElement;
          Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(box, String(a.value));
          box.dispatchEvent(new Event('input', { bubbles: true }));
          box.dispatchEvent(new Event('change', { bubbles: true }));
          return true;
        }
      }
      return 'no input near label';
    }, args);
    if (filled !== true) throw new Error(`could not fill field ${args.label}: ${filled}`);
  }
  if (!(await clickText('Execute Tool'))) throw new Error('Execute Tool button not found');
  await sleep(5000);
}

await p.goto(url, { waitUntil: 'networkidle2', timeout: 60000 });
await sleep(2500);

// 1. connect through the card's toggle
await p.evaluate(() => {
  const box = [...document.querySelectorAll('input[type=checkbox]')].find((i) =>
    (i.getAttribute('aria-label') || '').startsWith('Connect or disconnect'));
  box?.click();
});
await sleep(9000);
expect(await p.evaluate(() => /Connected/.test(document.body.innerText)),
  'inspector connected to our server over stdio');

// 2. idle split surface: session tools must be absent
await clickText('Tools');
await sleep(2500);
await shot('01-idle-tools.png');
let exp = await exportProtocolLog('01-idle');
if (exp.error) { console.log(`  (export failed: ${exp.error})`); }
let idle = exp.json ? toolsFromExport(exp.json) : null;
console.log(`  idle tools/list returned: ${idle ? idle.join(', ') : 'UNREADABLE'}`);
expect(Array.isArray(idle), 'read tools/list responses out of the exported protocol log');
expect(idle?.includes('list_sessions'), 'idle list publishes list_sessions');
expect(idle?.includes('search_docs') && idle?.includes('get_docs'), 'idle list publishes the docs tools');
expect(!idle?.includes('execute_python'), 'idle list hides execute_python');
expect(!idle?.includes('workspace_summary'), 'idle list hides workspace_summary');
expect(!idle?.includes('disconnect_session'), 'idle list hides disconnect_session');

// 3. connect_session is what must trigger the notification
await runTool('connect_session', { label: 'session_id', value: sessionPid });
await shot('02-after-connect-session.png');

// 4. the host must hold the session tools now, without reconnecting
const badge = await staleBadgeSeen();
await shot('02b-stale-badge.png');
expect(badge, 'host marks the tool list stale after the notification ("List updated")');
const usedRefresh = await refetchTools();
expect(usedRefresh, 're-listed via the panel Refresh control');
await shot('03-tools-after-connect.png');
exp = await exportProtocolLog('03-after-connect');
const after = exp.json ? toolsFromExport(exp.json) : null;
console.log(`  after connect tools/list returned: ${after ? after.join(', ') : 'UNREADABLE'}`);
expect(after?.includes('execute_python'), 'execute_python appeared with no reconnect');
expect(after?.includes('workspace_summary'), 'workspace_summary appeared');
expect(after?.includes('disconnect_session'), 'disconnect_session appeared');
expect(!after?.includes('start_local_session'), 'start_local_session stays hidden while remote-connected');

// 5. and the list must shrink again after disconnect
await runTool('disconnect_session');
const badge2 = await staleBadgeSeen();
expect(badge2, 'disconnect also marks the list stale again');
await refetchTools();
await shot('04-tools-after-disconnect.png');
exp = await exportProtocolLog('04-after-disconnect');
const back = exp.json ? toolsFromExport(exp.json) : null;
console.log(`  after disconnect tools/list returned: ${back ? back.join(', ') : 'UNREADABLE'}`);
expect(!back?.includes('execute_python'), 'execute_python went away after disconnect');
expect(back?.includes('list_sessions'), 'list_sessions still there');

// 6. the notification must be visible in the host's own protocol log
await clickText('Protocol');
await sleep(1500);
exp = await exportProtocolLog('05-protocol');
const notifHits = exp.json ? notifCountFromExport(exp.json) : -1;
const seenInDom = await p.evaluate(() =>
  (document.body.innerText.match(/NOTIFICATIONS\/TOOLS\/LIST_CHANGED/gi) || []).length);
await shot('05-protocol-notifications.png');
expect(notifHits >= 2, 'exported protocol log contains notifications/tools/list_changed',
  `${notifHits} in the export, ${seenInDom} rendered on screen`);

await b.close();
console.log(failures === 0 ? '\nALL VISUAL CHECKS PASSED' : `\n${failures} VISUAL CHECK(S) FAILED`);
process.exit(failures === 0 ? 0 : 1);
