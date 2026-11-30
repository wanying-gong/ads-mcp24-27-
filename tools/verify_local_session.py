#!/usr/bin/env python3
"""Headless (``start_local_session``) acceptance against a real ADS install.

The GUI path has its own gate (`tools/verify_session.py`). This one covers the *other* half
of what the official tool does: bring up ADS inside our own worker process, with no
display, no GUI session and no rpyc — the mode used for automation and CI.

It was written after finding that this path could report success while doing nothing:
`keysight.ads.de` links `libael_python.so`, which lives in `<root>/lib/linux_x86_64` and is
found only through `LD_LIBRARY_PATH`, and the seed imports swallow failures the way the
official worker does. A worker started with a host's ambient environment therefore "started
a local session" with an empty namespace, and every later call died with
`NameError: name 'de' is not defined`.

So the gate checks both directions:

  works        real ADS API reachable, workspace really created, summary really per-version
  honest       a worker that cannot import ADS must say so instead of claiming success

Usage:
    python3 tools/verify_local_session.py --ads-root /usr/local/ADS2027
    python3 tools/verify_local_session.py --ads-root /usr/local/ADS2026_Update2.1

Skips (not fails) when the install or its bundled python is missing.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

from discover_ads import find_python, installation_metadata, kernel_number
from verify_protocol_matrix import Pipe  # noqa: E402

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


def skip(label: str, why: str) -> None:
    # Machine-readable: `SKIPPED: ` at line start is what the matrix greps for. A skip that only
    # looks like prose is how "the environment was missing" became "the gate is green".
    print(f"SKIPPED: {label} — {why}")


def client(binary: str, home: Path, extra_env: dict[str, str] | None = None,
           drop: tuple[str, ...] = ()) -> Pipe:
    env = dict(os.environ)
    env["HOME"] = str(home)
    # Nothing may leak in from the developer's shell: a stale corpus or an inherited
    # ADS_MCP_PYTHON would quietly change what is being tested.
    for key in ("ADS_MCP_CORPUS", "ADS_MCP_PYTHON", "HPEESOF_DIR", "ADS_MCP_NO_DOCS", *drop):
        env.pop(key, None)
    env.update(extra_env or {})
    # ADS writes simulator configuration into the worker's current directory.
    env["ADS_MCP_WORKER_CWD"] = str(home)
    pipe = Pipe([str(Path(binary).resolve())], env, "local-session", cwd=home)
    pipe.initialize()
    return pipe


def call(pipe: Pipe, tool: str, args: dict | None = None) -> dict:
    res = pipe.request("tools/call", {"name": tool, "arguments": args or {}})
    if "error" in res:
        return {"rpc": res["error"]["code"], "message": res["error"]["message"], "text": ""}
    body = res.get("result") or {}
    return {
        "isError": bool(body.get("isError")),
        "text": "".join(c.get("text", "") for c in body.get("content", [])),
    }


def result_of(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--binary", default=str(REPO / "mcp" / "target" / "debug" / "ads-mcp-classic"))
    ap.add_argument("--ads-root", default=os.environ.get("HPEESOF_DIR", "/usr/local/ADS2027"))
    args = ap.parse_args()

    root = Path(args.ads_root).resolve()
    if not root.is_dir():
        print(f"SKIPPED: no ADS install at {root}; nothing was verified "
              f"(exit 77 — a run that executed no assertion is not a pass)")
        return 77
    bundled = find_python(root)
    if bundled is None:
        print(f"SKIPPED: no bundled ADS Python at {root}")
        return 77
    home = Path(tempfile.mkdtemp(prefix="ads-local-home-"))

    # A workspace path must end in `_wrk` and must NOT already exist: ADS refuses to create
    # one that does, so pre-creating it — the obvious thing to do — breaks the test.
    wrk_parent = Path(tempfile.mkdtemp(prefix="ads-local-wrk-"))
    ws_path = wrk_parent / "probe_wrk"

    print(f"== headless local session on {root} ==")
    if not args.binary or not Path(args.binary).is_file():
        print(f"binary not found: {args.binary}\nrun: (cd mcp && cargo build)")
        return 1

    # Licensing belongs to the ADS runtime rather than the front-end executable.
    ldd = subprocess.run(["ldd", args.binary], capture_output=True, text=True)
    libs = " ".join(ldd.stdout.split())
    check("libagsl" not in libs and "FlexNet" not in libs,
          "the front-end links no independent licensing library (SDK licensing is separate)",
          "libagsl present!" if "libagsl" in libs else "clean")

    pipe = client(args.binary, home, {"HPEESOF_DIR": str(root), "ADS_MCP_PYTHON": str(bundled)})
    try:
        start = call(pipe, "start_local_session")
        info = result_of(start["text"])
        check(not start.get("rpc") and not start.get("isError"),
              "start_local_session succeeds", start["text"][:110].replace("\n", " "))
        check(info.get("mode") == "local", "reports mode=local", str(info.get("mode")))
        check(set(info) == {"success", "message", "mode"} and info.get("success") is True,
              "start returns only the native success/message/mode fields", str(sorted(info)))

        # --- the real question: is that ADS, or an empty namespace? -----------------
        stamp, _ = installation_metadata(root)
        out = call(pipe, "execute_python", {"code": "print(de.version())"})
        body = result_of(out["text"])
        actual = (body.get("stdout") or "").strip()
        check(body.get("success") and bool(actual) and kernel_number(actual) == kernel_number(stamp),
              "the ADS packages really were imported into the worker",
              actual or (body.get("error") or "")[:110])

        out = call(pipe, "execute_python",
                   {"code": "import keysight.ads.de as d; print(d.__file__)"})
        body = result_of(out["text"])
        loaded = (body.get("stdout") or "").strip()
        check(loaded.startswith(str(root)),
              "the loaded ADS package is the configured install, not another one",
              loaded[:110] or (body.get("error") or "")[:110])

        # --- a real design-side effect, through the MCP surface only ----------------
                # Measured: `create_workspace` only creates the directory tree; the workspace
        # becomes the session's *active* one when `open_workspace` attaches it. Skipping the
        # open leaves `active_workspace()` raising "No workspace is open." — so the sequence
        # below is create (when absent) then always open, as any caller must do anyway.
        code = f"""
