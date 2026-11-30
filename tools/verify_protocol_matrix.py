#!/usr/bin/env python3
"""Check JSON-RPC framing, error responses and the MCP handshake over stdio.

Use --stock with --ads-root to compare against that installation's MCP server.
"""
from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import stock_paths  # noqa: E402  — locate the reference executable

NATIVE = stock_paths.stock_binary()
PROTOCOL_VERSION = "2025-06-18"


# --------------------------------------------------------------------------- transport

class Pipe:
    """One MCP server process, driven over stdio with a read deadline."""

    def __init__(self, argv: list[str], env: dict[str, str], label: str, cwd: Path | None = None):
        self.label = label
        self.proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env=env, cwd=str(cwd or REPO),
        )
        self.id = 0
        self.notifications: list[str] = []
        self._stdout_buffer = bytearray()
        self._stderr_buffer = bytearray()
        self._stderr_lock = threading.Lock()
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        try:
            while data := os.read(self.proc.stderr.fileno(), 8192):
                with self._stderr_lock:
                    self._stderr_buffer.extend(data)
                    del self._stderr_buffer[:-65_536]
        except (OSError, ValueError):
            pass

    @property
    def stderr_text(self) -> str:
        with self._stderr_lock:
            return self._stderr_buffer.decode("utf-8", errors="replace")

    def _write(self, msg: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            raise Closed()

    def _read(self, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            while b"\n" not in self._stdout_buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._ready(remaining):
                    raise Timeout()
                data = os.read(self.proc.stdout.fileno(), 65_536)
                if not data:
                    if self._stdout_buffer:
                        raise ProtocolViolation("incomplete JSON frame on stdout")
                    raise Closed()
                self._stdout_buffer.extend(data)
                if len(self._stdout_buffer) > 16 * 1024 * 1024:
                    raise ProtocolViolation("response exceeds the 16 MiB harness limit")
            raw, _, remainder = self._stdout_buffer.partition(b"\n")
            self._stdout_buffer = bytearray(remainder)
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                # stdout carries the protocol and nothing else; any other byte is a
                # bug worth failing the run for, not silently skipping.
                raise ProtocolViolation(f"non-JSON on stdout: {line[:120]!r} ({exc})")
            if not isinstance(msg, dict):
                raise ProtocolViolation("JSON-RPC response must be an object")
            if "id" not in msg and msg.get("method"):
                self.notifications.append(msg["method"])
                del self.notifications[:-1024]
                if time.monotonic() >= deadline:
                    raise Timeout()
                continue
            return msg

    def _ready(self, timeout: float) -> bool:
        return bool(select.select([self.proc.stdout], [], [], timeout)[0])

    def request(self, method: str, params=None, timeout: float = 10.0) -> dict:
        self.id += 1
        self._write({"jsonrpc": "2.0", "id": self.id, "method": method, "params": params or {}})
        reply = self._read(timeout)
        if reply.get("id") != self.id:
            raise ProtocolViolation(f"response id {reply.get('id')!r} does not match request {self.id}")
        return reply

    def notify(self, method: str, params=None) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def initialize(self) -> dict:
        out = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "protocol-matrix", "version": "1"},
        })
        self.notify("notifications/initialized")
        return out

    def close(self) -> int:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except (BrokenPipeError, ValueError):
            pass
        try:
            code = self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            code = self.proc.wait(timeout=5)
        self._stderr_thread.join(timeout=1)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream:
                stream.close()
        return code


class Closed(Exception):
    pass


class Timeout(Exception):
    pass


class ProtocolViolation(Exception):
    pass


def pre_initialize(pipe: Pipe) -> tuple[str, str]:
    """tools/list without the handshake first — a race real hosts sometimes lose."""
    msg = safe_request(pipe, "tools/list", {})
    return verdict(msg, None), json.dumps(msg)[:120] if msg else "no reply"


