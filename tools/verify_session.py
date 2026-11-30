#!/usr/bin/env python3
"""End-to-end acceptance check for the ADS MCP session provider.

Drives an MCP front-end (the stock 2027 ads-mcp by default) against whatever
session is currently registered, and prints a PASS/FAIL checklist.

The whole thing runs read-only against the ADS install; the only files touched
are the session registry under ``<home>/hpeesof/de/sessions`` (owned by the
provider itself).

Usage:
    tools/verify_session.py --home /tmp/ads-mcp-scratch-home --expect-pid 867544
    tools/verify_session.py --home /tmp/ads-mcp-scratch-home   # only when exactly one record

Session selection is deliberately paranoid.  With --expect-pid the record is chosen
BY PID and a missing match aborts before anything is driven; without it, more than one record
under --home aborts with the candidate list.  This harness calls de.open_workspace(force=True)
and runs cancellable long jobs in whatever session it picks, so "take recs[0]" once meant a
sandbox gate could drive the operator's own GUI ADS.
    tools/verify_session.py --server /path/to/ADS/bin/ads-mcp --ads /usr/local/ADS2027
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import stock_paths  # noqa: E402  — locates Keysight's own ads-mcp in the install tree
ADS27_DEFAULT = "/usr/local/ADS2027"


class Check:
    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str]] = []

    def add(self, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append((name, bool(ok), detail if detail != "" else ("ok" if ok else "FAILED")))
        return bool(ok)

    def report(self) -> int:
        width = max((len(n) for n, _, _ in self.rows), default=10)
        bad = 0
        for name, ok, detail in self.rows:
            print(f"  [{'PASS' if ok else 'FAIL'}] {name:<{width}}  {detail}")
            bad += 0 if ok else 1
        print(f"\n  {len(self.rows) - bad}/{len(self.rows)} checks passed")
        return 1 if bad else 0


def read_records(home: Path) -> list[dict]:
    d = home / "hpeesof" / "de" / "sessions"
    out = []
    if d.is_dir():
        for f in sorted(d.glob("*.json")):
            try:
                rec = json.loads(f.read_text())
                rec["_file"] = str(f)
                out.append(rec)
            except (OSError, json.JSONDecodeError):
                pass
    return out


def _pid_of(rec: dict) -> int | None:
    try:
        return int(rec.get("pid"))
    except (TypeError, ValueError):
        return None


def _describe(rec: dict) -> str:
    """One line per candidate, so a human can decide which session was meant."""
    pid = _pid_of(rec)
    alive = pid is not None and Path(f"/proc/{pid}").is_dir()
    exe = ""
    if alive:
        try:
            exe = str(Path(f"/proc/{pid}/exe").resolve())
        except OSError:
            exe = "?"
    return (f"pid={pid} {'alive' if alive else 'DEAD'} port={rec.get('rpyc_port')} "
            f"version={rec.get('version')!r} workspace={rec.get('workspace_name')!r} "
            f"exe={exe or '-'} file={rec.get('_file')}")


def select_record(recs: list[dict], expect_pid: int | None) -> tuple[dict | None, str]:
    """Pick exactly one session record — never "whichever filename sorts first".

    Returns ``(record, reason)``.  ``record is None`` means running at all would mean driving a
    session nobody asked for: the caller must report the reason and exit non-zero WITHOUT
    starting the front-end.  Both failure modes were live bugs: ``recs[0]`` plus a
    non-aborting ``--expect-pid`` check let a sandbox gate connect to the operator's GUI.
    """
    if not recs:
        return None, "no session records"
    if expect_pid is not None:
        for rec in recs:
            if _pid_of(rec) == expect_pid:
                return rec, ""
        return None, (f"--expect-pid {expect_pid} is not among the {len(recs)} record(s) under "
                      f"{recs[0].get('_file', '').rsplit('/', 2)[0]}; refusing to drive some "
                      "other session instead")
    if len(recs) > 1:
        return None, (f"{len(recs)} session records and no --expect-pid: refusing to guess. "
                      f"Pass --expect-pid <pid> for the one you mean.\n    candidates:\n"
                      + "".join(f"      {_describe(r)}\n" for r in recs))
    return recs[0], ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default=str(Path.home()), help="HOME the provider used for its registry")
    # The thing under test is *our* front-end; the stock binary is the opt-in comparison.
    # Select the reference executable for the requested installation. For example,
    # "our server passed the GUI acceptance" had actually driven the vendor binary.
    ap.add_argument("--server", default=str(ROOT / "mcp" / "target" / "debug" / "ads-mcp-classic"))
    ap.add_argument("--stock", action="store_true",
                    help="drive Keysight's own ads-mcp instead (resolved from --ads; needs mcp/de)")
    ap.add_argument("--ads", default=ADS27_DEFAULT, help="HPEESOF_DIR for the front-end")
    ap.add_argument("--worker-python", default=None, help="defaults to <ads>/tools/python/bin/python3")
    ap.add_argument("--worker-script", default=str(ROOT / "compat" / "ads_mcp_repl" / "worker.py"))
    ap.add_argument("--use-compat-worker", action="store_true",
                    help="force the front-end to use our compat worker (cross-version path)")
    ap.add_argument("--expect-pid", type=int, default=None, help="assert the session pid equals this")
    ap.add_argument("--open-workspace", default=None,
                    help="open this workspace in the GUI first (de.open_workspace runs on the Qt "
                         "main thread); also proves the watcher refreshes the registry")
    args = ap.parse_args()

    home = Path(args.home).expanduser()
    ads = Path(args.ads)
    worker_py = args.worker_python or str(ads / "tools" / "python" / "bin" / "python3")

    c = Check()
    if args.stock:
        # The reference comes from the install under test — driving a stock binary of another version
        # against this GUI session would compare nothing (tools/stock_paths.py).
        native = stock_paths.stock_binary(ads)
        if native is None:
            raise SystemExit(f"--stock: no stock ads-mcp for {ads}; originals/ is no longer "
                             "shipped in the repo (see tools/stock_paths.py)")
        args.server = str(native)
    print(
        f"home={home}\nserver={args.server}"
        + ("   <-- STOCK binary (comparison)" if args.stock else "   (our front-end)")
        + f"\nHPEESOF_DIR={ads}\n"
    )

    # ---- 1. registry ------------------------------------------------------
    recs = read_records(home)
    if not c.add("session registered", recs, f"{len(recs)} record(s) in {home}/hpeesof/de/sessions"):
        return c.report()
    rec, refuse = select_record(recs, args.expect_pid)
    if rec is None:
        # Nothing has been started yet, and nothing will be: this is the point where the old
        # code silently picked recs[0] and could end up in the user's own ADS GUI.
        c.add("session selection is unambiguous", False, refuse)
        return c.report()
    c.add("session selection is unambiguous", True,
          f"--expect-pid {args.expect_pid}" if args.expect_pid is not None
          else "exactly one record under this HOME")
    if home == Path.home() and args.expect_pid is None:
        print("  NOTE: HOME is your real home and no --expect-pid was given; the single "
              "registered\n        session above is the one this gate will drive.")
    print(f"  record: pid={rec.get('pid')} port={rec.get('rpyc_port')} "
          f"version={rec.get('version')!r} workspace={rec.get('workspace_name')!r}")

    c.add("registry record has 9 upstream fields",
          all(k in rec for k in ("schema_version", "id", "host", "exposed", "workspace_path",
                                 "workspace_name", "rpyc_port", "version", "pid")))
    mode = lambda p: oct(os.stat(p).st_mode & 0o777) if Path(p).exists() else "missing"
    sess_dir = home / "hpeesof" / "de" / "sessions"
    keys_dir = sess_dir / "keys"
    key_id = rec.get("pid") if rec.get("transport") == "unix_token" else rec.get("rpyc_port")
    key_file = keys_dir / f"{rec.get('host')}-{key_id}.key"
    c.add("sessions dir is 0700", mode(sess_dir) == "0o700", mode(sess_dir))
    c.add("keys dir is 0700", mode(keys_dir) == "0o700", mode(keys_dir))
    c.add("session credential is 0600", mode(key_file) == "0o600", mode(key_file))
    c.add("session credential is 32 bytes", key_file.is_file() and key_file.stat().st_size == 32,
          f"{key_file.stat().st_size if key_file.exists() else '-'} bytes")
    if args.expect_pid is not None:
        c.add("pid matches the launched GUI", rec.get("pid") == args.expect_pid,
              f"record={rec.get('pid')} expected={args.expect_pid}")

    # ---- 2..5 drive the front-end ----------------------------------------
    env = dict(os.environ)
    env.update({
        "HOME": str(home),
        "HPEESOF_DIR": str(ads),
        "LD_LIBRARY_PATH": f"{ads / 'lib' / 'linux_x86_64'}",
        "ADS_LICENSE_FILE": env.get("ADS_LICENSE_FILE", "27009@localhost"),
        "ADS_MCP_PYTHON": worker_py,
    })
    if args.use_compat_worker:
        env["_ADS_MCP_WORKER_SCRIPT"] = args.worker_script

    p = subprocess.Popen([args.server], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env, text=True, bufsize=1)

    def send(o: dict) -> None:
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def recv(want: int, timeout: float = 240.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            line = p.stdout.readline()
            if not line:
                return None
            try:
                d = json.loads(line.strip())
            except json.JSONDecodeError:
                continue
            if d.get("id") == want:
                return d
        return None

    def text_of(resp: dict) -> str:
        if not resp:
            return "<timeout>"
        content = resp.get("result", {}).get("content") or []
        return content[0].get("text", "") if content else json.dumps(resp)[:400]

    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "verify", "version": "1"}}})
    init = recv(1)
    c.add("MCP initialize", init is not None,
          (init or {}).get("result", {}).get("serverInfo", {}) if init else "no response")
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
          "params": {"name": "list_sessions", "arguments": {}}})
    ls_text = text_of(recv(2))
    try:
        sessions = json.loads(ls_text).get("sessions", [])
    except json.JSONDecodeError:
        sessions = []
    c.add("list_sessions sees the GUI session",
          any(s.get("pid") == rec.get("pid") for s in sessions),
          f"{len(sessions)} session(s)")

    send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
          "params": {"name": "connect_session", "arguments": {"session_id": rec["pid"]}}})
    conn_text = text_of(recv(3))
    c.add("connect_session", '"connected": true' in conn_text.replace("\n", " ").replace("  ", " "),
          conn_text.replace("\n", " ")[:110])

    if args.open_workspace:
        # Two ways this fails confusingly, so both are handled here rather than leaving
        # the reader to decode a RuntimeError from inside the GUI:
        #   * the directory must be named <something>_wrk — ADS rejects anything else
        #     with a message about the workspace not existing;
        #   * the workspace must exist, and `open_workspace` has no create parameter
        #     (verified against the 2026/2027 docs: open_workspace(wrk_path, *, force)),
        #     so a fresh machine needs de.create_workspace first.
        ws_path = args.open_workspace
        c.add("workspace path ends in _wrk (ADS requirement)",
              Path(ws_path).name.endswith("_wrk"),
              f"{ws_path} — ADS rejects a workspace directory without the _wrk suffix")
        code = (
            "import os\n"
            "import keysight.ads.de as de\n"
            f"p = {ws_path!r}\n"
            "if not os.path.exists(p):\n"
            "    de.create_workspace(p)\n"
            "    print('created:', p)\n"
            f"ws = de.open_workspace(p, force=True)\n"
            "print('opened:', ws.path if ws else None)\n"
        )
        send({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
              "params": {"name": "execute_python", "arguments": {"code": code}}})
        o = text_of(recv(9))
        c.add("open_workspace via MCP (Qt main thread)", '"success": true' in o.replace("\n", " "),
              o.replace("\n", " ")[:100])
        # The watcher polls every 2 s; give it a margin before checking the record.
        want_ws = str(Path(args.open_workspace))
        for _ in range(12):
            time.sleep(1)
            # Same selection rule as the first read: the refreshed record must be *our* pid's,
            # not merely the record that happens to sort first this time round.
            fresh, _why = select_record(read_records(home), _pid_of(rec))
            if fresh is not None and fresh.get("workspace_path") == want_ws:
                rec = fresh
                break
        c.add("watcher refreshed the registry on workspace change",
              rec.get("workspace_path") == str(Path(args.open_workspace)),
              f"registry workspace_name={rec.get('workspace_name')!r}")

    probe = (
        "import os, sys, json\n"
        "info = {'pid': os.getpid(), 'python': sys.version.split()[0]}\n"
        "try:\n"
        "    import keysight.ads.de as de\n"
        "    info['de_version'] = de.version()\n"
        "    ws = de.active_workspace()\n"
        "    info['workspace'] = str(ws.path) if ws else None\n"
        "except Exception as e:\n"
        "    info['de_error'] = repr(e)\n"
        "print(json.dumps(info))\n"
        "_ads_mcp_state_42 = 6 * 7\n"
        "print('state:', _ads_mcp_state_42)\n"
    )
    send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
          "params": {"name": "execute_python", "arguments": {"code": probe}}})
    ex = recv(4)
    ex_text = text_of(ex)
    ok_exec = '"success": true' in ex_text.replace("\n", " ").replace("  ", " ")
    c.add("execute_python succeeds", ok_exec, ex_text.replace("\n", " ")[:150])
    gui_pid_ok = False
    de_ok = False
    if ex and ex.get("result", {}).get("content"):
        stdout = json.loads(ex["result"]["content"][0]["text"]).get("stdout", "")
        for line in stdout.splitlines():
            if line.startswith("{"):
                info = json.loads(line)
                gui_pid_ok = info.get("pid") == rec.get("pid")
                de_ok = info.get("de_version") not in (None, "unknown")
                print(f"  in-GUI probe: {info}")
    c.add("code ran inside the GUI process (pid match)", gui_pid_ok,
          f"expected pid {rec.get('pid')}")
    c.add("keysight.ads.de usable in that process", de_ok)

    send({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
          "params": {"name": "execute_python", "arguments": {"code": "print('state:', _ads_mcp_state_42)"}}})
    again = text_of(recv(5))
    c.add("REPL state persists across calls", "state: 42" in again, again.replace("\n", " ")[:80])

    send({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
          "params": {"name": "workspace_summary", "arguments": {}}})
    ws_text = text_of(recv(6))
    ws_ok = '"workspace_name"' in ws_text or "workspace_path" in ws_text
    c.add("workspace_summary works", ws_ok, ws_text.replace("\n", " ")[:130])

    p.stdin.close()
    try:
        p.wait(timeout=20)
    except subprocess.TimeoutExpired:
        p.kill()
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
