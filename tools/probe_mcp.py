#!/usr/bin/env python3
"""Raw stdio JSON-RPC probe for an MCP server binary.

Lets us drive ads-mcp / keysight-tcd-mcp / our own server without any MCP host.

Usage:
    tools/probe_mcp.py <server-binary> [--env K=V ...] -- <tool> [json-args]
    tools/probe_mcp.py <server-binary> --list
    tools/probe_mcp.py <server-binary> --init-only
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time


def parse(argv: list[str]) -> dict:
    if not argv:
        raise SystemExit(__doc__)
    binary = argv[0]
    env, tool, args, mode = dict(os.environ), None, {}, "tools/list"
    rest = argv[1:]
    if "--" in rest:
        i = rest.index("--")
        flags, tail = rest[:i], rest[i + 1:]
    else:
        flags, tail = rest, []
    j = 0
    while j < len(flags):
        f = flags[j]
        if f == "--env":
            k, v = flags[j + 1].split("=", 1)
            env[k] = v
            j += 2
        elif f == "--list":
            mode = "tools/list"
            j += 1
        elif f == "--init-only":
            mode = None
            j += 1
        else:
            raise SystemExit(f"unknown flag {f}")
    if tail:
        tool = tail[0]
        mode = "tools/call"
        if len(tail) > 1:
            args = json.loads(tail[1])
    return {"binary": binary, "env": env, "tool": tool, "args": args, "mode": mode}


def main() -> int:
    cfg = parse(sys.argv[1:])
    p = subprocess.Popen(
        [cfg["binary"]],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=cfg["env"],
        text=True,
        bufsize=1,
    )

    def send(obj: dict) -> None:
        assert p.stdin
        p.stdin.write(json.dumps(obj) + "\n")
        p.stdin.flush()

    out: dict[int, dict] = {}
    logs: list[str] = []

    send({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "probe", "version": "0"},
        },
    })
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    if cfg["mode"]:
        if cfg["mode"] == "tools/call":
            send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": cfg["tool"], "arguments": cfg["args"]}})
        else:
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

    time.sleep(0.4)
    assert p.stdin
    p.stdin.close()
    deadline = time.time() + 120
    assert p.stdout
    for line in p.stdout:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            logs.append(line)
            continue
        if "id" in d:
            out[d["id"]] = d
        if time.time() > deadline:
            break
    assert p.stderr
    logs += p.stderr.read().splitlines()
    p.wait(timeout=30)

    init = out.get(1, {})
    si = init.get("result", {}).get("serverInfo", {})
    print(f"server={si.get('name')} v{si.get('version')} proto={init.get('result', {}).get('protocolVersion')}")
    if 2 in out:
        for t in out[2]["result"]["tools"]:
            schema = t.get("inputSchema", {}).get("properties", {})
            print(f"  {t['name']:22s} args={list(schema)} :: {(t.get('description') or '')[:70]}")
    if 3 in out:
        r = out[3]["result"]
        for c in r.get("content", []):
            print(c.get("text", c))
        if r.get("isError"):
            print("  [isError=true]")
    if logs:
        print("--- log ---")
        for L in logs:
            print(" ", L)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
