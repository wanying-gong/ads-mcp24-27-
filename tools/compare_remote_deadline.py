#!/usr/bin/env python3
"""Measure remote RPC deadlines with a controlled provider loading the real ADS SDK.

This isolates connection behaviour; it is not a GUI or simulator workflow. Both the
provider and our worker use the selected installation's bundled Python. An absent
native MCP is recorded explicitly, never replaced with another version's reference.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import tempfile
import time

from mcp_test_client import unpack
from setup_runtime import ROOT, ads_environment, atomic_json, bundled_python
from stock_paths import stock_binary
from verify_lost_session import Provider
from verify_protocol_matrix import Pipe


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ads-root", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "mcp/target/debug/ads-mcp-classic")
    parser.add_argument("--sleep-seconds", type=int, default=35)
    expectation = parser.add_mutually_exclusive_group()
    expectation.add_argument("--expect-success", action="store_true")
    expectation.add_argument("--expect-native-timeout", action="store_true")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.sleep_seconds < 1:
        parser.error("--sleep-seconds must be positive")
    ads = args.ads_root.resolve()
    python = bundled_python(ads)
    (ROOT / "work/engineering").mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="remote-deadline-", dir=ROOT / "work/engineering"))
    home = directory / "home"
    home.mkdir()
    env = ads_environment(ads, home)
    for key in tuple(env):
        if key.startswith("ADS_MCP_") or key == "_ADS_MCP_WORKER_SCRIPT":
            env.pop(key, None)
    env.update(ADS_MCP_PYTHON=str(python), ADS_MCP_NO_DOCS="1")
    provider = Provider(str(python), home, env)
    native = stock_binary(ads)
    binaries = [("official", native)] if native else []
    binaries.append(("ours", args.binary.resolve()))
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "ads_root": str(ads),
              "python": str(python), "directory": str(directory),
              "scope": "controlled provider with real SDK; not GUI engineering",
              "official_available": native is not None, "cases": [], "status": "INCOMPLETE"}
    try:
        record = provider.start()
        for label, binary in binaries:
            scratch = directory / label
            scratch.mkdir()
            pipe = Pipe([str(binary)], {**env, "ADS_MCP_WORKER_CWD": str(scratch)}, label, cwd=scratch)
            try:
                pipe.initialize()

                def call(name, arguments):
                    return unpack(pipe.request("tools/call", {"name": name, "arguments": arguments},
                                               timeout=args.sleep_seconds + 60))

                connected = call("connect_session", {"session_id": record["pid"]})
                if connected["isError"] or connected["payload"].get("connected") is not True:
                    raise AssertionError(f"{label}: controlled provider connection failed: {connected}")
                proof = call("execute_python", {"code": "remote_deadline_value = 41\nimport os, sys; print(os.getpid()); print(sys.executable); print(de.version())"})
                if (not proof["payload"].get("success") or str(python) not in proof["payload"]["stdout"]
                        or str(record["pid"]) not in proof["payload"]["stdout"].splitlines()):
                    raise AssertionError(f"{label}: the selected real SDK interpreter was not reached")
                began = time.monotonic()
                reply = call("execute_python", {"code": f"import time; time.sleep({args.sleep_seconds}); remote_deadline_value += 1; print('awake')"})
                row = {"server": label, "binary": str(binary),
                       "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                       "seconds": args.sleep_seconds, "elapsed": round(time.monotonic() - began, 2), "reply": reply,
                       "recovery": call("execute_python", {"code": "print(remote_deadline_value)"})}
                report["cases"].append(row)
                atomic_json(args.report.resolve(), report)
                print(label, row["elapsed"], reply, flush=True)
            finally:
                pipe.close()
                (scratch / "stderr.txt").write_text(pipe.stderr_text)
        report["all_succeeded"] = all(row["reply"]["payload"].get("success") is True
                                      and row["reply"]["payload"].get("stdout") == "awake\n"
                                      and row["recovery"]["payload"].get("success") is True
                                      for row in report["cases"])
        report["native_timeout_preserves_state"] = all(
            not row["reply"]["isError"] and row["reply"]["payload"].get("error") == "result expired"
            and row["reply"]["payload"].get("success") is False
            and row["recovery"]["payload"].get("success") is True
            and row["recovery"]["payload"].get("stdout") == "42\n"
            for row in report["cases"])
        matched = (report["all_succeeded"] if args.expect_success else
                   report["native_timeout_preserves_state"] if args.expect_native_timeout else
                   report["all_succeeded"] or report["native_timeout_preserves_state"])
        report["status"] = "PASS" if matched else "MEASURED_FAILURE"
        return int((args.expect_success or args.expect_native_timeout) and not matched)
    finally:
        if provider.proc and provider.proc.poll() is None:
            provider.kill()
        atomic_json(args.report.resolve(), report)


if __name__ == "__main__":
    raise SystemExit(main())