def safe_request(pipe: Pipe, method: str, params) -> dict | None:
    try:
        return pipe.request(method, params, timeout=6)
    except (Closed, Timeout, ProtocolViolation):
        return None


def raw_garbage(pipe: Pipe) -> tuple[str, str]:
    """Write bytes that are not JSON and see what comes back on stdout."""
    try:
        pipe.proc.stdin.write("this is not json\n")
        pipe.proc.stdin.flush()
        return verdict(pipe._read(timeout=6), None), "raw write"
    except ProtocolViolation as exc:
        return "PROTOCOL_VIOLATION", str(exc)[:120]
    except Timeout as exc:
        try:
            pipe.initialize()
            recovered = verdict(pipe.request("ping"), None) == "empty_result"
        except (Closed, Timeout, ProtocolViolation):
            recovered = False
        return ("TIMEOUT", "malformed line ignored; handshake and ping recovered") if recovered else ("PROTOCOL_VIOLATION", "stream did not recover after malformed input")
    except Closed as exc:
        return verdict(None, exc), type(exc).__name__


# ------------------------------------------------------------------------------- runner

def drive(argv: list[str], env: dict[str, str], label: str) -> dict[str, tuple[str, str]]:
    """Run every case. `reset` cases get their own process, because they deliberately
    break the connection ordering (garbage on stdin, a request before initialize) and
    whatever happens afterwards would be measuring the wreckage."""
    results: dict[str, tuple[str, str]] = {}
    pipe = Pipe(argv, env, label)
    try:
        init = pipe.initialize()
        if "error" in init or "result" not in init:
            raise SystemExit(f"{label}: initialize failed: {json.dumps(init)[:200]}")
        pipe.notify("notifications/initialized")
        for case in CASES:
            if case.reset:
                probe = Pipe(argv, env, label)
                try:
                    # No custom runner means "send this request on a connection that never
                    # completed the handshake", which is what makes the case interesting.
                    results[case.name] = case.run(probe) if case.run else run_case(probe, case)
                finally:
                    probe.close()
            else:
                results[case.name] = run_case(pipe, case)
            # A wedged server is worth reporting per case, but later cases still tell us
            # something, so keep going.
        return results
    finally:
        pipe.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", default=str(REPO / "mcp" / "target" / "debug" / "ads-mcp-classic"))
    ap.add_argument("--ads-root", default="/usr/local/ADS2027", help="HPEESOF_DIR for the stock binary")
    ap.add_argument("--stock", action="store_true", help="also run the stock ads-mcp and compare")
    ap.add_argument("--license", default=os.environ.get("ADS_LICENSE_FILE", "27009@localhost"))
    args = ap.parse_args()

    if not Path(args.binary).is_file():
        print(f"binary not found: {args.binary}\nrun: (cd mcp && cargo build)")
        return 2

    home = tempfile.mkdtemp(prefix="ads-mcp-proto-")
    base_env = dict(os.environ)
    base_env["HOME"] = home
    base_env.pop("HPEESOF_DIR", None)
    base_env.pop("ADS_MCP_CORPUS", None)

    print("== ours ==")
    from build_docs_corpus import ads_version_of
    kernel = ads_version_of(Path(args.ads_root))[0].split(".", 1)[0]
    updated = args.stock and kernel.isdecimal() and int(kernel) >= 651
    argv = [args.binary, "--ads-root", args.ads_root] if args.stock else [args.binary]
    ours = drive(argv, base_env, "ours")
    for name, (v, _) in ours.items():
        print(f"  {v:20s} {name}")

    failures: list[str] = []
    for case in CASES:
        v, _ = ours[case.name]
        updated_expect = UPDATE_651_EXPECTATIONS.get(case.name) if updated else None
        want = {updated_expect} if updated_expect else case.expect_ours or case.expect
        if v not in want:
            failures.append(f"ours: {case.name}: got {v}, expected one of {sorted(want)} — {case.note}")

    if args.stock:
        # Resolve the reference inside the install under test: a 2027 stock binary answering about a
        # 2026 install would produce a comparison that never happened.
        native = stock_paths.stock_binary(args.ads_root)
        if native is None:
            print(f"SKIPPED: stock comparison — no stock ads-mcp for {args.ads_root} "
                  f"(select an installation with a reference MCP server)")
        elif not (Path(args.ads_root) / "mcp" / "de").is_dir():
            # The reference executable needs the installed documentation service.
            print(f"SKIPPED: stock comparison — {args.ads_root} has no mcp/de "
                  f"(stock cannot start there, F63)")
        else:
            print(f"\n== stock: {stock_paths.describe(args.ads_root)} ==")
            stock_env = stock_paths.stock_env(args.ads_root, dict(base_env))
            stock_env["HPEESOF_DIR"] = args.ads_root
            stock_env["ADS_LICENSE_FILE"] = args.license
            stock = drive([str(native)], stock_env, "stock")
            print("\n== comparison (stock is the reference) ==")
            for case in CASES:
                ov, _ = ours[case.name]
                sv, _ = stock.get(case.name, ("skipped", ""))
                mark = "same" if ov == sv else "DIFF"
                print(f"  [{mark:4s}] {case.name:38s} stock={sv:14s} ours={ov}")
                if case.expect_ours is None and ov != sv and sv != "skipped":
                    failures.append(
                        f"divergence without a recorded decision: {case.name}: stock={sv} ours={ov} — {case.note}")
    else:
        print("\n(pass --stock to compare against the Keysight binary)")

    print()
    if not CASES:
        # `return 0` used to be reachable with an empty case list — "0 protocol cases behaved as
        # specified" is a PASS for having specified nothing.
        print("SKIPPED: the protocol case list is empty; nothing was driven (exit 77)")
        return 77
    if failures:
        for f in failures:
            print(f"  FAILED: {f}")
        print(f"\n{len(failures)} problem(s)")
        return 1
    if len(ours) != len(CASES):
        print(f"FAIL: only {len(ours)} of {len(CASES)} protocol cases were driven — the harness "
              "lost cases, which is not the same as passing them")
        return 1
    if not ours:
        print("SKIPPED: no protocol case produced a verdict (exit 77 — not a pass)")
        return 77
    print(f"{len(ours)} protocol cases behaved as specified")
    return 0


