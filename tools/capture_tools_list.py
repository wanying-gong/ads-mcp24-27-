#!/usr/bin/env python3
"""Regenerate the tool schema fixture from a selected ADS MCP executable.

The fixture records tool names and input schema without descriptions.
Pass --binary to choose the executable explicitly.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stock_paths  # noqa: E402


def _stock_binary_or_die() -> str:
    b = stock_paths.stock_binary()
    if b is None:
        raise SystemExit("No ADS MCP executable found. Select one with --binary.")
    return str(b)


def capture(binary: str, extra_args: list[str], environment: dict | None = None) -> dict:
    proc = subprocess.Popen(
        [binary, *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
        env=environment if environment is not None else dict(os.environ),
    )
    assert proc.stdin and proc.stdout
    try:
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "ads-mcp-golden", "version": "1"},
            },
        }) + "\n")
        proc.stdin.flush()

        def read_response(request_id: int) -> dict:
            while True:
                line = proc.stdout.readline()
                if not line:
                    raise SystemExit(
                        f"{binary} closed the stream before answering id={request_id}"
                    )
                message = json.loads(line)
                if message.get("id") == request_id:
                    return message

        read_response(1)
        proc.stdin.write(json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        ) + "\n")
        proc.stdin.flush()
        proc.stdin.write(json.dumps(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        ) + "\n")
        proc.stdin.flush()
        return read_response(2)["result"]
    finally:
        proc.stdin.close()
        proc.kill()


def structural_contract(value):
    """Keep the interoperable schema without storing upstream descriptive prose."""
    if isinstance(value, dict):
        return {key: structural_contract(item) for key, item in value.items()
                if key != "description" and not key.startswith("_")}
    if isinstance(value, list):
        return [structural_contract(item) for item in value]
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ads-root", help="ADS installation used for the reference binary")
    parser.add_argument("--binary", default=None,
                        help="stock ads-mcp to capture from (default: the installed one)")
    parser.add_argument("--use-compat-worker", action="store_true",
                        help="pass --use-compat-worker to the stock binary")
    args = parser.parse_args()

    binary = args.binary or str(stock_paths.stock_binary(args.ads_root) or _stock_binary_or_die())
    environment = stock_paths.stock_env(args.ads_root)
    if args.ads_root:
        environment["HPEESOF_DIR"] = args.ads_root
    result = capture(binary, ["--use-compat-worker"] if args.use_compat_worker else [], environment)
    json.dump(structural_contract(result), sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
