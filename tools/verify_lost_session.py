#!/usr/bin/env python3
"""Session-loss parity: what happens when the ADS GUI disappears mid-session?

`tools/verify_rust_server.py` proves our server reverts to idle when the link dies, using a
scripted worker. That is necessary but not sufficient: it asserts *our* idea of correct
behaviour. This gate drives the **same** scenario against Keysight's binary and compares the
observable behaviour, so a divergence is either matched or recorded rather than assumed.

Scenario (a controlled TLS-PSK provider with the selected ADS SDK preloaded; this tests link
lifecycle without driving a GUI or a user project):

  connect → prove the link works → SIGKILL the provider →
    execute_python        (must fail, must not hang, must not claim a session)
    workspace_summary     (must report no session: this is how we read the state)
    list_sessions         (the dead record must be skipped)
  restart the provider → connect again → prove the link works
    (the point: a broken worker has to be *replaced*, or the tool is bricked until restart)

Usage:
    python3 tools/verify_lost_session.py                       # ours only
    python3 tools/verify_lost_session.py --stock               # and Keysight's, side by side
    python3 tools/verify_lost_session.py --stock --ads-root /usr/local/ADS2027
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

from verify_protocol_matrix import Pipe  # noqa: E402
import stock_paths  # noqa: E402

STOCK = stock_paths.stock_binary()
PROVIDER = REPO / "tools" / "start_provider_from_compat.py"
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
    RESULTS.append((bool(ok), label if not detail else f"{label}  ({detail})"))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f"  ({detail[:110]})" if detail else ""))
    return bool(ok)


class Provider:
    """A controlled provider loading the selected real SDK, with a kill switch."""

    def __init__(self, python: str, home: Path, base_env: dict[str, str]) -> None:
        self.python, self.home = python, home
        self.base_env = base_env
        self.proc: subprocess.Popen | None = None

    def start(self) -> dict:
        from setup_runtime import ads_environment
        env = dict(self.base_env)
        runtime = ads_environment(Path(env["HPEESOF_DIR"]), self.home)
        for key in ("HOME", "HPEESOF_DIR", "LD_LIBRARY_PATH", "PATH", "QT_QPA_PLATFORM"):
            env[key] = runtime[key]
        env["HOME"] = str(self.home)
        self.proc = subprocess.Popen(
            [self.python, str(PROVIDER)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env=env, cwd=str(self.home),
        )
        sess = self.home / "hpeesof" / "de" / "sessions"
        want = self.proc.pid
        for _ in range(120):
            # Wait for *this* provider's record: a previous provider in the same HOME left
            # its own file behind, and "any record" is satisfied immediately by that dead
            # one — which makes the reconnect step connect to a dead pid and fail for the
            # wrong reason. The pid field is the only reliable identity.
            for record in (sess.glob("*.json") if sess.is_dir() else []):
                try:
                    data = json.loads(record.read_text())
                except json.JSONDecodeError:
                    continue
                if int(data.get("pid", -1)) == want:
                    return data
            if self.proc.poll() is not None:
                out = (self.proc.stdout.read() if self.proc.stdout else "") or ""
                raise RuntimeError(f"provider died at startup: {out[-400:]}")
            time.sleep(0.5)
        raise RuntimeError("provider never published a session record")

    def kill(self) -> None:
        assert self.proc is not None
        self.proc.kill()
        self.proc.wait(timeout=15)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


def call(pipe: Pipe, tool: str, args: dict | None = None) -> dict:
    res = pipe.request("tools/call", {"name": tool, "arguments": args or {}}, timeout=60)
    if "error" in res:
        return {"level": "rpc", "code": res["error"]["code"], "text": res["error"]["message"]}
    body = res.get("result") or {}
    return {
        "level": "tool",
        "isError": bool(body.get("isError")),
        "text": "".join(c.get("text", "") for c in body.get("content", [])),
    }


def run_scenario(binary: str, env_base: dict[str, str], python: str, label: str) -> dict:
    """One full life-and-death cycle. Returns observed facts for comparison."""
    print(f"== {label} ==")
    home = Path(tempfile.mkdtemp(prefix=f"lost-{label}-"))
    provider = Provider(python, home, env_base)
    facts: dict[str, object] = {}
    pipe: Pipe | None = None
    try:
        record = provider.start()
        pid = int(record["pid"])
        pipe = Pipe([binary], {**env_base, "HOME": str(home)}, f"lost-{label}")
        pipe.initialize()

        out = call(pipe, "connect_session", {"session_id": pid})
        check(out["level"] == "tool" and not out.get("isError"),
              f"{label}: connected to the fake provider", out["text"][:90].replace("\n", " "))
        facts["connected"] = out["level"] == "tool" and not out.get("isError")

        out = call(pipe, "execute_python", {"code": "print(1+1)"})
        worked = out["level"] == "tool" and "2" in out["text"]
        check(worked, f"{label}: the link really worked before the crash", out["text"][:90].replace("\n", " "))

        # --- the GUI disappears -------------------------------------------------
        provider.kill()
        time.sleep(0.5)
        t0 = time.monotonic()
        out = call(pipe, "execute_python", {"code": "print(2+2)"})
        elapsed = time.monotonic() - t0
        facts["after_loss"] = out
        # The invariant both must hold: a *response* describing the failure, never a hang,
        # never an RPC-level error, never a fabricated successful stdout.
        # `print(2+2)` must not come back as if it ran. Stock signals failure inside the
        # payload ("success": false) while we signal it with isError; either is acceptable,
        # a fabricated "4" is not.
        body: dict = {}
        try:
            body = json.loads(out["text"])
        except (json.JSONDecodeError, TypeError):
            pass
        invented = "4" in (body.get("stdout") or "") or (
            body == {} and out["level"] == "tool" and not out.get("isError") and out["text"].strip() == "4"
        )
        reported_failure = bool(body) and body.get("success") is not True or out.get("isError") is True
        check(out["level"] == "tool" and not invented and reported_failure,
              f"{label}: the lost call reports failure instead of inventing output",
              f"{out['level']} isError={out.get('isError')} success={body.get('success', '?')}")
        check(elapsed < 55, f"{label}: it answered instead of hanging", f"{elapsed:.1f}s")
        if label == "ours":
            check(out.get("isError") is not True and "error" in body,
                  "ours: native-compatible error envelope retains the failure payload", out["text"][:80])
            check(body.get("success") is False and body.get("mode") == "remote",
                  "ours: the failure preserves the native worker envelope", out["text"][:90].replace("\n", " "))
        print(f"     wording: {out['text'][:180].replace(chr(10), ' ')}")

        out = call(pipe, "workspace_summary")
        facts["summary_after_loss"] = out
        # Real invariant: it must not hand back a stale workspace summary as if nothing
        # happened. Reverting to idle (ours) and reporting the closed stream (stock) both
        # qualify; returning workspace_path would not.
        stale = "workspace_path" in out["text"]
        check(not stale,
              f"{label}: no stale workspace summary after the loss",
              out["text"][:90].replace("\n", " "))
        if label == "ours":
            check("no active session" in out["text"].lower(),
                  "ours: state really reverted to idle (stock leaves `active` pointing at the dead session)",
                  out["text"][:80].replace("\n", " "))

        out = call(pipe, "list_sessions")
        listed = None
        try:
            listed = json.loads(out["text"])
        except (json.JSONDecodeError, TypeError):
            pass
        check(listed is not None and not listed.get("sessions"),
              f"{label}: the dead record is skipped", out["text"][:90].replace("\n", " "))
        reasons = " | ".join(str(s.get("reason", "")) for s in (listed or {}).get("skipped", []))
        facts["skip_reason"] = reasons

        # --- recovery: this is what a stuck server looks like if it keeps a broken worker
        provider = Provider(python, home, env_base)
        record2 = provider.start()
        pid2 = int(record2["pid"])
        out = call(pipe, "connect_session", {"session_id": pid2})
        reconnected = out["level"] == "tool" and not out.get("isError")
        check(reconnected, f"{label}: reconnects after the loss", out["text"][:100].replace("\n", " "))
        facts["reconnected"] = reconnected
        if reconnected:
            out = call(pipe, "execute_python", {"code": "print(3+3)"})
            check("6" in out["text"], f"{label}: the new worker really executes",
                  out["text"][:90].replace("\n", " "))
    finally:
        if pipe is not None:
            pipe.close()
        provider.stop()
    return facts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--binary", default=str(REPO / "mcp" / "target" / "debug" / "ads-mcp-classic"))
    ap.add_argument("--stock", action="store_true")
    ap.add_argument("--ads-root", default="/usr/local/ADS2027")
    ap.add_argument("--license", default="27009@localhost")
    ap.add_argument("--provider-python", default=None,
                    help="interpreter with rpyc; defaults to <ads-root>/tools/python/bin/python3")
    args = ap.parse_args()

    python = args.provider_python or str(Path(args.ads_root) / "tools" / "python" / "bin" / "python3")
    if not Path(python).is_file():
        print(f"SKIPPED: no ADS python at {python} (the provider needs rpyc); nothing was "
              f"verified (exit 77 — a run that executed no assertion is not a pass)")
        return 77
    if not Path(args.binary).is_file():
        print(f"binary not found: {args.binary}\nrun: (cd mcp && cargo build)")
        return 1

    base = dict(os.environ)
    for key in ("ADS_MCP_CORPUS", "ADS_MCP_PYTHON", "ADS_MCP_NO_DOCS", "HPEESOF_DIR"):
        base.pop(key, None)
    # The worker needs rpyc, which exists only in ADS's own interpreter. Without this
    # the scenario dies at connect_session and every later check fails for the wrong reason.
    base["ADS_MCP_PYTHON"] = python
    base["HPEESOF_DIR"] = args.ads_root
    base["ADS_LICENSE_FILE"] = args.license

    ours = run_scenario(args.binary, base, python, "ours")

    if args.stock:
        stock_bin = stock_paths.stock_binary(args.ads_root)
        if stock_bin is None:
            print(f"SKIPPED: stock comparison — no stock ads-mcp for {args.ads_root} "
                  "(select an installation with a reference MCP server)")
        else:
            se = stock_paths.stock_env(args.ads_root, dict(base))
            se["HPEESOF_DIR"] = args.ads_root
            se["ADS_LICENSE_FILE"] = args.license
            stock = run_scenario(str(stock_bin), se, python, "stock")
            print("== comparison ==")
            # Behaviour, not wording: both must come back from the dead.
            for key in ("connected", "reconnected"):
                check(ours.get(key) == stock.get(key), f"ours and stock agree on {key}",
                      f"ours={ours.get(key)} stock={stock.get(key)}")
            check(ours["after_loss"].get("isError") is stock["after_loss"].get("isError"),
                  "loss uses the same MCP error marker as stock",
                  f"ours={ours['after_loss'].get('isError')} stock={stock['after_loss'].get('isError')}")
    else:
        print("\n(pass --stock to compare against Keysight's binary)")

    return final_verdict("session-loss")


if __name__ == "__main__":
    sys.exit(main())
