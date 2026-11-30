#!/usr/bin/env python3
"""Check whether cancelled requests reply and whether the session remains usable.

Use --stock with --ads-root to compare against that installation's MCP server.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
from build_docs_corpus import ads_version_of
from setup_runtime import bundled_python
import stock_paths  # noqa: E402  — locate the reference executable

NATIVE = stock_paths.stock_binary()

from verify_protocol_matrix import Closed, Pipe, ProtocolViolation, Timeout  # noqa: E402

# A loop rather than a bare sleep(), so the probe also proves the REPL kept its globals:
# the follow-up call reads `_DEADLINE` back, which only works on a persistent interpreter.
SLEEP_CODE = (
    "import time\n"
    "_CANCEL_PROBE_DONE = False\n"
    "_DEADLINE = time.time() + {secs}\n"
    "while time.time() < _DEADLINE:\n"
    "    time.sleep(0.05)\n"
    "_CANCEL_PROBE_DONE = True\n"
    "print('awake')\n"
)


# The only verdicts that mean "the probe completed and the server behaved".
OK_VERDICTS = ("ignored", "honoured", "suppressed")
# The verdicts that mean "the server or its channel died" — always fatal.
FATAL_VERDICTS = ("closed", "desync")


def expected_verdict(ads_root: Path) -> str:
    kernel = ads_version_of(ads_root)[0].split(".", 1)[0]
    return "suppressed" if kernel.isdecimal() and int(kernel) >= 651 else "ignored"


def evaluate(results: dict[str, dict], expect: str) -> list[str]:
    """Every way the recorded verdicts break the contract, as a pure function.

    Anything that is neither OK nor fatal — `error`, a missing key, a typo from a future probe —
    is fatal. Both of those branches used to be ignored entirely, so a probe that failed for "some
    other reason" fell through to `return 0` and the cheerful "invariants held". This function is
    what `tests/test_verify_cancellation.py` attacks.
    """
    broken: list[str] = []
    for name, res in results.items():
        verdict = str(res.get("verdict") or "missing")
        detail = str(res.get("detail", ""))[:120]
        if verdict in FATAL_VERDICTS:
            broken.append(f"{name}: {verdict} — {detail}")
        elif verdict not in OK_VERDICTS:
            broken.append(f"{name}: verdict {verdict!r} is not a completed outcome "
                          f"{OK_VERDICTS} and not a fatal one {FATAL_VERDICTS}: the probe never "
                          f"measured anything — {detail}")
        elif verdict != expect:
            broken.append(f"{name} verdict {verdict!r} != expected {expect!r}")
    if "stock" in results and "ours" in results \
            and results["ours"].get("verdict") != results["stock"].get("verdict") \
            and results["ours"].get("verdict") in OK_VERDICTS \
            and results["stock"].get("verdict") in OK_VERDICTS:
        broken.append(
            f"undocumented divergence from stock: ours={results['ours']['verdict']} "
            f"stock={results['stock']['verdict']}")
    return broken


def reply_text(msg: dict) -> str:
    result = msg.get("result") or {}
    content = result.get("content") or []
    return "".join(c.get("text", "") for c in content if c.get("type") == "text")


def probe(pipe: Pipe, session: int, seconds: float, after: float, label: str,
          *, reply_grace: float = 45) -> dict:
    init = pipe.initialize()
    if "result" not in init:
        return {"verdict": "closed", "detail": json.dumps(init)[:120]}

    conn = pipe.request("tools/call", {"name": "connect_session", "arguments": {"session_id": session}},
                        timeout=90)
    if "error" in conn or (conn.get("result") or {}).get("isError"):
        return {"verdict": "error", "detail": "connect_session failed: " + (reply_text(conn) or json.dumps(conn))[:120]}

    pipe.id += 1
    rid = pipe.id
    t0 = time.monotonic()
    pipe._write({"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {
        "name": "execute_python", "arguments": {"code": SLEEP_CODE.format(secs=seconds)}}})

    time.sleep(after)
    pipe.notify("notifications/cancelled", {"requestId": rid, "reason": "user pressed stop"})
    t_cancel = time.monotonic() - t0

    detail, verdict, elapsed = "", "", 0.0
    try:
        msg = pipe._read(timeout=seconds + reply_grace)
        if msg.get("id") != rid:
            raise ProtocolViolation(f"unexpected cancellation reply ID {msg.get('id')!r}")
        elapsed = time.monotonic() - t0
        detail = (reply_text(msg) or json.dumps(msg.get("error", msg)))[:110]
        verdict = "honoured" if elapsed < t_cancel + 1.0 else "ignored"
    except Closed:
        return {"verdict": "closed", "detail": "connection dropped after cancel"}
    except Timeout:
        verdict = "suppressed"
        detail = f"no reply within {seconds + reply_grace:g}s after cancel"
        elapsed = time.monotonic() - t0
    except ProtocolViolation as exc:
        return {"verdict": "closed", "detail": str(exc)[:120]}

    # The invariant that actually matters: whatever we decided about the cancelled call,
    # the session must still be usable and the worker channel must still be in step.
    try:
        follow = pipe.request("tools/call", {"name": "execute_python",
                              "arguments": {"code": "print(40 + 2, _CANCEL_PROBE_DONE)"}}, timeout=15)
    except (Closed, Timeout, ProtocolViolation) as exc:
        return {"verdict": "desync", "detail": f"{detail} | follow-up: {type(exc).__name__}"}
    text = reply_text(follow)
    if "error" in follow or (follow.get("result") or {}).get("isError") or "42 True" not in text:
        verdict = "desync"
        detail += f" | follow-up broken: {text[:80]!r}"
    return {"verdict": verdict, "elapsed": elapsed, "cancel_at": t_cancel, "detail": detail}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", type=int, required=True, help="pid of a live ADS GUI session")
    ap.add_argument("--seconds", type=float, default=6.0, help="how long the code runs")
    ap.add_argument("--after", type=float, default=1.5, help="when to send notifications/cancelled")
    ap.add_argument("--binary", default=str(REPO / "mcp" / "target" / "debug" / "ads-mcp-classic"))
    ap.add_argument("--python", help="matching interpreter with rpyc; defaults to the selected ADS Python")
    ap.add_argument("--home", default="/tmp/ads-mcp-scratch-home-2027", help="HOME holding the session registry")
    ap.add_argument("--ads-root", default="/usr/local/ADS2027")
    ap.add_argument("--stock", action="store_true", help="also probe the Keysight binary")
    ap.add_argument("--license", default=os.environ.get("ADS_LICENSE_FILE", "27009@localhost"))
    ap.add_argument("--expect", choices=OK_VERDICTS, help="override the selected ADS build's expected verdict")
    args = ap.parse_args()

    base = dict(os.environ)
    base["HOME"] = args.home
    if not (Path(args.home) / "hpeesof" / "de" / "sessions").is_dir():
        # A live GUI session is a genuine precondition. Say it in a machine-readable way and leave
        # with the dedicated SKIP code, so a green matrix can never be resting on this branch.
        print(f"SKIPPED: no session registry under HOME={args.home}; start a GUI with "
              f"tools/ads_headless.sh start --home ... (exit 77, nothing was measured)")
        return 77

    results: dict[str, dict] = {}
    print("== ours ==")
    ours_env = dict(base)
    root = Path(args.ads_root).expanduser().resolve()
    ours_env["ADS_MCP_PYTHON"] = args.python or str(bundled_python(root))
    pipe = Pipe([args.binary, "--ads-root", str(root)], ours_env, "ours")
    try:
        results["ours"] = probe(pipe, args.session, args.seconds, args.after, "ours")
    finally:
        pipe.close()
    print(f"  {json.dumps(results['ours'])}")

    if args.stock:
        native = stock_paths.stock_binary(args.ads_root)
        if native is None:
            print(f"\n== stock: skipped, no stock ads-mcp for {args.ads_root} "
                  f"(select an installation with a reference MCP server) ==")
        elif not (Path(args.ads_root) / "mcp" / "de").is_dir():
            print(f"\n== stock: skipped, {args.ads_root} has no mcp/de ==")
        else:
            print(f"\n== stock: {stock_paths.describe(args.ads_root)} ==")
            stock_env = stock_paths.stock_env(args.ads_root, dict(base))
            stock_env["HPEESOF_DIR"] = args.ads_root
            stock_env["ADS_LICENSE_FILE"] = args.license
            pipe = Pipe([str(native)], stock_env, "stock")
            try:
                results["stock"] = probe(pipe, args.session, args.seconds, args.after, "stock")
            finally:
                pipe.close()
            print(f"  {json.dumps(results['stock'])}")

    # Verify completion and the follow-up REPL separately from the reply policy.
    if not results:
        # No probe, no measurement, no verdict — that is a SKIP with its own exit code, never a 0.
        print("SKIPPED: no binary was probed, so nothing about cancellation was measured")
        return 77
    broken = evaluate(results, args.expect or expected_verdict(root))

    print()
    if broken:
        print(f"FAIL: server(s) broke their session or channel after a cancel: {broken}")
        return 1
    for k, v in results.items():
        if "elapsed" in v:
            print(f"{k}: cancelled at {v['cancel_at']:.1f}s, observed at {v['elapsed']:.1f}s -> {v['verdict']}")
    print("invariants held: server alive, session usable after the cancelled call")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
