#!/usr/bin/env python3
"""Check generated launch settings and installed clients using an owned test HOME."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

from mcp_test_client import invoke
from client_config import render, select_server
from setup_runtime import ROOT, atomic_json
from verify_protocol_matrix import Pipe


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ads-root", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--display", default=os.environ.get("DISPLAY"), help="usable display captured at installation")
    args = parser.parse_args()
    (ROOT / "work/engineering").mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="clients-", dir=ROOT / "work/engineering"))
    home = directory / "home"
    home.mkdir()
    env = dict(os.environ)
    env.update(HOME=str(home), CODEX_HOME=str(home / "codex"),
               CLAUDE_CONFIG_DIR=str(home / "claude"), PI_CODING_AGENT_DIR=str(home / "pi"))
    for name in tuple(env):
        if name.startswith("ADS_MCP_") or name in {"_ADS_MCP_WORKER_SCRIPT", "DISPLAY", "QT_QPA_PLATFORM"}:
            env.pop(name, None)
    report = {"directory": str(directory), "ads_root": str(args.ads_root.resolve()),
              "isolated_home": str(home), "checks": {}}

    def run(label: str, command: list[str]) -> subprocess.CompletedProcess:
        result = subprocess.run(command, env=env, cwd=directory, capture_output=True, text=True, timeout=150)
        (directory / f"{label}.txt").write_text(result.stdout + result.stderr)
        if result.returncode:
            raise RuntimeError(f"{label} exited {result.returncode}: {(result.stdout + result.stderr)[-1500:]}")
        report["checks"][label] = "PASS"
        return result

    pipe = None
    try:
        dependencies = ROOT / "work/runtime-dependencies"
        setup = [sys.executable, str(ROOT / "tools/setup_runtime.py"), "--ads-root",
                 str(args.ads_root.resolve()), "--home", str(home), "--dependencies", str(dependencies)]
        if args.display:
            setup += ["--display", args.display]
        run("setup", setup)
        profiles = list((home / ".config/ads-mcp").glob("mcp-*.json"))
        if len(profiles) != 1:
            raise AssertionError("Expected one installed test profile")
        name, launch = select_server(json.loads(profiles[0].read_text()))
        snippets = {client: render(name, launch, client) for client in
                    ("generic", "vscode", "claude", "codex", "pi", "deepseek")}
        for client, snippet in snippets.items():
            (directory / f"export-{client}.txt").write_text(snippet)
        codex = tomllib.loads(snippets["codex"])["mcp_servers"][name]
        assert codex["env"] == launch["env"] and codex["args"] == launch["args"]
        for client in ("generic", "vscode", "claude", "pi"):
            value = json.loads(snippets[client])["servers" if client == "vscode" else "mcpServers"][name]
            assert value["env"] == launch["env"] and value["command"] == launch["command"]
        report["checks"]["exported_launch_fields"] = "PASS"
        worker_env = {**env, **launch["env"], "ADS_MCP_WORKER_CWD": str(directory)}
        pipe = Pipe([launch["command"], *launch["args"]], worker_env, "exported-profile", cwd=directory)
        pipe.initialize()
        started = invoke(pipe, "start_local_session")
        proof = invoke(pipe, "execute_python", {"code":
            "import json, sys; print(json.dumps({'kernel': str(de.version()), 'python': sys.executable}))"})
        if not proof.get("success"):
            raise AssertionError("The exported configuration did not reach the actual ADS API")
        report["runtime"] = json.loads(proof["stdout"])
        if report["runtime"]["python"] != launch["env"]["ADS_MCP_PYTHON"]:
            raise AssertionError("A different interpreter was used")
        if started.get("success") is not True:
            raise AssertionError("Missing official start_local_session success field")
        report["checks"]["exported_profile_real_sdk_without_display"] = "PASS"
        pipe.close()
        pipe = None
        for client in ("codex", "claude", "pi"):
            executable = shutil.which(client)
            if executable is None:
                report["checks"][client] = "SKIP: client not installed"
                continue
            if client == "codex":
                path = home / "codex/config.toml"
                path.parent.mkdir()
                path.write_text(snippets["codex"])
                run("codex-get", [executable, "mcp", "get", name])
            elif client == "claude":
                entry = render(name, launch, "entry")
                run("claude-add", [executable, "mcp", "add-json", "--scope", "user", name, entry])
                result = run("claude-list", [executable, "mcp", "list"])
                if "Connected" not in result.stdout:
                    raise AssertionError("Claude's configured server did not report a healthy connection")
            else:
                path = home / "pi/mcp.json"
                path.parent.mkdir()
                path.write_text(snippets["pi"])
                result = run("pi-list", [executable, "mcp", "list", "--json"])
                report["pi_discovery"] = json.loads(result.stdout)
        report["checks"]["vscode"] = "SCHEMA ONLY: no editor UI test"
        report["checks"]["deepseek"] = "SCHEMA ONLY: dsh not installed"
        report["status"] = "PASS"
        status = 0
    except Exception as error:
        report.update(status="FAIL", error=f"{type(error).__name__}: {error}")
        status = 1
    finally:
        if pipe:
            pipe.close()
        atomic_json(args.report, report)
    print(json.dumps(report, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
