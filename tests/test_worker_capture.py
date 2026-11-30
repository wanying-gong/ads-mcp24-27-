"""Output and exception contract tests; these do not claim to exercise the ADS SDK."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compat/ads_mcp_repl"))
import worker


class ExecutionCapture(unittest.TestCase):
    def test_default_capture_preserves_output_beyond_the_previous_limit(self):
        with patch.object(worker, "OUTPUT_LIMIT", None):
            capture = worker.Capture()
            capture.write("界" * 1_000_001)
            self.assertEqual(capture.getvalue(), "界" * 1_000_001)

    def test_an_explicit_budget_marks_only_actual_truncation(self):
        with patch.object(worker, "OUTPUT_LIMIT", 3):
            capture = worker.Capture()
            self.assertEqual(capture.write("中文A"), 3)
            self.assertEqual(capture.getvalue(), "中文A")
            self.assertEqual(capture.write("more"), 4)
            self.assertEqual(capture.getvalue(), "中文A\n[output truncated]\n")

    def test_remote_execution_matches_plain_exception_and_output_contract(self):
        namespace = {}
        exec(worker._REMOTE_EXECUTOR, namespace)
        run = namespace["__ads_mcp_run"]
        self.assertEqual(run("print('before'); raise ValueError('message')"),
                         (False, "before\n", "", "message"))
        self.assertEqual(run("raise ValueError()"), (False, "", "", ""))
        self.assertEqual(run("print(42)"), (True, "42\n", "", None))


if __name__ == "__main__":
    unittest.main()
