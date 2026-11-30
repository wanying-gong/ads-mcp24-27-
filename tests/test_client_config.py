"""Client snippets preserve a real launch definition and remain literal data."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import client_config


class ClientConfiguration(unittest.TestCase):
    def setUp(self):
        self.launch = {"command": '/opt/ADS MCP/bin/server', "args": ["--home", '/tmp/a "quoted" home'],
                       "env": {"HPEESOF_DIR": "/opt/ADS2027", "PYTHONPATH": "/opt/dependencies",
                               "LITERAL": "line1\nline2\\with\"quotes 设计🔬"}}
        self.configuration = {"mcpServers": {"ads-650.shp": self.launch}}

    def test_portable_name_and_long_names(self):
        name, _ = client_config.select_server(self.configuration)
        self.assertEqual(name, "ads-650-shp")
        for value in ("ads-641.update2.1", "long-" * 25):
            result = client_config.server_name(value)
            self.assertRegex(result, r"^[A-Za-z0-9_-]{1,32}$")
        self.assertNotEqual(client_config.server_name("a" * 50), client_config.server_name("a" * 49 + "b"))

    def test_json_clients_preserve_launch_and_use_their_own_envelope(self):
        for client in ("generic", "claude", "vscode", "pi"):
            with self.subTest(client=client):
                result = json.loads(client_config.render("ads-2027", self.launch, client))
                entry = result["servers" if client == "vscode" else "mcpServers"]["ads-2027"]
                self.assertEqual({key: entry[key] for key in self.launch}, self.launch)
                self.assertEqual(entry["type"], "stdio")
        self.assertEqual(json.loads(client_config.render("ads-2027", self.launch, "entry"))["env"], self.launch["env"])

    def test_codex_toml_round_trips_quotes_and_newlines(self):
        import tomllib
        result = tomllib.loads(client_config.render("ads-2027", self.launch, "codex"))
        entry = result["mcp_servers"]["ads-2027"]
        self.assertEqual({key: entry[key] for key in self.launch}, self.launch)
        self.assertEqual(entry["tool_timeout_sec"], 300)

    def test_deepseek_overlay_uses_literal_quoted_values(self):
        result = client_config.render("ads-2027", self.launch, "deepseek")
        self.assertTrue(result.startswith("- insert:\n"))
        self.assertIn('serverName: "ads-2027"', result)
        self.assertIn('name: "@deepseek-ai/dsh-mcp-client"', result)
        self.assertIn('"LITERAL": ' + json.dumps(self.launch["env"]["LITERAL"], ensure_ascii=False), result)
        self.assertNotIn("!!js", result)

    def test_ambiguous_or_invalid_profiles_are_rejected(self):
        self.configuration["mcpServers"]["second"] = self.launch
        with self.assertRaisesRegex(ValueError, "multiple"):
            client_config.select_server(self.configuration)
        self.assertEqual(client_config.select_server(self.configuration, "second")[0], "second")
        for entry in ({"url": "https://example.invalid"}, {"command": "server", "args": "--flag"},
                      {"command": "server", "env": {"KEY": None}}):
            with self.assertRaises(ValueError):
                client_config.select_server({"mcpServers": {"test": entry}})


if __name__ == "__main__":
    unittest.main()
