"""Deployment decisions must preserve build identity and reject unavailable runtimes."""

import json
import os
from pathlib import Path
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import setup_runtime


class RuntimeSetup(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "config").mkdir()
        (self.root / "config/de_ver.cfg").write_text("VERSION=641.update2.1\nPRODUCT=Test\n")

    def tearDown(self):
        self.temporary.cleanup()

    def probe(self, report, python=None):
        process = SimpleNamespace(returncode=0, stdout=setup_runtime.PROBE_PREFIX + json.dumps(report), stderr="")
        with patch.object(setup_runtime, "run_probe", return_value=process):
            return setup_runtime.probe_python(python or Path("/selected/python"), self.root, self.root, self.root)

    def test_probe_timeout_stops_its_process_and_reports_environment_checks(self):
        with self.assertRaisesRegex(RuntimeError, "license availability.*retry explicitly"):
            setup_runtime.run_probe([sys.executable, "-c", "import time; time.sleep(30)"],
                                    dict(os.environ), self.root, timeout=0.1)

    def test_existing_license_environment_is_inherited_without_a_preflight(self):
        with patch.dict(os.environ, {"ADS_LICENSE_FILE": "test-only-license-setting"}):
            environment = setup_runtime.ads_environment(self.root, self.root)
        self.assertEqual(environment["ADS_LICENSE_FILE"], "test-only-license-setting")

    def test_missing_required_package_is_not_a_successful_setup(self):
        with self.assertRaisesRegex(RuntimeError, "Required ADS API unavailable"):
            self.probe({"modules": {"keysight.ads.de": {"available": False, "error": "not installed"}}})

    def test_ads_2024_uses_xcb_without_overriding_an_explicit_platform(self):
        (self.root / "config/de_ver.cfg").write_text("VERSION=602.update2.2\nPRODUCT=ADS 2024\n")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(setup_runtime.ads_environment(self.root, self.root)["QT_QPA_PLATFORM"], "xcb")
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "custom"}):
            self.assertEqual(setup_runtime.ads_environment(self.root, self.root)["QT_QPA_PLATFORM"], "custom")

    def test_only_installation_owned_interpreters_are_discovered(self):
        with self.assertRaisesRegex(RuntimeError, "No bundled ADS Python"):
            setup_runtime.bundled_python(self.root)
        fallback = self.root / ".tools/bin/python3"
        fallback.parent.mkdir(parents=True)
        fallback.touch()
        self.assertEqual(setup_runtime.bundled_python(self.root), fallback)
        preferred = self.root / "tools/python/bin/python3"
        preferred.parent.mkdir(parents=True)
        preferred.touch()
        self.assertEqual(setup_runtime.bundled_python(self.root), preferred)

    def test_a_different_ads_build_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "runtime mismatch"):
            self.probe({"modules": {"keysight.ads.de": {"available": True}}, "de_version": "650"})

    def test_sdk_probe_checks_patch_identity_when_available(self):
        report = {"modules": {"keysight.ads.de": {"available": True}}, "de_version": "641"}
        self.assertEqual(self.probe(report, self.root / "tools/python/bin/python3")["build_verification"],
                         "bundled_python_and_kernel")
        with self.assertRaisesRegex(RuntimeError, "Cannot verify the full ADS build"):
            self.probe(report)
        report["de_product_version"] = "Design Environment (*) 641.update2.0 Apr 1 2026 (64-bit)"
        with self.assertRaisesRegex(RuntimeError, "641.update2.0.*641.update2.1"):
            self.probe(report)
        report["de_product_version"] = "Design Environment (*) 641.update2.1 Apr 29 2026 (64-bit)"
        self.assertEqual(self.probe(report)["build_verification"], "full_stamp")

    def test_bom_spacing_and_unknown_patch_use_the_installed_metadata(self):
        cfg = self.root / "config/de_ver.cfg"
        cfg.write_text("\ufeff VERSION = 601.update1.10 \n PRODUCT = ADS 2024 Update 1.10\n")
        self.assertEqual(setup_runtime.installation_metadata(self.root),
                         ("601.update1.10", "ADS 2024 Update 1.10"))
        self.assertEqual(setup_runtime.retired_profiles({"601.update1.9": str(self.root)}), ["601.update1.9"])
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(setup_runtime.ads_environment(self.root, self.root)["QT_QPA_PLATFORM"], "xcb")
        with cfg.open("a") as stream:
            stream.write("VERSION=601.update1.11\n")
        with self.assertRaisesRegex(ValueError, "Conflicting VERSION"):
            setup_runtime.installation_metadata(self.root)
        self.assertEqual(setup_runtime.retired_profiles({"601.update1.9": str(self.root)}), [])

    def test_native_docs_are_reused_without_building_or_copying_a_corpus(self):
        for relative in ("bin/ads-mcp", "mcp/de/manifest.bin"):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        with patch.object(setup_runtime.corpus, "build", side_effect=AssertionError("must not rebuild")):
            report = setup_runtime.prepare_docs(self.root, self.root / "cache", "native")
        self.assertEqual(report["backend"], "native")
        self.assertFalse((self.root / "cache").exists())

    def test_native_requirement_does_not_silently_select_an_index(self):
        with self.assertRaisesRegex(RuntimeError, "No native"):
            setup_runtime.prepare_docs(self.root, self.root / "cache", "native")

    def test_reinstall_preserves_other_servers_and_custom_environment(self):
        path = self.root / "mcp.json"
        key = "ads-641.update2.1"
        original = {"custom": "keep", "mcpServers": {
            "another": {"command": "other"},
            key: {"command": "old", "env": {"HPEESOF_DIR": str(self.root), "CUSTOM": "keep"}}}}
        setup_runtime.atomic_json(path, original)
        result = setup_runtime.merge_configuration(path, key,
            {"command": "new", "env": {"HPEESOF_DIR": str(self.root)}})
        self.assertEqual(result["mcpServers"]["another"], original["mcpServers"]["another"])
        self.assertEqual(result["mcpServers"][key]["env"]["CUSTOM"], "keep")
        self.assertEqual(result["custom"], "keep")

    def test_a_conflicting_server_is_not_overwritten(self):
        path = self.root / "mcp.json"
        original = {"mcpServers": {"ads-build": {"env": {"HPEESOF_DIR": "/another/install"}}}}
        setup_runtime.atomic_json(path, original)
        with self.assertRaisesRegex(ValueError, "another ADS installation"):
            setup_runtime.merge_configuration(path, "ads-build", {"env": {"HPEESOF_DIR": str(self.root)}})
        self.assertEqual(json.loads(path.read_text()), original)

    def test_legacy_names_migrate_without_losing_user_environment(self):
        path = self.root / "mcp.json"
        old = "ads-641.update2.1"
        name = setup_runtime.server_name(old)
        setup_runtime.atomic_json(path, {"mcpServers": {
            old: {"command": "old", "env": {"HPEESOF_DIR": str(self.root), "CUSTOM": "keep"}},
            "unrelated": {"command": "keep-other"}}})
        result = setup_runtime.merge_configuration(path, name,
            {"command": "new", "env": {"HPEESOF_DIR": str(self.root)}}, legacy_key=old)
        self.assertNotIn(old, result["mcpServers"])
        self.assertEqual(result["mcpServers"][name]["env"]["CUSTOM"], "keep")
        self.assertEqual(result["mcpServers"]["unrelated"]["command"], "keep-other")

    def test_uninstall_keeps_other_versions_servers_and_cached_documents(self):
        home = self.root / "home"
        config = home / ".config/ads-mcp"
        roots = [self.root / "ads-a", self.root / "ads-b"]
        stamps = ["641.update2.1", "650.shp"]
        setup_runtime.atomic_json(config / "installations.json", dict(zip(stamps, map(str, roots))))
        for stamp, root in zip(stamps, roots):
            setup_runtime.atomic_json(config / f"mcp-{stamp}.json", {"mcpServers": {
                f"ads-{stamp}": {"env": {"HPEESOF_DIR": str(root)}}, "custom": {"command": "keep"}}})
        cache = home / ".cache/ads-mcp/sentinel"
        cache.parent.mkdir(parents=True)
        cache.write_text("keep cached documents")
        with patch.object(setup_runtime.install_addon, "main", return_value=0) as unregister:
            setup_runtime.uninstall(roots[0], home)
            unregister.assert_not_called()
            setup_runtime.uninstall(roots[1], home)
            unregister.assert_called_once_with(["uninstall", "--home", str(home)])
        self.assertTrue(cache.exists())
        for stamp in stamps:
            self.assertEqual(json.loads((config / f"mcp-{stamp}.json").read_text()),
                             {"mcpServers": {"custom": {"command": "keep"}}})

    def test_failed_addon_removal_can_be_retried(self):
        home = self.root / "home"
        profiles = home / ".config/ads-mcp/installations.json"
        setup_runtime.atomic_json(profiles, {"641": str(self.root)})
        with patch.object(setup_runtime.install_addon, "main", return_value=1):
            with self.assertRaisesRegex(RuntimeError, "unregister"):
                setup_runtime.uninstall(self.root, home)
        self.assertEqual(json.loads(profiles.read_text()), {"641": str(self.root)})
        with patch.object(setup_runtime.install_addon, "main", return_value=0):
            self.assertEqual(setup_runtime.uninstall(self.root, home)["removed"], ["641"])

    def test_setup_prunes_replaced_and_missing_builds_after_success(self):
        root, cache = self.index_fixture()
        home = self.root / "home"
        config = home / ".config/ads-mcp"
        surviving = self.root / "surviving"
        (surviving / "config").mkdir(parents=True)
        (surviving / "config/de_ver.cfg").write_text("VERSION=650.shp-extra\n")
        profiles = {"650.shp": str(root), "602.update2.2": str(self.root / "removed"),
                    "650.shp-extra": str(surviving)}
        for stamp, install in profiles.items():
            name = setup_runtime.server_name(f"ads-{stamp}")
            setup_runtime.atomic_json(config / f"mcp-{stamp}.json", {"mcpServers": {
                name: {"env": {"HPEESOF_DIR": install}}, "unrelated": {"command": "keep"},
            }})
            (config / f"codex-{stamp}-ads.toml").write_text("generated snippet")
            setup_runtime.atomic_json(config / f"setup-{stamp}.json", {})
        setup_runtime.atomic_json(config / "installations.json", profiles)
        setup_runtime.atomic_json(config / "bridge.json", {path: {} for path in profiles.values()})
        python = root / "tools/python/bin/python3"
        python.parent.mkdir(parents=True)
        python.touch()
        binary = self.root / "mcp-binary"
        binary.touch()
        arguments = ["--ads-root", str(root), "--home", str(home), "--cache", str(cache),
                     "--binary", str(binary), "--docs", "index"]
        runtime = {"modules": {"rpyc": {"available": True}}}
        with patch.object(setup_runtime, "ROOT", self.root), \
             patch.object(setup_runtime, "probe_python", return_value=runtime), \
             patch.object(setup_runtime.install_addon, "main", return_value=1) as addon:
            self.assertEqual(setup_runtime.main(arguments), 1)
            self.assertEqual(json.loads((config / "installations.json").read_text()), profiles)
            self.assertTrue((config / "codex-650.shp-ads.toml").exists())
            addon.return_value = 0
            self.assertEqual(setup_runtime.main(arguments), 0)
        self.assertEqual(json.loads((config / "installations.json").read_text()), {
            "641.update2.1": str(root), "650.shp-extra": str(surviving),
        })
        for retired in ("650.shp", "602.update2.2"):
            self.assertFalse((config / f"setup-{retired}.json").exists())
            self.assertFalse((config / f"codex-{retired}-ads.toml").exists())
            self.assertEqual(json.loads((config / f"mcp-{retired}.json").read_text()),
                             {"mcpServers": {"unrelated": {"command": "keep"}}})
        self.assertTrue((config / "codex-650.shp-extra-ads.toml").exists())
        self.assertTrue((cache / "corpus/641.update2.1/index.db").is_file())

    def index_fixture(self):
        installation = self.root / "ads"
        html = installation / "doc/python/de/html/howto"
        html.mkdir(parents=True)
        (html / "one.html").write_text("<html><body><h1>One</h1><p>A usable guide.</p></body></html>")
        (installation / "config").mkdir()
        (installation / "config/de_ver.cfg").write_text("VERSION=641.update2.1\nPRODUCT=Test\n")
        return installation, self.root / "cache"

    def test_missing_pages_or_invalid_receipts_trigger_a_rebuild(self):
        root, cache = self.index_fixture()
        with patch.object(setup_runtime, "ROOT", self.root):
            first = setup_runtime.prepare_docs(root, cache, "index")
            self.assertFalse(first["reused"])
            self.assertTrue(setup_runtime.prepare_docs(root, cache, "index")["reused"])
            corpus = Path(first["corpus"])
            with closing(sqlite3.connect(corpus / "index.db")) as index:
                page = index.execute("SELECT page_file FROM docs LIMIT 1").fetchone()[0]
            (corpus / page).unlink()
            self.assertFalse(setup_runtime.prepare_docs(root, cache, "index")["reused"])
            (corpus / "source.json").write_text("[]")
            self.assertFalse(setup_runtime.prepare_docs(root, cache, "index")["reused"])

    def test_auto_indexes_the_selected_html_even_with_a_native_server(self):
        root, cache = self.index_fixture()
        for relative in ("bin/ads-mcp", "mcp/de/manifest.bin"):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        with patch.object(setup_runtime, "ROOT", self.root):
            report = setup_runtime.prepare_docs(root, cache, "auto")
        self.assertEqual(report["backend"], "index")
        self.assertEqual(report["ads_version"], "641.update2.1")
        self.assertTrue((Path(report["corpus"]) / "index.db").is_file())

    def test_same_size_same_timestamp_manual_update_invalidates_the_cache(self):
        root, cache = self.index_fixture()
        source = root / "doc/python/de/html/howto/one.html"
        original = source.stat()
        with patch.object(setup_runtime, "ROOT", self.root):
            first = setup_runtime.prepare_docs(root, cache, "auto")
            source.write_text(source.read_text().replace("One", "Two"))
            os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
            second = setup_runtime.prepare_docs(root, cache, "auto")
        self.assertEqual(source.stat().st_size, original.st_size)
        self.assertFalse(second["reused"])
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])

    def test_versions_and_removed_manual_pages_do_not_leak_between_indexes(self):
        root, cache = self.index_fixture()
        other = self.root / "other-ads"
        (other / "config").mkdir(parents=True)
        (other / "config/de_ver.cfg").write_text("VERSION=650.shp\nPRODUCT=Test\n")
        newer_html = other / "doc/python/de/html/howto"
        newer_html.mkdir(parents=True)
        (newer_html / "new-api.html").write_text("<h1>New API</h1><p>Available in this build.</p>")
        with patch.object(setup_runtime, "ROOT", self.root):
            old = setup_runtime.prepare_docs(root, cache, "auto")
            new = setup_runtime.prepare_docs(other, cache, "auto")
            retired = root / "doc/python/de/html/howto/one.html"
            retired.unlink()
            (retired.parent / "replacement.html").write_text("<h1>Replacement</h1><p>Current API.</p>")
            updated = setup_runtime.prepare_docs(root, cache, "auto")
            self.assertFalse(updated["reused"])
            self.assertTrue(setup_runtime.prepare_docs(other, cache, "auto")["reused"])
        self.assertNotEqual(old["corpus"], new["corpus"])
        for report, present, absent in ((updated, "replacement.html", "one.html"),
                                         (new, "new-api.html", "replacement.html")):
            with closing(sqlite3.connect(Path(report["corpus"]) / "index.db")) as db:
                names = [row[0] for row in db.execute("SELECT name FROM docs")]
            self.assertTrue(any(present in name for name in names), names)
            self.assertFalse(any(absent in name for name in names), names)

    def test_concurrent_preparation_publishes_once_and_then_reuses(self):
        root, cache = self.index_fixture()
        with patch.object(setup_runtime, "ROOT", self.root), ThreadPoolExecutor(max_workers=2) as executor:
            reports = list(executor.map(lambda _: setup_runtime.prepare_docs(root, cache, "index"), range(2)))
        self.assertEqual(sorted(report["reused"] for report in reports), [False, True])
