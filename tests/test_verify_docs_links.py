"""Tests for tools/verify_docs_links.py's number-reconciliation checks.

Why these tests exist: the gate advertises "docs agree with the repository", but it had two holes
that made that claim false.  It compared counts against *every* historical matrix block (so a
stale 15/15 still matched some old run), and it looked at only two locations (so the quick-reproduce
command block advertised 134 cargo tests for weeks).  A checker that reports PASS while matching
nothing — or while matching the wrong era — is the failure mode these tests pin down.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "verify_docs_links", ROOT / "tools" / "verify_docs_links.py")
vdl = importlib.util.module_from_spec(SPEC)
sys.modules["verify_docs_links"] = vdl
SPEC.loader.exec_module(vdl)


def doc_with(text: str) -> pathlib.Path:
    """A markdown file whose fenced block quotes `text` as a current claim."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ads-docs-claim-"))
    p = tmp / "DOC.md"
    p.write_text("# t\n\n```bash\n" + text + "\n```\n", encoding="utf-8")
    return p


class StaleNumberTest(unittest.TestCase):
    def setUp(self):
        self._files = vdl.markdown_files
        self._green = vdl.latest_green_counts
        vdl.latest_green_counts = lambda: {
            "gui-session": {"18/18"},
            "server-offline": {"51/51"},
            "server-live-provider": {"76/76"},
            "docs-parity": {"38/38", "30/30"},
            "rust-tests": {"156 passed"},
            "python-tests": {"51 tests"},
        }

    def tearDown(self):
        vdl.markdown_files = self._files
        vdl.latest_green_counts = self._green

    def run_on(self, line: str) -> list[str]:
        problems: list[str] = []
        warnings: list[str] = []
        vdl.markdown_files = lambda: [doc_with(line)]
        vdl.check_command_block_claims(problems, warnings)
        return problems

    def test_a_stale_gui_count_is_caught(self):
        # This exact string survived in README for a whole milestone *because* of the
        # all-history comparison; it must now be a problem.
        problems = self.run_on("python3 tools/verify_session.py --ads-root X   # 15/15")
        self.assertTrue(problems, "the checker must reject a stale gui-session count")
        self.assertIn("15/15", problems[0])

    def test_the_current_count_is_accepted(self):
        # Without this control the test above could pass with an always-fail checker.
        self.assertEqual([], self.run_on(
            "python3 tools/verify_session.py --ads-root X   # 18/18"))

    def test_one_harness_may_quote_either_of_its_two_gates(self):
        # verify_rust_server.py runs both the offline and the live-provider scenario;
        # mapping it to one gate alone once accused a correct line.
        self.assertEqual([], self.run_on(
            "python3 tools/verify_rust_server.py   # 离线 51/51，真会话 76/76"))

    def test_an_as_at_marker_exempts_a_historical_number(self):
        self.assertEqual([], self.run_on(
            "python3 tools/verify_session.py   # 当时值 15/15"))

    def test_a_dated_line_is_as_at_by_construction(self):
        # Changelog and milestone rows carry the run date: a number beside a date is a
        # measurement of that day, and history must not be rewritten to look current.
        self.assertEqual([], self.run_on(
            "python3 tools/verify_session.py   # 2026-10-19 验收 15/15"))

    def test_cargo_count_is_checked_against_the_green_run(self):
        self.assertTrue(self.run_on("cd mcp && cargo test    # 期望 134 项全绿"))
        self.assertEqual([], self.run_on("cd mcp && cargo test    # 期望 156 项全绿"))

    def test_unrelated_numbers_are_not_accused(self):
        # An IP/port or an unrelated ratio must not be read as a gate count.
        self.assertEqual([], self.run_on(
            "curl http://127.0.0.1:8080/   # 与门禁计数无关"))

    def test_missing_baseline_warns_only_when_a_command_claims_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            doc = pathlib.Path(directory) / "README.md"
            with patch.object(vdl, "latest_green_counts", return_value={}), \
                 patch.object(vdl, "markdown_files", return_value=[doc]):
                for command, expected_warning in [
                    ("cargo test --workspace", False),
                    ("cargo test --workspace # 期望 200 项", True),
                ]:
                    doc.write_text(f"```bash\n{command}\n```\n")
                    problems, warnings = [], []
                    vdl.check_command_block_claims(problems, warnings)
                    self.assertEqual(bool(warnings), expected_warning)
                    self.assertEqual(problems, [])

    def test_a_concise_gate_table_does_not_require_historical_matrix_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            doc = root / "README.md"
            with patch.object(vdl, "ROOT", root), \
                 patch.object(vdl, "latest_green_counts", return_value={}), \
                 patch.object(vdl, "evidence_counts_by_gate", return_value={}), \
                 patch.object(vdl, "matrix_gate_names", return_value={"rust-tests"}):
                for detail, expected_warning in [("Rust tests", False), ("204 passed", True)]:
                    doc.write_text(f"| rust-tests | {detail} |\n")
                    problems, warnings = [], []
                    vdl.check_result_claims(problems, warnings)
                    self.assertEqual(bool(warnings), expected_warning)
                    self.assertEqual(problems, [])



