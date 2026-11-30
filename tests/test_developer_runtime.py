"""Developer backports are optional, checked and confined to the current process."""

import contextlib
import importlib
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import run_developer_tests as runtime


class DeveloperRuntimeTests(unittest.TestCase):
    def test_missing_package_differs_from_broken_dependency(self):
        with patch.object(
            importlib,
            "import_module",
            side_effect=ModuleNotFoundError(name="pysqlite3"),
        ):
            with self.assertRaises(runtime.MissingFeature):
                runtime.optional_module("pysqlite3")
        with patch.object(
            importlib,
            "import_module",
            side_effect=ModuleNotFoundError(name="nested_dependency"),
        ):
            with self.assertRaises(ModuleNotFoundError):
                runtime.optional_module("pysqlite3")

    def test_native_modules_are_preferred(self):
        sqlite = SimpleNamespace(__file__="native-sqlite", sqlite_version="test")
        toml = SimpleNamespace(__file__="native-toml")

        def imported(name):
            return {"sqlite3": sqlite, "tomllib": toml}[name]

        with patch.dict(sys.modules), patch.object(
            importlib, "import_module", side_effect=imported
        ), patch.object(runtime, "has_fts5", return_value=True):
            self.assertEqual(runtime.prepare()["sqlite"], "native-sqlite")
            self.assertIs(sys.modules["tomllib"], toml)

    def test_backports_are_probed_before_publication(self):
        native = SimpleNamespace(__file__="native")
        backport = SimpleNamespace(__file__="backport", sqlite_version="test")
        toml = SimpleNamespace(__file__="backport-toml")

        def imported(name):
            if name == "tomllib":
                raise ModuleNotFoundError(name=name)
            return {"sqlite3": native, "pysqlite3": backport, "tomli": toml}[name]

        with patch.dict(sys.modules), patch.object(
            importlib, "import_module", side_effect=imported
        ), patch.object(runtime, "has_fts5", side_effect=[False, True]):
            self.assertEqual(runtime.prepare()["toml"], "backport-toml")
            self.assertIs(sys.modules["sqlite3"], backport)
        with patch.object(
            importlib, "import_module", side_effect=imported
        ), patch.object(runtime, "has_fts5", return_value=False):
            with self.assertRaises(runtime.MissingFeature):
                runtime.prepare()

    def test_missing_capability_is_a_skip_with_installation_hint(self):
        output = io.StringIO()
        with patch.object(
            runtime, "prepare", side_effect=runtime.MissingFeature("FTS5 unavailable")
        ), contextlib.redirect_stdout(output):
            self.assertEqual(runtime.main(["--probe"]), 77)
        self.assertIn("SKIPPED:", output.getvalue())
        self.assertIn("--target", output.getvalue())
