"""Opt-in comparison against a user's local official documentation service."""

import os
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from setup_runtime import ads_environment
from verify_protocol_matrix import Pipe


@unittest.skipUnless(os.environ.get("ADS_MCP_RUN_NATIVE_DOCS_TESTS") == "1",
                     "set ADS_MCP_RUN_NATIVE_DOCS_TESTS=1 for the installed native docs comparison")
class NativeDocumentation(unittest.TestCase):
    def test_native_content_and_envelopes_are_returned_unchanged(self):
        root = Path(os.environ.get("HPEESOF_DIR", "/usr/local/ADS2027"))
        suffix = ".exe" if os.name == "nt" else ""
        if not (root / f"bin/ads-mcp{suffix}").is_file() or not (root / "mcp/de/manifest.bin").is_file():
            self.skipTest("selected installation has no native MCP documentation service")
        with tempfile.TemporaryDirectory(prefix="native-docs-") as directory:
            env = ads_environment(root, Path(directory))
            for key in ("ADS_MCP_CORPUS", "ADS_MCP_TARGET_VERSION", "ADS_MCP_NO_DOCS"):
                env.pop(key, None)
            env["ADS_MCP_DOCS_BACKEND"] = "native"
            ours = Pipe([str(ROOT / f"mcp/target/debug/ads-mcp-classic{suffix}"), "--home", directory], env, "adapter")
            stock = Pipe([str(root / f"bin/ads-mcp{suffix}")], env, "native")
            try:
                ours.initialize()
                stock.initialize()
                for name, arguments in (("search_docs", {"query": "workspace"}),
                                        ("get_docs", {"path": ""}),
                                        ("get_docs", {"path": "getting-started/execution-modes"})):
                    request = {"name": name, "arguments": arguments}
                    left = ours.request("tools/call", request, timeout=60)
                    right = stock.request("tools/call", request, timeout=60)
                    self.assertIn("result", left)
                    self.assertEqual(left["result"], right["result"], (name, arguments))
                    self.assertFalse(left["result"].get("isError"))
                    payload = json.loads(left["result"]["content"][0]["text"])
                    if name == "search_docs":
                        self.assertIsInstance(payload, list)
                        self.assertTrue(payload)
                    else:
                        self.assertNotIn("error", payload)
                        self.assertEqual(payload["kind"], "category" if not arguments["path"] else "guide")
            finally:
                for pipe in (ours, stock):
                    pipe.close()
                    for stream in (pipe.proc.stdin, pipe.proc.stdout, pipe.proc.stderr):
                        if stream:
                            stream.close()