class LatestGreenBlockTest(unittest.TestCase):
    """The bug that made the whole comparison useless: any historical run satisfied it."""

    def setUp(self):
        self._root = vdl.ROOT

    def tearDown(self):
        vdl.ROOT = self._root

    def write_evidence(self, body: str) -> pathlib.Path:
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="ads-evidence-"))
        (tmp / "docs").mkdir(exist_ok=True)
        (tmp / "docs" / "VALIDATION.md").write_text(body, encoding="utf-8")
        vdl.ROOT = tmp
        return tmp

    def test_only_the_newest_green_run_counts(self):
        self.write_evidence(
            "## Matrix run old\n\n"
            "| gui-session | 650.shp | PASS | 15/15 checks passed |\n\n"
            "PASS=20 FAIL=0 SKIP=2\n\n"
            "## Matrix run new\n\n"
            "| gui-session | 650.shp | PASS | 18/18 checks passed |\n\n"
            "PASS=27 FAIL=0 SKIP=2\n")
        counts = vdl.latest_green_counts()
        self.assertEqual({"18/18"}, counts.get("gui-session"),
                         "must report today's run, not some earlier one")
        self.assertNotIn("15/15", counts.get("gui-session", set()))

    def test_a_red_newest_run_does_not_masquerade_as_truth(self):
        self.write_evidence(
            "## Matrix run green\n\n"
            "| gui-session | 650.shp | PASS | 18/18 checks passed |\n\n"
            "PASS=27 FAIL=0 SKIP=2\n\n"
            "## Matrix run broken\n\n"
            "| gui-session | 650.shp | FAIL | 3/18 checks passed |\n\n"
            "PASS=24 FAIL=3 SKIP=2\n")
        counts = vdl.latest_green_counts()
        self.assertEqual({"18/18"}, counts.get("gui-session"),
                         "the newest *green* run is the baseline; a red run is not reality")


class WorkCitationTest(unittest.TestCase):
    """Citing work/ is fine while it exists; citing a dead artifact is a claim nobody can check."""

    def setUp(self):
        self._root = vdl.ROOT

    def tearDown(self):
        vdl.ROOT = self._root

    def _verdict(self, line: str) -> tuple[list[str], list[str]]:
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="ads-work-cite-"))
        (tmp / "work").mkdir()
        (tmp / "docs").mkdir(exist_ok=True)
        doc = tmp / "docs" / "X.md"
        doc.write_text(line, encoding="utf-8")
        vdl.ROOT = tmp
        problems: list[str] = []
        warnings: list[str] = []
        vdl.check_references([doc], problems, warnings)
        return problems, warnings

    def test_dead_work_citation_is_a_problem(self):
        problems, _ = self._verdict("结论见 work/gone-77.log 的时间戳\n")
        self.assertTrue(any("work/gone-77.log" in p for p in problems),
                        "citing a dead work/ artifact must be a problem, not a shrug")

    def test_transient_work_citation_is_only_a_warning(self):
        # The pid file is transient and is removed after
        # the fix, and the prose says so.
        problems, warnings = self._verdict(
            "旧的 `work/ads-77.pid`(临时件已删)按 display 命名，历史 2026-10-19\n")
        self.assertEqual([p for p in problems if "work/" in p], [],
                         "a declared-transient historical citation must not be a problem")
        self.assertTrue(any("transient work/" in w for w in warnings),
                        "it should still be visible as a warning")

if __name__ == "__main__":
    unittest.main()
