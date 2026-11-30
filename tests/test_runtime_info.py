"""Capabilities reflect available objects, including missing newer APIs."""

from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compat/ads_mcp_repl"))
from runtime_info import describe


class RuntimeInfo(unittest.TestCase):
    def test_missing_apis_are_reported_without_inventing_support(self):
        report = describe({"de": SimpleNamespace(version=lambda: 641)})
        self.assertEqual(report["ads_kernel"], "641")
        self.assertFalse(any(report["api_present"].values()))

    def test_newer_builder_is_reported_only_when_it_is_present(self):
        de = SimpleNamespace(version=lambda: 650, experimental=SimpleNamespace(DesignBuilder=type))
        self.assertTrue(describe({"de": de})["api_present"]["design_builder"])
        de.experimental = SimpleNamespace()
        self.assertFalse(describe({"de": de})["api_present"]["design_builder"])
