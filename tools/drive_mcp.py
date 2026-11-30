#!/usr/bin/env python3
"""Drive ads-mcp through a whole session in ONE process.

State (worker subprocess + rpyc connection) lives inside the ads-mcp process,
so connect + execute must share one stdio session — unlike probe_mcp.py.

Usage:
    tools/drive_mcp.py <server> <HPEESOF_DIR> <py> <code>
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time


def main() -> int:
    binary, hpeesof, worker_py, code = sys.argv[1:5]
    env = dict(os.environ)
    env.update({
        "HPEESOF_DIR": hpeesof,
        "LD_LIBRARY_PATH": f"{hpeesof}/lib/linux_x86_64",
        "ADS_LICENSE_FILE": env.get("ADS_LICENSE_FILE", "27009@localhost"),
        "ADS_MCP_PYTHON": worker_py,
        "ADS_MCP_LOG": os.environ.get("ADS_MCP_LOG", "info"),
    })
    if os.environ.get("_ADS_MCP_WORKER_SCRIPT"):
        env["_ADS_MCP_WORKER_SCRIPT"] = os.environ["_ADS_MCP_WORKER_SCRIPT"]
    p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env, text=True, bufsize=1)

    def send(o: dict) -> None:
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def read(want_id: int, timeout: float = 180.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            line = p.stdout.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                print("  [stdout-nonjson]", line[:200])
                continue
            if d.get("id") == want_id:
                return d
        return None

    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "driver", "version": "0"}}})
    r = read(1)
    print("init:", r["result"]["serverInfo"] if r else "TIMEOUT")
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
          "params": {"name": "list_sessions", "arguments": {}}})
    r = read(2)
    txt = r["result"]["content"][0]["text"] if r else "TIMEOUT"
    print("list_sessions:\n", txt)
    sess = json.loads(txt)["sessions"]
    if not sess:
        print("!! no sessions registered; start tools/fake_session_provider.py first")
        p.kill()
        return 2
    sid = sess[0]["id"]

    send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
          "params": {"name": "connect_session", "arguments": {"session_id": sid}}})
    r = read(3)
    print("connect_session:", (r["result"]["content"][0]["text"] if r else "TIMEOUT").replace("\n", " ")[:200])

    send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
          "params": {"name": "execute_python", "arguments": {"code": code}}})
    r = read(4)
    print("execute_python:", json.dumps(r["result"], ensure_ascii=False)[:2000] if r else "TIMEOUT")

    send({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
          "params": {"name": "workspace_summary", "arguments": {}}})
    r = read(5)
    print("workspace_summary:", (r["result"]["content"][0]["text"] if r else "TIMEOUT")[:400])

    p.stdin.close()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
    err = p.stderr.read()
    if os.environ.get("SHOW_LOG"):
        print("--- log ---")
        print("\n".join(err.splitlines()[-25:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
