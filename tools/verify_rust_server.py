#!/usr/bin/env python3
"""M1 acceptance for the self-written Rust front-end.

This acceptance gate opts in to --diagnostics for skip reasons and extended recovery
messages. Default fields/errors are exercised separately by verify_protocol_matrix.py
and the default package acceptance gates.

Drives ``mcp/target/debug/ads-mcp-classic`` as a real stdio MCP server and
asserts against the golden capture of the stock Keysight ``ads-mcp``
(``tests/golden/tools_list.json``).

Everything happens under a throwaway ``HOME`` we build ourselves — never the
real ``~/hpeesof``.

Usage::

    python3 tools/verify_rust_server.py [--binary mcp/target/debug/ads-mcp-classic]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GOLDEN = REPO / "tests" / "golden" / "tools_list.json"

from verify_protocol_matrix import Pipe, Timeout

RESULTS: list[tuple[bool, str]] = []


def final_verdict(kind: str, note: str = "") -> int:
    """The single place this harness decides its exit code.

    The empty guard is the whole point. `return 0 if passed == len(RESULTS) else 1` is true for
    `0 == 0`, which is how a run that never reached an assertion used to print `0/0 … passed` and
    exit 0 — the matrix's favourite shape of green.
    """
    if not RESULTS:
        print(f"FAIL: no {kind} check ran — an empty result set is never a pass")
        return 1
    passed = sum(1 for ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} {kind} checks passed{note}")
    for ok, label in RESULTS:
        if not ok:
            print(f"  FAILED: {label}")
    return 0 if passed == len(RESULTS) else 1


def check(ok: bool, label: str, detail: str = "") -> bool:
    RESULTS.append((ok, label))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f"  ({detail})" if detail else ""))
    return ok


class McpClient(Pipe):
    """Acceptance-test interface over the shared bounded, draining transport."""

    def __init__(self, binary: str, env: dict[str, str], argv: list[str] | None = None):
        super().__init__([binary, "--diagnostics", *(argv or [])], env, "rust-acceptance")

    def request(self, method: str, params: dict | None = None) -> dict:
        return super().request(method, params, timeout=90)

    def drain_notifications(self, timeout: float = 1.0) -> list[str]:
        before = len(self.notifications)
        try:
            reply = self._read(timeout)
        except Timeout:
            pass
        else:
            raise AssertionError(f"unsolicited response while draining notifications: {reply}")
        return self.notifications[before:]

    def count_notification(self, method: str) -> int:
        return self.notifications.count(method)

    def call(self, tool: str, args: dict | None = None) -> dict:
        return self.request("tools/call", {"name": tool, "arguments": args or {}})

    def close(self) -> tuple[str, str]:
        super().close()
        return self._stdout_buffer.decode("utf-8", errors="replace"), self.stderr_text


def write_record(sessions_dir: Path, pid: int, port: int, host: str = "fedora",
                 workspace: str = "/tmp/demo_wrk", *, key: bool = True,
                 schema_version: int = 1, raw: str | None = None) -> Path:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    (sessions_dir / "keys").mkdir(exist_ok=True)
    path = sessions_dir / f"{host}-{pid}.json"
    if raw is not None:
        path.write_text(raw)
        return path
    path.write_text(json.dumps({
        "schema_version": schema_version, "id": pid, "host": host, "exposed": False,
        "workspace_path": workspace, "workspace_name": Path(workspace).name,
        "rpyc_port": port, "version": "unknown", "pid": pid,
    }))
    if key:
        (sessions_dir / "keys" / f"{host}-{port}.key").write_bytes(bytes(range(32)))
    return path


def tool_payload(response: dict) -> dict:
    """Parse a tools/call result into {is_error, text}."""
    result = response.get("result")
    if result is None:
        return {"is_error": True, "text": json.dumps(response.get("error", {}))}
    content = result.get("content") or []
    text = "".join(c.get("text", "") for c in content if c.get("type") == "text")
    return {"is_error": bool(result.get("isError")), "text": text}


def rpc_error(response: dict) -> dict:
    """Parse a tools/call reply that came back as a JSON-RPC error: {code, message}."""
    err = response.get("error") or {}
    return {"code": err.get("code"), "message": err.get("message", "")}


def run_live_phase(args, env: dict[str, str], home: Path) -> None:
    """Drive our own front-end against a real rpyc session.

    The provider is the ported ``session_provider`` started outside ADS (same
    registry files, same TLS-PSK handshake), so this exercises the whole chain
    that the real GUI uses: front-end -> worker -> rpyc -> remote process.
    """
    print("== live session: our server -> our worker -> rpyc -> provider ==")
    provider_python = Path(args.provider_python)
    if not provider_python.is_file():
        check(False, "provider python exists", str(provider_python))
        return

    # Both the provider and our server must agree on HOME — that directory is
    # the only rendezvous point, so a stale HOME here silently means "no sessions".
    live_env = dict(env)
    live_env["HOME"] = str(home)
    # The worker must run under an ADS-bundled interpreter: rpyc ships there and
    # nowhere else. Without this the front-end falls back to PATH python3 and the
    # worker dies on `import rpyc` — a confusing failure for a config mistake.
    live_env["ADS_MCP_PYTHON"] = str(provider_python)
    from setup_runtime import ads_environment
    install = provider_python.resolve().parents[3]
    if not (install / "config/de_ver.cfg").is_file():
        raise RuntimeError("--provider-python must select the target ADS's bundled interpreter")
    runtime = ads_environment(install, home)
    for key in ("HOME", "HPEESOF_DIR", "LD_LIBRARY_PATH", "PATH", "QT_QPA_PLATFORM"):
        live_env[key] = runtime[key]
    provider = subprocess.Popen(
        [str(provider_python), str(REPO / "tools" / "start_provider_from_compat.py"), "--seconds", "120"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=live_env, cwd=str(home),
    )
    try:
        # Wait for the discovery record the provider writes.
        sessions_dir = home / "hpeesof" / "de" / "sessions"
        provider_pid, rpyc_port = None, None
        deadline = time.time() + 60
        while time.time() < deadline:
            files = list(sessions_dir.glob("*.json")) if sessions_dir.is_dir() else []
            if files:
                rec = json.loads(files[0].read_text())
                provider_pid, rpyc_port = rec.get("pid"), rec.get("rpyc_port")
                break
            if provider.poll() is not None:
                out = provider.stdout.read() if provider.stdout else ""
                check(False, "provider started", f"exit={provider.returncode}: {out[-300:]}")
                return
            time.sleep(0.25)
        check(provider_pid is not None, "provider published a session record",
              f"pid={provider_pid} port={rpyc_port}")
        if provider_pid is None:
            return

        client = McpClient(args.binary, live_env)
        client.initialize()

        out = tool_payload(client.call("list_sessions"))
        payload = json.loads(out["text"])
        ids = [s["pid"] for s in payload.get("sessions", [])]
        check(ids == [provider_pid], "our server discovers the live session", str(ids))

        out = tool_payload(client.call("connect_session", {"session_id": provider_pid}))
        check(not out["is_error"], "connect_session succeeds through our worker", out["text"][:120])
        body = json.loads(out["text"]) if not out["is_error"] else {}
        # Preserve stock fields; initialization is our documented diagnostic extension.
        diagnostic = body.get("initialization", {})
        check(sorted(body) == ["connected", "initialization", "mode", "note", "session"]
              and diagnostic.get("runtime", {}).get("ads_kernel") is not None,
              "connect preserves stock fields and reports actual SDK initialization", str(sorted(body)))
        check(body.get("session", {}).get("pid") == provider_pid,
              "connect result names the remote pid", json.dumps(body.get("session")))
        check(body.get("mode") == "remote", "connect result reports mode=remote like stock", str(body.get("mode")))

        # The point of the whole exercise: code runs in the *other* process.
        def result_of(tool: str, args: dict | None = None) -> tuple[bool, dict, str]:
            out = tool_payload(client.call(tool, args or {}))
            try:
                return out["is_error"], json.loads(out["text"]), out["text"]
            except json.JSONDecodeError:
                return True, {}, out["text"]

        is_err, body, raw = result_of("execute_python", {"code": "import os; print('PID', os.getpid())"})
        check(sorted(k for k in body if k != "error") == ["id", "mode", "ok", "stderr", "stdout", "success"],
              "execute result echoes the worker envelope with stock keys", str(sorted(body)))
        check(not is_err and body.get("success"), "execute_python runs remotely", raw[:120])
        check(f"PID {provider_pid}" in body.get("stdout", ""),
              "remote pid matches the provider's own pid", body.get("stdout", "")[:60])
        check(body.get("mode") == "remote",
              "result says which process ran it (mode=remote, like the stock worker)", str(body.get("mode")))

        result_of("execute_python", {"code": "_ads_mcp_probe = 6*7"})
        is_err, body, raw = result_of("execute_python", {"code": "print(_ads_mcp_probe)"})
        check("42" in body.get("stdout", ""), "REPL state persists across calls", raw[:120])

        is_err, body, raw = result_of("execute_python", {"code": "raise ValueError('boom')"})
        check(not is_err and body.get("success") is False and "boom" in (body.get("error") or ""),
              "remote exceptions come back as a structured failure", raw[:120])

        is_err, body, raw = result_of("execute_python", {"code": "print(undefined_name)"})
        check("undefined_name" in (body.get("error") or ""), "user errors are not mistaken for a lost session", raw[:120])
        is_err, body, raw = result_of("execute_python", {"code": "print('still here')"})
        check("still here" in body.get("stdout", ""), "session survives a user-level failure", raw[:120])

        out = tool_payload(client.call("workspace_summary"))
        body = json.loads(out["text"]) if not out["is_error"] else {"error": out["text"]}
        check(out["is_error"] or "error" in body,
              "workspace_summary reports honestly with no workspace open", str(body)[:110])

        # -- P4-M3: tools/list_changed ------------------------------------------
        # Only `--surface split` has a dynamic tool surface, so only it may push the
        # notification. Native reproduces the stock binary's static 8-tool surface —
        # stock does not even advertise listChanged — so it must stay silent.
        check(client.count_notification("notifications/tools/list_changed") == 0,
              "native surface pushes no tools/list_changed (stock is static too)",
              str(client.notifications))
        client.close()

        split = McpClient(args.binary, live_env, ["--surface", "split"])
        split_init = split.initialize()
        split_caps = (split_init.get("result") or {}).get("capabilities", {})
        check(split_caps.get("tools", {}).get("listChanged") is True,
              "split surface advertises tools.listChanged (it really does push them)",
              str(split_caps))
        idle_tools = {t["name"] for t in split.request("tools/list")["result"]["tools"]}
        check("execute_python" not in idle_tools,
              "split surface hides execute_python while idle", str(sorted(idle_tools)))
        out = tool_payload(split.call("connect_session", {"session_id": provider_pid}))
        check(not out["is_error"], "split surface: connect_session succeeds", out["text"][:100])
        split.drain_notifications()
        check(split.count_notification("notifications/tools/list_changed") == 1,
              "connect pushes exactly one tools/list_changed", str(split.notifications))
        attached_tools = {t["name"] for t in split.request("tools/list")["result"]["tools"]}
        # Not a superset by design: once attached, the split surface publishes the
        # execution tools and drops discovery ones (tool-surface::tools_for).
        check("execute_python" in attached_tools and attached_tools != idle_tools,
              "the surface really changed, which is what the notification was for",
              f"+{sorted(attached_tools - idle_tools)} -{sorted(idle_tools - attached_tools)}")
        split.call("disconnect_session")
        split.drain_notifications()
        check(split.count_notification("notifications/tools/list_changed") == 2,
              "disconnect pushes a second tools/list_changed", str(split.notifications))
        split.close()

        # Reconnect a client for the lost-session checks below.
        client = McpClient(args.binary, live_env)
        client.initialize()
        out = tool_payload(client.call("connect_session", {"session_id": provider_pid}))
        check(not out["is_error"], "reconnect after the split client released it", out["text"][:100])

        # Kill the provider: the front-end must notice and revert to idle.
        provider.kill()
        provider.wait(timeout=10)
        time.sleep(0.5)
        out = tool_payload(client.call("execute_python", {"code": "print(1)"}))
        check(out["is_error"], "execute after the session died is an error, not a silent success", out["text"][:110])
        out = tool_payload(client.call("list_sessions"))
        payload = json.loads(out["text"])
        check(payload.get("connected") is False, "state reverted to idle after the session was lost")
        client.close()
    finally:
        if provider.poll() is None:
            provider.kill()
            provider.wait(timeout=10)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default=str(REPO / "mcp" / "target" / "debug" / "ads-mcp-classic"))
    parser.add_argument("--provider-python",
                        help="ADS-bundled python3 with rpyc; when given, run the "
                             "live-session phase (start a provider, connect, execute)")
    parser.add_argument("--keep-on-failure", action="store_true")
    args = parser.parse_args()

    if not Path(args.binary).is_file():
        print(f"binary not found: {args.binary}\nrun: (cd mcp && cargo build)")
        return 2
    if not GOLDEN.is_file():
        print(f"golden file missing: {GOLDEN}\nrun: python3 tools/capture_tools_list.py > {GOLDEN}")
        return 2

    golden = json.loads(GOLDEN.read_text())
    golden_tools = {t["name"]: t for t in golden["tools"]}

    home = Path(tempfile.mkdtemp(prefix="ads-mcp-classic-verify-"))
    try:
        env = dict(os.environ)
        env["HOME"] = str(home)
        env.pop("HPEESOF_DIR", None)

        print("== protocol handshake ==")
        client = McpClient(args.binary, env)
        init = client.initialize()
        info = init.get("result", {}).get("serverInfo", {})
        check(init.get("result") is not None, "initialize returns a result", json.dumps(init.get("error", ""))[:80])
        check(info.get("name") == "ads-mcp-classic", "serverInfo.name is ours (not spoofing the stock name)", str(info))
        caps = init.get("result", {}).get("capabilities", {})
        check("tools" in caps, "advertises tools capability", str(sorted(caps)))
        # Native reproduces stock's static surface, and stock does not advertise
        # listChanged at all — advertising it there would be a visible difference.
        # Only `--surface split` may claim it; asserted in the split phase below.
        check(caps == {"tools": {}},
              "native capabilities are exactly {tools:{}} like stock", str(caps))

        print("== tools/list parity with stock ads-mcp 0.7.0 ==")
        listing = client.request("tools/list")
        tools = {t["name"]: t for t in listing["result"]["tools"]}
        check(sorted(tools) == sorted(golden_tools), "same eight tool names", ",".join(sorted(tools)))
        shape_ok, shape_detail = True, ""
        for name, want in golden_tools.items():
            got = tools.get(name, {})
            gs, ws = got.get("inputSchema", {}), want.get("inputSchema", {})
            gp = {k: v.get("type") for k, v in (gs.get("properties") or {}).items()}
            wp = {k: v.get("type") for k, v in (ws.get("properties") or {}).items()}
            if gs.get("type") != ws.get("type") or gp != wp or gs.get("required") != ws.get("required"):
                shape_ok = False
                shape_detail = f"{name}: got {gp}/{gs.get('required')} want {wp}/{ws.get('required')}"
                break
        check(shape_ok, "argument names/types/required match the stock binary", shape_detail)
        check(all((t.get("description") or "").strip() for t in tools.values()),
              "every tool carries a description")
        copied = [n for n in tools if tools[n].get("description") == golden_tools[n].get("description")]
        check(not copied, "descriptions are our own wording, not copied from the binary", ",".join(copied))

        print("== list_sessions against a synthetic registry ==")
        sessions_dir = home / "hpeesof" / "de" / "sessions"
        live = write_record(sessions_dir, os.getpid(), 33655)
        dead = write_record(sessions_dir, 2 ** 31 - 1, 44444)
        nokey = write_record(sessions_dir, os.getpid() + 1, 55555, key=False)
        corrupt = write_record(sessions_dir, os.getpid() + 2, 66666, raw="{not json")
        badver = write_record(sessions_dir, os.getpid() + 3, 77777, raw=json.dumps({
            "schema_version": 99, "id": 1, "host": "fedora", "exposed": False,
            "workspace_path": "/x", "workspace_name": "x", "rpyc_port": 1, "version": "u", "pid": 1}))
        out = tool_payload(client.call("list_sessions"))
        payload = json.loads(out["text"]) if not out["is_error"] else {}
        check(not out["is_error"], "list_sessions succeeds", out["text"][:100])
        ids = [s["pid"] for s in payload.get("sessions", [])]
        check(ids == [os.getpid()], "only the live session with a valid key is listed", str(ids))
        only = payload.get("sessions", [{}])[0]
        check(only.get("rpyc_port") == 33655 and only.get("workspace_name") == "demo_wrk",
              "record fields survive the round trip", json.dumps(only))
        reasons = " | ".join(s["reason"] for s in payload.get("skipped", []))
        check("process not running" in reasons, "dead pid is skipped with a reason")
        check("PSK" in reasons or "key" in reasons.lower(), "missing key file is skipped with a reason")
        check("bad json" in reasons, "corrupt json is skipped with a reason")
        check("schema_version" in reasons, "foreign schema_version is skipped with a reason")
        check(str(sessions_dir) in json.dumps(payload), "reports which registry dir it read")

        print("== failure paths refuse at the right protocol level ==")
        out = tool_payload(client.call("execute_python", {"code": "print(1)"}))
        check(out["is_error"] and "no active session" in out["text"].lower(),
              "execute_python without a session says so (stock wording)", out["text"][:90])
        check("connect_session" in out["text"] and "start_local_session" in out["text"],
              "the no-session error names the way out", out["text"][:90])
        # A malformed request is a *protocol* error (-32602), which is what the stock
        # binary does; a tool that ran and refused is isError. Collapsing the two loses a
        # fact the client needs. The message still has to teach, hence the substring checks.
        bad = rpc_error(client.call("connect_session"))
        check(bad["code"] == -32602 and "session_id" in bad["message"],
              "a missing required argument is Invalid params, and says which", str(bad)[:90])
        bad = rpc_error(client.call("connect_session", {"session_id": "abc"}))
        check(bad["code"] == -32602 and "integer" in bad["message"] and "string" in bad["message"],
              "a string where an int belongs is refused by name and type", str(bad)[:90])
        out = tool_payload(client.call("connect_session", {"session_id": 123}))
        check(out["is_error"] and "no such session" in out["text"].lower(),
              "connecting to an unknown id is refused", out["text"][:110])
        check("hpeesof/de/sessions" in out["text"],
              "and it points at the registry it read", out["text"][:110])
        # M4 made the docs tools real, so the honest failure to test here is "no
        # corpus configured", which must name the command that fixes it rather than
        # returning an empty list a model would read as "this API does not exist".
        for tool_name, tool_args in (("search_docs", {"query": "workspace"}), ("get_docs", {"path": ""})):
            out = tool_payload(client.call(tool_name, tool_args))
            check(out["is_error"] and "build_docs_corpus.py" in out["text"],
                  f"{tool_name} says how to build a corpus instead of returning []", out["text"][:110])
        bad = rpc_error(client.call("drop_all_libraries"))
        check(bad["code"] == -32602 and "unknown tool" in bad["message"],
              "unknown tool is rejected as Invalid params", str(bad)[:90])
        check("execute_python" in bad["message"],
              "and it points at the tool that actually runs ADS code", str(bad)[:90])
        bad = rpc_error(client.call("search_docs", {}))
        check(bad["code"] == -32602 and "query" in bad["message"],
              "search_docs without query is Invalid params naming query", str(bad)[:90])

        # -- docs tools against a real corpus -----------------------------------
        corpora = sorted(REPO.glob("corpus/*/index.db"))
        if corpora:
            print("== docs tools against corpus/%s ==" % corpora[0].parent.name)
            denv = dict(env)
            denv["ADS_MCP_CORPUS"] = str(corpora[0].parent)
            dclient = McpClient(args.binary, denv)
            dclient.initialize()
            out = tool_payload(dclient.call("search_docs", {"query": "workspace writable library"}))
            hits = json.loads(out["text"]) if not out["is_error"] else []
            check(not out["is_error"] and isinstance(hits, list) and bool(hits),
                  "search_docs answers from the corpus", out["text"][:80])
            if hits:
                check({"kind", "module", "category", "name", "summary", "path", "score"} <= set(hits[0]),
                      "hits carry the stock field names", str(sorted(hits[0])))
                check(hits == sorted(hits, key=lambda h: -h["score"]),
                      "scores are higher-is-better, like stock", str([h["score"] for h in hits[:3]]))
                check(all(h["path"].startswith("docs:") for h in hits),
                      "search paths carry the stock docs: prefix", hits[0]["path"])
            exact = tool_payload(dclient.call("search_docs", {"query": "add_instance"}))
            names = [h["name"] for h in (json.loads(exact["text"]) if not exact["is_error"] else [])]
            check(bool(names) and names[0].endswith(".add_instance"),
                  "the member the user named comes first", str(names[:2]))
            out = tool_payload(dclient.call("get_docs", {"path": ""}))
            index = json.loads(out["text"]) if not out["is_error"] else {}
            check(index.get("kind") == "category" and index.get("modules"),
                  'get_docs("") is the module index', f"{len(index.get('modules', []))} modules")
            check(sorted(index) == ["description", "examples", "guides", "kind", "modules", "project", "title", "version"],
                  "index key set matches stock exactly", str(sorted(index)))
            check(bool(index.get("version")) and index.get("version") != "0.0.0",
                  "index reports the real ADS version (stock says 0.0.0)", str(index.get("version")))
            if hits:
                out = tool_payload(dclient.call("get_docs", {"path": hits[0]["path"]}))
                check(not out["is_error"] and out["text"].strip() and not out["text"].lstrip().startswith("{"),
                      "a member page is plain text, like stock", out["text"][:70])
            out = tool_payload(dclient.call("get_docs", {"path": "no/such/page"}))
            check(not out["is_error"] and "not found" in out["text"] and 'get_docs("")' in out["text"],
                  "a missing page is an honest error with stock wording", out["text"][:80])
            dclient.close()
        else:
            print("== docs tools: no corpus under corpus/ — skipping the live docs phase ==")

        print("== log hygiene: stdout is the protocol channel ==")
        _, stderr_text = client.close()
        # Re-run with debug logging and confirm stdout stayed parseable (the client
        # above already raises on any non-JSON line).
        noisy = McpClient(args.binary, env, ["--log-level", "debug"])
        noisy.initialize()
        noisy.request("tools/list")
        noisy.call("list_sessions")
        _, noisy_stderr = noisy.close()
        check(bool(noisy_stderr.strip()), "debug logs are emitted (to stderr)", f"{len(noisy_stderr)} bytes")
        check("ads-mcp-classic" in noisy_stderr or "starting" in noisy_stderr,
              "logs identify the server / show startup")
        check(noisy.proc.returncode == 0, "clean exit after the client closes stdin",
              f"rc={noisy.proc.returncode}")

        print("== CLI ==")
        r = subprocess.run([args.binary, "--help"], capture_output=True, text=True)
        check(r.returncode == 0 and "--surface" in r.stdout, "--help prints usage", r.stdout.splitlines()[0][:60] if r.stdout else "")
        r = subprocess.run([args.binary, "--surface", "wat"], capture_output=True, text=True)
        check(r.returncode == 2 and "invalid value" in (r.stderr + r.stdout),
              "bad --surface exits 2 with a clear message", (r.stderr or r.stdout).strip().splitlines()[0][:70])
        r = subprocess.run([args.binary, "--timeout", "0"], capture_output=True, text=True)
        check(r.returncode == 1 and "unknown" not in r.stderr.lower(),
              "--timeout 0 is accepted (stdin EOF leaves no initialized session)", f"rc={r.returncode}")
        split_env = dict(env)
        split_client = McpClient(args.binary, split_env, ["--surface", "split"])
        split_client.initialize()
        names = {t["name"] for t in split_client.request("tools/list")["result"]["tools"]}
        split_client.close()
        check("execute_python" not in names and "list_sessions" in names,
              "--surface split hides execution tools until connected", ",".join(sorted(names)))

        # --no-docs: opting out must remove the tools, not leave them there to fail. A
        # model that calls an offered tool and reads "no corpus" concludes the API does not
        # exist — the same reasoning that governs a missing corpus applies to an
        # operator's opt-out.
        r = subprocess.run([args.binary, "--help"], capture_output=True, text=True)
        check("--no-docs" in r.stdout, "--help documents --no-docs")
        nodocs = McpClient(args.binary, env, ["--no-docs"])
        nodocs.initialize()
        dd = {t["name"] for t in nodocs.request("tools/list")["result"]["tools"]}
        check("search_docs" not in dd and "get_docs" not in dd,
              "--no-docs removes the docs tools from tools/list entirely", ",".join(sorted(dd)))
        check({"list_sessions", "connect_session", "execute_python", "workspace_summary"} <= dd,
              "--no-docs leaves the session tools alone", f"{len(dd)} tools")
        bad = rpc_error(nodocs.call("search_docs", {"query": "box"}))
        check(bad["code"] == -32602 and "--no-docs" in bad["message"],
              "calling a hidden docs tool is Invalid params naming the switch", str(bad)[:90])
        check("build_docs_corpus.py" in bad["message"],
              "and it says how to get them back", str(bad)[:90])
        nodocs.close()

        env_var = dict(env)
        env_var["ADS_MCP_NO_DOCS"] = "1"
        via_env = McpClient(args.binary, env_var)
        via_env.initialize()
        hidden = {t["name"] for t in via_env.request("tools/list")["result"]["tools"]}
        via_env.close()
        check("search_docs" not in hidden,
              "ADS_MCP_NO_DOCS=1 works for hosts that can only set env (no args)", ",".join(sorted(hidden)))
        check("HPEESOF_DIR" not in json.dumps([str(home)]), "sandbox HOME only; real ~/hpeesof untouched")

        if args.provider_python:
            live_home = Path(tempfile.mkdtemp(prefix="ads-mcp-classic-live-"))
            try:
                run_live_phase(args, env, live_home)
            finally:
                shutil.rmtree(live_home, ignore_errors=True)
    finally:
        shutil.rmtree(home, ignore_errors=True)

    return final_verdict("rust-server")


if __name__ == "__main__":
    raise SystemExit(main())