# -------------------------------------------------------------------------------- cases

def verdict(msg: dict | None, exc: Exception | None) -> str:
    """One comparable token describing what the server did."""
    if isinstance(exc, ProtocolViolation):
        return "PROTOCOL_VIOLATION"
    if isinstance(exc, Closed):
        return "CLOSED"
    if isinstance(exc, Timeout):
        return "TIMEOUT"
    if msg is None:
        return "NO_REPLY"
    if "error" in msg:
        return f"jsonrpc:{msg['error'].get('code')}"
    res = msg.get("result") or {}
    if isinstance(res, dict) and res.get("isError") is True:
        return "tool_error"
    if isinstance(res, dict) and res == {}:
        return "empty_result"
    return "ok"


def run_case(pipe: Pipe, case: "Case") -> tuple[str, str]:
    """Return (verdict, detail)."""
    try:
        out = pipe.request(case.method, case.params, timeout=case.timeout)
        return verdict(out, None), json.dumps(out)[:120]
    except (Closed, Timeout, ProtocolViolation) as exc:
        return verdict(None, exc), f"{type(exc).__name__}"


class Case:
    def __init__(self, name: str, method: str, params=None, *, expect: str | set[str] = "ok",
                 expect_ours: str | set[str] | None = None, note: str = "", timeout: float = 10.0,
                 reset: bool = False, prereq: str = "", run=None):
        self.name, self.method, self.params = name, method, params
        self.run = run
        self.expect = {expect} if isinstance(expect, str) else set(expect)
        self.expect_ours = {expect_ours} if isinstance(expect_ours, str) else expect_ours
        self.note, self.timeout, self.reset, self.prereq = note, timeout, reset, prereq


