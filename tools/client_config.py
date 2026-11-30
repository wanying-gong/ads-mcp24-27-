#!/usr/bin/env python3
"""Render one installed ADS profile for an MCP client without changing client files."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


SNIPPET_EXTENSIONS = {
    "codex": "toml", "vscode": "json", "claude": "json", "pi": "json",
    "deepseek": "yaml", "generic": "json",
}


def server_name(value: str) -> str:
    """Use the common client alphabet and DeepSeek Harness's 32-character limit."""
    name = re.sub(r"[^A-Za-z0-9_-]", "-", value)
    if not name:
        raise ValueError("The server name must not be empty")
    if len(name) > 32:
        name = name[:23] + "-" + hashlib.sha256(value.encode()).hexdigest()[:8]
    return name


def select_server(configuration: dict, selected: str | None = None) -> tuple[str, dict]:
    servers = configuration.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        raise ValueError("Expected a nonempty mcpServers object in the setup configuration")
    if selected is None:
        if len(servers) != 1:
            raise ValueError("The configuration has multiple servers; select one with --server")
        selected = next(iter(servers))
    if selected not in servers:
        raise ValueError(f"No server named {selected!r} in the setup configuration")
    entry = servers[selected]
    if not isinstance(entry, dict) or not isinstance(entry.get("command"), str) or not entry["command"]:
        raise ValueError("Expected a stdio command, not an HTTP server or a shell command line")
    args, env = entry.get("args", []), entry.get("env", {})
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        raise ValueError("args must be a list of strings")
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise ValueError("env must map strings to strings")
    # Only launch fields belong in another client's configuration. Retain the explicit
    # HOME argument, dependency paths and runtime selection; never read ambient secrets.
    launch = {"command": entry["command"], "args": args, "env": env}
    if "cwd" in entry:
        if not isinstance(entry["cwd"], str):
            raise ValueError("cwd must be a string")
        launch["cwd"] = entry["cwd"]
    return server_name(selected), launch


def render(name: str, launch: dict, client: str) -> str:
    def quote(value):
        # JSON's surrogate-pair escapes are not valid TOML Unicode scalars.
        return json.dumps(value, ensure_ascii=False)
    if client == "codex":
        lines = [f"[mcp_servers.{quote(name)}]", f"command = {quote(launch['command'])}",
                 f"args = {quote(launch['args'])}", "startup_timeout_sec = 30", "tool_timeout_sec = 300"]
        if "cwd" in launch:
            lines.append(f"cwd = {quote(launch['cwd'])}")
        lines += ["", f"[mcp_servers.{quote(name)}.env]"]
        lines += [f"{quote(key)} = {quote(value)}" for key, value in launch["env"].items()]
        return "\n".join(lines) + "\n"
    if client == "deepseek":
        # JSON is a YAML subset. Emit ordinary YAML for readable Cordis overlays;
        # JSON string escaping also keeps paths and values literal in YAML.
        lines = ["- insert:", f"    - id: {quote('mcp-' + name)}",
                 '      name: "@deepseek-ai/dsh-mcp-client"', "      config:",
                 f"        serverName: {quote(name)}", "        transport: stdio",
                 f"        command: {quote(launch['command'])}",
                 f"        args: {quote(launch['args'])}", "        toolCallTimeoutMs: 300000"]
        if "cwd" in launch:
            lines.append(f"        cwd: {quote(launch['cwd'])}")
        lines.append("        env:" if launch["env"] else "        env: {}")
        lines += [f"          {quote(key)}: {quote(value)}" for key, value in launch["env"].items()]
        return "\n".join(lines) + "\n"
    entry = {"type": "stdio", **launch}
    if client == "pi":
        entry.update(timeout=300, exposure="direct")
    if client == "entry":
        value = entry
    else:
        value = {"servers" if client == "vscode" else "mcpServers": {name: entry}}
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="setup_runtime.py's mcp-<build>.json")
    parser.add_argument("--server", help="select an exact source key when the file has multiple entries")
    parser.add_argument("--name", help="override the portable name, for example ads-2027")
    parser.add_argument("--client", required=True,
                        choices=("generic", "vscode", "claude", "entry", "codex", "pi", "deepseek"))
    args = parser.parse_args(argv)
    try:
        configuration = json.loads(args.config.read_text(encoding="utf-8"))
        if not isinstance(configuration, dict):
            raise ValueError("The setup configuration must be a JSON object")
        name, launch = select_server(configuration, args.server)
        if args.name is not None:
            name = server_name(args.name)
        print(render(name, launch, args.client), end="")
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
