#!/usr/bin/env python3
"""Measure installed execution boundaries in an owned HOME with bundled ADS Python.

The report contains lengths and verdicts, never captured output or licensing values.
A successful tested size establishes a lower bound, not an unlimited-output claim.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile
import time

from mcp_test_client import free_display
from mcp_test_client import unpack
from setup_runtime import ROOT, ads_environment, atomic_json, bundled_python
from stock_paths import stock_binary
from verify_protocol_matrix import Pipe


def measure(binary: Path, ads: Path, directory: Path, display: str, sleep_seconds: int) -> dict:
    directory.mkdir()
    home = directory / "home"
    home.mkdir()
    env = ads_environment(ads, home)
    for key in tuple(env):
        if key.startswith("ADS_MCP_") or key == "_ADS_MCP_WORKER_SCRIPT":
            env.pop(key, None)
    env.update(ADS_MCP_PYTHON=str(bundled_python(ads)), DISPLAY=display)
    pipe = Pipe([str(binary)], env, binary.name, cwd=directory)
    result = {"binary": str(binary), "cases": []}
    try:
        pipe.initialize()
        started = unpack(pipe.request("tools/call", {"name": "start_local_session", "arguments": {}}, timeout=60))
        if started["isError"] or started["payload"].get("mode") != "local":
            raise AssertionError(f"The real local session failed: {started}")
        proof = unpack(pipe.request("tools/call", {"name": "execute_python", "arguments": {
            "code": "import sys; print(sys.executable); print(de.version())"}}))
        if not proof["payload"].get("success") or str(bundled_python(ads)) not in proof["payload"]["stdout"]:
            raise AssertionError("Required design SDK and bundled interpreter were not exercised")
        for size in (999_999, 1_000_000, 1_000_001, 4 * 1024 * 1024 + 96):
            reply = unpack(pipe.request("tools/call", {"name": "execute_python", "arguments": {
                "code": f"print('x' * {size}, end='')"}}, timeout=60))
            payload = reply["payload"]
            result["cases"].append({"case": "output", "requested": size,
                "received": len(payload.get("stdout", "")), "success": payload.get("success"),
                "isError": reply["isError"]})
        code = "#" + "x" * (4 * 1024 * 1024 + 96) + "\nprint(42)"
        reply = unpack(pipe.request("tools/call", {"name": "execute_python", "arguments": {"code": code}}, timeout=60))
        result["cases"].append({"case": "code", "characters": len(code), "reply": reply})
        if sleep_seconds:
            began = time.monotonic()
            reply = unpack(pipe.request("tools/call", {"name": "execute_python", "arguments": {
                "code": f"import time; time.sleep({sleep_seconds}); print('awake')"}}, timeout=sleep_seconds + 45))
            result["cases"].append({"case": "sleep", "seconds": sleep_seconds,
                "elapsed": round(time.monotonic() - began, 2), "reply": reply})
        result["recovery"] = unpack(pipe.request("tools/call", {"name": "execute_python", "arguments": {"code": "print(42)"}}))
        return result
    finally:
        pipe.close()
        (directory / "stderr.txt").write_text(pipe.stderr_text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ads-root", type=Path, default=Path("/usr/local/ADS2027"))
    parser.add_argument("--binary", type=Path, help="default: installed official MCP")
    parser.add_argument("--sleep-seconds", type=int, default=0)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    ads = args.ads_root.resolve()
    binary = args.binary.resolve() if args.binary else stock_binary(ads)
    if binary is None:
        parser.error("No installed official MCP; select --binary")
    if args.sleep_seconds < 0:
        parser.error("--sleep-seconds must be nonnegative")
    (ROOT / "work/engineering").mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="boundaries-", dir=ROOT / "work/engineering"))
    display = free_display()
    with (directory / "xvfb.txt").open("w") as log:
        xvfb = subprocess.Popen(["Xvfb", display, "-screen", "0", "1280x800x24", "-nolisten", "tcp"], stdout=log, stderr=log)
        try:
            for _ in range(50):
                if Path(f"/tmp/.X11-unix/X{display[1:]}").exists():
                    break
                if xvfb.poll() is not None:
                    raise RuntimeError("Owned Xvfb failed; see its log")
                time.sleep(0.1)
            else:
                raise RuntimeError("Owned Xvfb did not become ready")
            report = {"created_at": datetime.now(timezone.utc).isoformat(), "ads_root": str(ads),
                      "directory": str(directory), "python": str(bundled_python(ads)),
                      "measurement": measure(binary, ads, directory / "server", display, args.sleep_seconds)}
            atomic_json(args.report.resolve(), report)
            print(f"Measured boundaries: {args.report}", flush=True)
        finally:
            xvfb.terminate()
            xvfb.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
