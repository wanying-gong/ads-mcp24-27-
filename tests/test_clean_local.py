"""Local maintenance must not remove installed executables or private evidence."""

from contextlib import redirect_stdout
import io
import json
import os
import time
from unittest.mock import patch
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import clean_local


class LocalCleanupFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.keep = [
            "mcp/Cargo.toml",
            "distribution/source-files.txt",
            "mcp/target/debug/ads-mcp-classic",
            "mcp/target/release/ads-mcp-classic",
            "work/report.json",
            ".local/research/evidence.json",
            "corpus/build/index.db",
            "work/runtime-dependencies/rpyc/__init__.py",
        ]
        self.caches = [
            "mcp/target/debug/deps/cache",
            "mcp/target/release/build/cache",
            "tools/__pycache__/cache.pyc",
        ]
        for relative in self.keep + self.caches:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("retain identity")

    def run_cleanup(self, *args):
        with redirect_stdout(io.StringIO()):
            return clean_local.main(["--root", str(self.root), *args])


class LocalCleanup(LocalCleanupFixture):
    def test_preview_does_not_delete_anything(self):
        self.assertEqual(self.run_cleanup(), 0)
        for relative in self.keep + self.caches:
            self.assertTrue((self.root / relative).is_file(), relative)

    def test_apply_preserves_executables_dependencies_corpora_and_evidence(self):
        self.assertEqual(self.run_cleanup("--apply"), 0)
        for relative in self.keep:
            self.assertEqual(
                (self.root / relative).read_text(), "retain identity", relative
            )
        for relative in self.caches:
            self.assertFalse((self.root / relative).exists(), relative)

    def test_a_linked_build_directory_aborts_before_any_removal(self):
        outside = self.root / "unrelated"
        outside.mkdir()
        (self.root / "mcp/target/debug/build").symlink_to(
            outside, target_is_directory=True
        )
        with self.assertRaisesRegex(ValueError, "linked cache"):
            clean_local.cache_paths(self.root)
        for relative in self.keep + self.caches:
            self.assertTrue((self.root / relative).is_file(), relative)


class ScratchRetention(LocalCleanupFixture):
    def scratch(self, name, status="PASS", age_days=10):
        path = self.root / "work/engineering" / name
        path.mkdir(parents=True)
        (path / "result.json").write_text(json.dumps({"status": status}))
        (path / "fixture_wrk").mkdir()
        (path / "fixture_wrk/data.bin").write_bytes(b"scratch fixture")
        old = time.time() - age_days * 86400
        for child in sorted(path.rglob("*"), reverse=True):
            os.utime(child, (old, old))
        os.utime(path, (old, old))
        return path

    def test_preview_selects_only_old_successful_runs(self):
        old = self.scratch("gui-old")
        recent = self.scratch("gui-recent", age_days=1)
        failed = self.scratch("gui-failed", status="FAIL")
        unknown = self.scratch("gui-unknown")
        (unknown / "result.json").unlink()
        selected, retained = clean_local.scratch_paths(self.root, 7)
        self.assertEqual(selected, [old])
        self.assertEqual(len(retained), 3)
        self.run_cleanup("--scratch-only", "--scratch-older-than-days", "7")
        self.assertTrue(all(path.exists() for path in (old, recent, failed, unknown)))

    def test_apply_archives_receipt_and_keeps_failure_and_build_caches(self):
        old = self.scratch("gui-old")
        failed = self.scratch("gui-failed", status="FAIL")
        self.run_cleanup("--scratch-only", "--scratch-older-than-days", "7", "--apply")
        self.assertFalse(old.exists())
        self.assertTrue(failed.exists())
        receipts = list((self.root / "work/cleanup-receipts").rglob("*.json"))
        self.assertEqual(len(receipts), 1)
        self.assertEqual(json.loads(receipts[0].read_text())["status"], "PASS")
        for name in self.caches:
            self.assertTrue((self.root / name).exists())

    def test_new_child_activity_and_live_process_are_retained(self):
        active = self.scratch("gui-active")
        (active / "fixture_wrk/data.bin").write_text("recent write")
        old = self.scratch("gui-live")
        with patch.object(clean_local, "in_use", return_value=True):
            selected, _ = clean_local.scratch_paths(self.root, 7)
        self.assertEqual(selected, [])
        self.assertTrue(active.exists() and old.exists())

    def test_pinned_failed_and_linked_receipts_are_retained(self):
        pinned = self.scratch("gui-pinned")
        (pinned / ".keep").touch()
        linked = self.scratch("gui-linked")
        (linked / "result.json").unlink()
        (linked / "result.json").symlink_to(self.root / "work/report.json")
        selected, _ = clean_local.scratch_paths(self.root, 0)
        self.assertEqual(selected, [])

    def test_live_recorded_pid_is_retained(self):
        self.assertTrue(
            clean_local.in_use(self.root, [{"session": {"pid": os.getpid()}}])
        )

    def test_linked_archive_refuses_removal(self):
        old = self.scratch("gui-old")
        archive = self.root / "work/cleanup-receipts"
        archive.symlink_to(self.root / "untouched", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "linked cleanup"):
            clean_local.preserve_receipts(self.root, [old])
        self.assertTrue(old.exists())
