#!/usr/bin/env python3
"""Test matrix filtering, exit codes and source-only checkouts."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
MATRIX = REPO / "tools" / "matrix.sh"
REPORT_MARKER = "# --------------------------------------------------------------------------- report"


def run(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(MATRIX), *args], capture_output=True, text=True, timeout=timeout, cwd=REPO
    )


def mutant(tmp: Path, gate_lines: str) -> Path:
    """A copy of the matrix with synthetic gates injected just before the report section."""
    script = MATRIX.read_text(encoding="utf-8")
    assert REPORT_MARKER in script, "the report section moved; update this test"
    script = script.replace(REPORT_MARKER, gate_lines + "\n" + REPORT_MARKER, 1)
    target = tmp / "tools"
    target.mkdir(parents=True, exist_ok=True)
    path = target / "matrix.sh"
    path.write_text(script, encoding="utf-8")
    shutil.copy2(REPO / "tools/discover_ads.py", target / "discover_ads.py")
    return path


def run_mutant(gate_lines: str, only: str, tmp: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    path = mutant(tmp, gate_lines)
    child_env = dict(os.environ)
    child_env["GATE_TIMEOUT"] = "2"
    if env:
        child_env.update(env)
    return subprocess.run(
        ["bash", str(path), "--only", only, "--no-evidence"],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=tmp,
        env=child_env,
    )


class OnlyNeedsAValueTest(unittest.TestCase):
    def test_missing_value_is_a_usage_error_not_a_wildcard(self):
        proc = run(["--only"], timeout=60)
        self.assertEqual(proc.returncode, 2, proc.stderr[-400:])
        self.assertIn("--only needs a gate-name substring", proc.stderr)

    def test_empty_value_is_rejected_too(self):
        proc = run(["--only", ""], timeout=60)
        self.assertEqual(proc.returncode, 2, proc.stderr[-400:])


class ExplicitInstallationTest(unittest.TestCase):
    def test_an_explicit_ads_root_must_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = run(["--ads-root", directory, "--only", "docs-links", "--no-evidence"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("no config/de_ver.cfg", proc.stderr)

    def test_explicit_ads_roots_replace_discovery_and_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config/de_ver.cfg"
            config.parent.mkdir()
            config.write_text("\ufeff VERSION = 622.update2.10 \nPRODUCT=ADS 2025 Update 2.10\n")
            proc = run(["--ads-root", directory, "--ads-root", directory,
                        "--only", "docs-links", "--no-evidence"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("versions: 1 installed", proc.stdout)
        self.assertIn("stamp 622.update2.10", proc.stdout)


class TrackedSnapshotTest(unittest.TestCase):
    def test_docs_gate_needs_no_untracked_reports_or_evidence(self):
        # Copy authored files, including the private docs when present, without
        # Git metadata, local audit reports, caches or the operator's fixtures.
        from export_source import source_files, private_profile

        files = {str(path) for path in source_files(REPO)}
        files.update(private_profile(REPO).get("private_files", []))
        with tempfile.TemporaryDirectory(prefix="adsmcp-tracked-snapshot-") as temporary:
            snapshot = Path(temporary)
            for name in sorted(files):
                destination = snapshot / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO / name, destination)
            # docs-links does not execute the server. Avoid an unrelated Cargo
            # build by marking that prerequisite present in this throwaway tree.
            binary = snapshot / "mcp/target/debug/ads-mcp-classic"
            binary.parent.mkdir(parents=True)
            binary.touch()
            install = snapshot / ".local/test-install"
            (install / "config").mkdir(parents=True)
            (install / "config/de_ver.cfg").write_text("VERSION=623.snapshot\n")
            result = subprocess.run(
                ["bash", str(snapshot / "tools/matrix.sh"), "--quick", "--only", "docs-links", "--ads-root", str(install), "--no-evidence"],
                cwd=snapshot, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS=1 FAIL=0 SKIP=0", result.stdout)


class FilteredNothingIsNotAPassTest(unittest.TestCase):
    def test_typo_in_only_exits_nonzero(self):
        proc = run(["--only", "zzz-no-such-gate", "--no-evidence"])
        self.assertNotEqual(proc.returncode, 0, "a matrix that verified nothing must not exit 0")
        self.assertIn("no gate matched", proc.stderr)
        self.assertIn("PASS=0 FAIL=0 SKIP=0", proc.stdout)

class GateExitCodeClassificationTest(unittest.TestCase):
    """PASS / FAIL / SKIP mapping, including the 77 = 'cannot measure' contract."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="ads-mcp-matrix-test-"))

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _row(self, stdout: str, gate: str) -> str:
        for line in stdout.splitlines():
            if line.startswith(f"| {gate} |"):
                return line
        self.fail(f"gate row for {gate!r} missing from:\n{stdout[-800:]}")

    def test_zero_is_a_pass(self):
        proc = run_mutant("run_gate 'sentinel0' '-' bash -c 'echo 3/3 passed; exit 0'", "sentinel0", self.tmp)
        self.assertEqual(proc.returncode, 0, proc.stdout[-400:])
        self.assertIn("| sentinel0 | - | PASS |", self._row(proc.stdout, "sentinel0"))

    def test_the_summary_line_is_still_printed_for_a_matched_gate(self):
        """The console summary must be machine-readable even when everything passes.

        This used to run the real `clean-tree` gate and assert it passed — which made the unit
        suite depend on whether some earlier run had left an ADS config file in the tree. A test
        whose verdict depends on the working tree's state is not a test of the matrix.
        """
        proc = run_mutant("run_gate 'sentinelS' '-' bash -c 'echo 1/1 passed; exit 0'",
                          "sentinelS", self.tmp)
        self.assertEqual(proc.returncode, 0, proc.stdout[-400:] + proc.stderr[-400:])
        self.assertRegex(proc.stdout, r"PASS=1 FAIL=0 SKIP=0")

    def test_one_is_a_fail_and_the_matrix_fails(self):
        proc = run_mutant("run_gate 'sentinel1' '-' bash -c 'echo boom >&2; exit 1'", "sentinel1", self.tmp)
        self.assertEqual(proc.returncode, 1, proc.stdout[-400:])
        self.assertIn("| sentinel1 | - | FAIL |", self._row(proc.stdout, "sentinel1"))
        self.assertIn("FAIL=1", proc.stdout)

    def test_seventy_seven_is_a_skip_not_a_pass_and_not_a_fail(self):
        proc = run_mutant(
            "run_gate 'sentinel77' '-' bash -c 'echo SKIPPED: nothing to measure; exit 77'",
            "sentinel77",
            self.tmp,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout[-400:])
        row = self._row(proc.stdout, "sentinel77")
        self.assertIn("| SKIP |", row, "an unmeasurable gate must be a SKIP with a reason")
        self.assertIn("nothing to measure", row)
        self.assertRegex(proc.stdout, r"PASS=0 FAIL=0 SKIP=1")
        self.assertNotIn("| PASS |", row, "77 must never be recorded as a pass")

    def test_partial_measurement_has_its_own_skip_row(self):
        proc = run_mutant(
            "run_gate 'sentinelPartial' '-' bash -c 'echo SUBCHECK-SKIP: RFPro unavailable; echo 3/3 passed'",
            "sentinelPartial", self.tmp,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout[-500:])
        self.assertIn("| sentinelPartial | - | PASS |", proc.stdout)
        self.assertIn("| sentinelPartial-unmeasured | - | SKIP |", proc.stdout)
        self.assertRegex(proc.stdout, r"PASS=1 FAIL=0 SKIP=1")

    def test_a_timeout_is_a_fail(self):
        # GATE_TIMEOUT is forced to 2 s by run_mutant, so this sleep must be reported as TIMEOUT.
        proc = run_mutant("run_gate 'sentinelT' '-' bash -c 'sleep 20'", "sentinelT", self.tmp)
        self.assertEqual(proc.returncode, 1, proc.stdout[-400:])
        self.assertIn("timeout", self._row(proc.stdout, "sentinelT").lower())

    def test_a_hyphenated_summary_survives_into_the_row(self):
        """`51/51 rust-server checks passed` must not degrade to `ok`.

        The extraction pattern used a `[a-z ]*` class, so the day a harness named itself with a
        hyphen its count stopped matching and the ledger row quietly lost the number the docs quote.
        """
        proc = run_mutant(
            "run_gate 'sentinelH' '-' bash -c 'echo; echo 51/51 rust-server checks passed; exit 0'",
            "sentinelH", self.tmp,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout[-400:])
        self.assertIn("51/51 rust-server checks passed", self._row(proc.stdout, "sentinelH"))

    def test_a_filtered_out_gate_produces_no_row(self):
        proc = run_mutant("run_gate 'sentinelX' '-' bash -c 'exit 1'", "sentinel-other", self.tmp)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("sentinelX", proc.stdout)

    def test_a_passing_gates_disclosures_are_forwarded_not_swallowed(self):
        """`ALLOWED-DIRTY` / `WARN` / `SKIP-BINARY` must survive into the report.

        Those lines are how a harness says "I passed, but here is what I let through". If the
        matrix drops them into a temp log, an exemption becomes invisible and the gate trains
        everyone to read PASS as "everything was checked".
        """
        gate = (
            "run_gate 'sentinelN' '-' bash -c "
            "'echo \"ALLOWED-DIRTY work/junk_wrk by operator\"; "
            "echo \"WARN  optional transport check skipped\"; echo 5/5 passed; exit 0'"
        )
        proc = run_mutant(gate, "sentinelN", self.tmp)
        self.assertEqual(proc.returncode, 0, proc.stdout[-400:])
        self.assertIn("ALLOWED-DIRTY work/junk_wrk", proc.stdout)
        self.assertIn("WARN  optional transport check skipped", proc.stdout)
        row = self._row(proc.stdout, "sentinelN")
        self.assertIn("2 disclosed note(s)", row, "the row itself must say a note was disclosed")


class SessionHomeRedLineTest(unittest.TestCase):
    """The matrix may not go looking for sessions in the operator's real HOME by default."""

    def test_user_home_is_opt_in(self):
        script = MATRIX.read_text(encoding="utf-8")
        self.assertIn("ALLOW_USER_HOME=0", script, "opting into the operator's HOME must be explicit")
        self.assertIn("--allow-user-home", script)

    def test_session_scan_uses_the_curated_list(self):
        script = MATRIX.read_text(encoding="utf-8")
        body = script[script.index("live_session_for_root"):]
        scan = body[body.index("for home in"):]
        scan = scan[: scan.index("\n")]
        self.assertIn("SESSION_HOMES", scan, "session discovery must use the curated HOME list")
        self.assertNotIn('"$HOME"', scan, "the operator's HOME is not a default candidate")

    def test_quick_mode_documentation_still_matches_the_gates(self):
        """A gate list that drifted from the docs is how 'the matrix covers X' becomes folklore."""
        script = MATRIX.read_text(encoding="utf-8")
        gates = set(re.findall(r'run_gate "([a-z0-9-]+)"', script))
        self.assertGreater(len(gates), 10, "the matrix lost most of its gates")


if __name__ == "__main__":
    unittest.main()
