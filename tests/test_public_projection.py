"""A projection check must preserve failing subprocess evidence and reject empty runs."""

from pathlib import Path
import contextlib
import io
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import verify_public_projection as projection


class PublicProjectionTests(unittest.TestCase):
    def test_child_failure_is_not_a_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "child.log"
            with self.assertRaisesRegex(RuntimeError, "failed.*7"):
                projection.check_step(
                    [
                        sys.executable,
                        "-c",
                        "print('failure evidence');raise SystemExit(7)",
                    ],
                    root,
                    {},
                    log,
                )
            self.assertIn("failure evidence", log.read_text())

    def test_zero_test_success_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(
                projection, "stage_source", return_value=[Path("README.md")]
            ), patch.object(
                projection,
                "check_step",
                return_value="Ran 0 tests\nOK\ntest result: ok. 0 passed",
            ):
                with self.assertRaisesRegex(RuntimeError, "no measurable tests"):
                    projection.verify(root, root / "report.json", root / "target")

    def test_main_saves_a_failure_report(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "failure.json"
            with patch.object(
                projection, "verify", side_effect=RuntimeError("private module leaked")
            ):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(projection.main(["--report", str(report)]), 1)
            self.assertIn("private module leaked", report.read_text())