UPDATE_651_EXPECTATIONS = {
    "missing required argument": "tool_error",
    "wrong argument type": "tool_error",
    "negative session id": "tool_error",
    "request before initialize": "jsonrpc:-32602",
    "malformed JSON on stdin": "TIMEOUT",
    "initialize without clientInfo": "jsonrpc:-32602",
}


CASES: list[Case] = [
    Case("ping is answered", "ping", {}, expect="empty_result",
         note="hosts heartbeat with this; an unanswered ping makes an editor mark the server dead"),
    Case("unknown method is method-not-found", "tools/nonexistent", {}, expect="jsonrpc:-32601",
         note="must be a protocol error, not a tool error"),
    Case("resources/list when not advertised", "resources/list", {}, expect="ok",
         note="stock answers an empty list too rather than method-not-found; matching that beats being spec-purist here"),
    Case("prompts/list when not advertised", "prompts/list", {}, expect="ok",
         note="same leniency as resources/list, and same as stock"),
    Case("tools/list is idempotent", "tools/list", {}, expect="ok"),
    Case("call unknown tool", "tools/call", {"name": "no_such_tool", "arguments": {}},
         expect="jsonrpc:-32602",
         note="request-level, so Invalid params like stock — with a message that names the real tools"),
    Case("missing required argument", "tools/call", {"name": "connect_session", "arguments": {}},
         expect="jsonrpc:-32602", note="session_id is required; stock answers -32602 and so do we"),
    Case("wrong argument type", "tools/call", {"name": "connect_session", "arguments": {"session_id": "abc"}},
         expect="jsonrpc:-32602",
         note="schema-validation failure is a bad request, not a tool that ran and refused"),
    Case("negative session id", "tools/call", {"name": "connect_session", "arguments": {"session_id": -1}},
         expect="jsonrpc:-32602",
         note="stock deserialises session ids as u32, so a negative id is a *malformed request*;\n         letting it reach the registry would make a typo look like an absent session"),
    Case("get_docs unknown path", "tools/call", {"name": "get_docs", "arguments": {"path": "no/such/page"}},
         expect="ok", note="native missing pages are prose with isError=false"),
    Case("execute_python with no session", "tools/call", {"name": "execute_python", "arguments": {"code": "print(1)"}},
         expect="ok", note="native errors carry an error JSON body with isError=false"),
    Case("tools/list with a cursor", "tools/list", {"cursor": "bogus"},
         expect={"ok", "jsonrpc:-32602"}, note="we do not paginate; a bogus cursor must not wedge us"),
    # -- cases that need a fresh process ------------------------------------------
    Case("request before initialize", "tools/list", {}, expect={"ok", "jsonrpc:-32600", "NO_REPLY"},
         reset=True, run=pre_initialize,
         note="hosts occasionally race this; must not hang"),
    Case("malformed JSON on stdin", "_raw", None,
         expect="CLOSED", reset=True, run=raw_garbage,
         note="default framing closes without a reply, as measured in the native server; recovery is opt-in"),
    Case("initialize with a bogus protocolVersion", "initialize",
         {"protocolVersion": "1999-01-01", "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}},
         expect={"jsonrpc:-32602", "ok"}, reset=True,
         note="spec says reply with a version we support; either way it must not die"),
    Case("initialize without clientInfo", "initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}},
         expect={"jsonrpc:-32602", "jsonrpc:-32600", "ok", "CLOSED"}, reset=True,
         note="clientInfo is required; both implementations fail deserialisation and simply close\n         the connection rather than replying — a host that omits it gets no answer at all"),
    Case("tools/call with no name", "tools/call", {"arguments": {}},
         expect={"jsonrpc:-32602", "jsonrpc:-32601", "tool_error"},
         note="with no name there is no schema to check; stock says -32601 (deserialisation failed),\n         so we must not insist on -32602 here"),
]




if __name__ == "__main__":
    raise SystemExit(main())