import keysight.ads.de as de
path = {str(ws_path)!r}
try:
    de.create_workspace(path)
except Exception as exc:
    print('create:', type(exc).__name__)
ws = de.open_workspace(path)
print('path', getattr(ws, 'path', ws))
"""
        out = call(pipe, "execute_python", {"code": code})
        body = result_of(out["text"])
        check(body.get("success"), "workspace created/opened in the headless process",
              (body.get("stdout") or body.get("error", "")).strip()[:110])
        check(ws_path.is_dir() and ws_path.name.endswith("_wrk"),
              "the workspace directory really exists on disk", str(ws_path))

        out = call(pipe, "execute_python",
                   {"code": "import keysight.ads.de as de; print(type(de.active_workspace()).__name__)"})
        body = result_of(out["text"])
        check(body.get("success") and "NoneType" not in body.get("stdout", ""),
              "active_workspace() sees it", (body.get("stdout") or body.get("error", "")).strip()[:90])

        # --- summary must come from the headless process, not a GUI ------------------
        out = call(pipe, "workspace_summary")
        summary = None
        try:
            summary = json.loads(out["text"])
        except (json.JSONDecodeError, TypeError):
            pass
        check(summary is not None, "workspace_summary returns the worker's JSON verbatim",
              out["text"][:100].replace("\n", " "))
        if summary:
            check(summary.get("workspace_path") == str(ws_path),
                  "summary reports the workspace we just created",
                  str(summary.get("workspace_path")))
            libs_seen = [l.get("name") for l in summary.get("libraries", [])]
            check(bool(libs_seen), "summary lists the libraries of this install",
                  ",".join(str(x) for x in libs_seen[:4]))
        # No GUI session exists in this sandbox HOME — if the summary were being served from
        # one, this would be the check that caught it.
        out = call(pipe, "list_sessions")
        listed = result_of(out["text"])
        check(not listed.get("sessions"), "no GUI session was involved", str(listed)[:90])

        out = call(pipe, "disconnect_session")
        check("Disconnected" in out["text"] or not out.get("isError"),
              "disconnect returns to idle", out["text"][:80].replace("\n", " "))
    finally:
        pipe.close()

    # --- and the anti-fake-success case -------------------------------------------
    print("== a worker that cannot import ADS must say so ==")
    pipe = client(args.binary, home, {"HPEESOF_DIR": str(root), "ADS_MCP_PYTHON": sys.executable})
    try:
        start = call(pipe, "start_local_session")
        text = start["text"]
        try:
            refusal = json.loads(text)
        except (ValueError, TypeError):
            refusal = {}
        failed = start.get("isError") or start.get("rpc") or "error" in refusal
        check(bool(failed),
              "start_local_session fails rather than reporting an empty session",
              text[:100].replace("\n", " "))
        check("HPEESOF_DIR" in text and "selected ADS Python" in text,
              "the refusal names both knobs that would fix it", text[:100].replace("\n", " "))
        out = call(pipe, "execute_python", {"code": "print(1)"})
        check("No active session" in out["text"],
              "and the session really stayed idle instead of half-working", out["text"][:90])
    finally:
        pipe.close()

    return final_verdict("headless")


if __name__ == "__main__":
    sys.exit(main())
