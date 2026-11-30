"""Release boundaries: reproducible metadata, complete licence texts and prose-free fixtures."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from archive_utils import write_tar, write_zip
from package_release import license_inputs


class ArchiveMetadata(unittest.TestCase):
    def test_archives_ignore_host_timestamps_and_identities(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "0"}):
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            page = source / "README.md"
            page.write_text("project text\n")
            first, second = root / "one.tar.gz", root / "two.tar.gz"
            write_tar(source, first, "source")
            os.utime(page, (900000000, 900000000))
            write_tar(source, second, "source")
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with tarfile.open(first) as archive:
                self.assertEqual({(m.uid, m.gid, m.uname, m.gname, m.mtime)
                                  for m in archive.getmembers()}, {(0, 0, "", "", 0)})
            first, second = root / "one.zip", root / "two.zip"
            write_zip(source, first, "source")
            os.utime(page, (1200000000, 1200000000))
            write_zip(source, second, "source")
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with zipfile.ZipFile(first) as archive:
                self.assertEqual(archive.infolist()[0].date_time, (1980, 1, 1, 0, 0, 0))


class DependencyLicences(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.crate = self.root / "crate"
        self.crate.mkdir()
        (self.root / "distribution/licenses").mkdir(parents=True)
        (self.root / "distribution/license-overrides.json").write_text("{}")
        self.package = {"name": "example", "version": "1.0", "license": "MIT",
                        "manifest_path": str(self.crate / "Cargo.toml"), "license_file": None}

    def test_lowercase_licences_and_notices_are_retained(self):
        for name in ("license-mit", "license-apache-2.0", "NOTICE"):
            (self.crate / name).write_text("test fixture licence or attribution\n")
        self.assertEqual({p.name for p in license_inputs(self.package, self.root)},
                         {"license-mit", "license-apache-2.0", "NOTICE"})

    def test_notice_without_licence_cannot_pass(self):
        (self.crate / "NOTICE").write_text("attribution only")
        with self.assertRaisesRegex(RuntimeError, "No reviewed licence"):
            license_inputs(self.package, self.root)

    def test_override_is_version_specific_and_hash_checked(self):
        path = self.root / "distribution/licenses/example.txt"
        path.write_text("reviewed full licence fixture")
        record = {"license": "MIT", "file": "distribution/licenses/example.txt",
                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                  "source": "https://example.invalid/licence"}
        (self.root / "distribution/license-overrides.json").write_text(json.dumps({"example-1.0": record}))
        self.assertEqual(license_inputs(self.package, self.root), [path])
        path.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "integrity"):
            license_inputs(self.package, self.root)
        self.package["version"] = "2.0"
        with self.assertRaisesRegex(RuntimeError, "No reviewed licence"):
            license_inputs(self.package, self.root)


class StructuralResultFixture(unittest.TestCase):
    def test_tool_fixture_uses_only_synthetic_string_values(self):
        fixture = json.loads((ROOT / "tests/golden/tool_texts.json").read_text())
        self.assertNotIn("_captured_from", fixture)
        def check(value):
            if isinstance(value, dict):
                for child in value.values(): check(child)
            elif isinstance(value, list):
                for child in value: check(child)
            elif isinstance(value, str):
                self.assertEqual(value, "example")
        for case in fixture["cases"].values():
            self.assertNotIn("text", case)
            self.assertTrue(case["shape"])
            check(case["shape"])
