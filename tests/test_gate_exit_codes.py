"""Test pass, failure and skip exit codes for verification commands."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock, patch
import io
import pathlib
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import verify_search_ranking as ranking
import verify_cancellation as vcanc  # noqa: E402
import verify_feature_parity as vfp  # noqa: E402
import verify_local_session as vls  # noqa: E402
import verify_lost_session as vlo  # noqa: E402
import verify_protocol_matrix as vpm  # noqa: E402
import verify_rust_server as vrs  # noqa: E402


def run(main, argv) -> tuple[int, str]:
    saved = sys.argv
    sys.argv = [sys.argv[0], *argv]
    buf = io.StringIO()
    try:
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(
                io.StringIO()
            ):
                rc = main()
        except SystemExit as exc:  # argparse / raise SystemExit(int)
            rc = exc.code if isinstance(exc.code, int) else 90
        except BaseException as exc:  # noqa: BLE001 - a crash is not a green either
            buf.write(f"\n{type(exc).__name__}: {exc}\n")
            rc = 91
    finally:
        sys.argv = saved
    return rc, buf.getvalue()


HARNESS_MODULES = (vls, vlo, vfp, vrs)


class EmptyResultSetIsNeverAPass(unittest.TestCase):
    """The guard the four harnesses used to lack, tested on the real function they now share."""

    def test_empty_results_exits_one(self):
        for mod in HARNESS_MODULES:
            with self.subTest(module=mod.__name__):
                saved = list(mod.RESULTS)
                mod.RESULTS.clear()
                try:
                    rc, out = _capture(mod, "kind")
                finally:
                    mod.RESULTS.extend(saved)
                self.assertEqual(
                    1, rc, f"{mod.__name__} exited {rc} with nothing checked:\n{out}"
                )
                self.assertIn("FAIL", out)
                self.assertIn("empty result set", out)

    def test_one_failure_exits_one(self):
        for mod in HARNESS_MODULES:
            with self.subTest(module=mod.__name__):
                saved = list(mod.RESULTS)
                mod.RESULTS.clear()
                mod.RESULTS.append((True, "ok"))
                mod.RESULTS.append((False, "broken"))
                try:
                    rc, out = _capture(mod, "kind")
                finally:
                    mod.RESULTS.extend(saved)
                self.assertEqual(1, rc, out)
                self.assertIn("FAILED: broken", out)

    def test_all_green_exits_zero(self):
        # Positive control: the guard must not be a permanent red.
        for mod in HARNESS_MODULES:
            with self.subTest(module=mod.__name__):
                saved = list(mod.RESULTS)
                mod.RESULTS.clear()
                mod.RESULTS.append((True, "ok"))
                try:
                    rc, out = _capture(mod, "kind")
                finally:
                    mod.RESULTS.extend(saved)
                self.assertEqual(0, rc, out)
                self.assertIn("1/1", out)


def _capture(mod, kind: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mod.final_verdict(kind)
    return rc, buf.getvalue()


class MissingPrerequisitesExitSeventySeven(unittest.TestCase):
    def test_local_session_without_an_ads_install(self):
        rc, out = run(
            vls.main,
            ["--ads-root", "/nonexistent/ads-root", "--binary", "/nonexistent/binary"],
        )
        self.assertEqual(77, rc, f"an environment skip must not be exit 0:\n{out}")
        self.assertIn("SKIPPED:", out)
        self.assertNotIn("headless checks passed", out)

    def test_lost_session_without_the_provider_interpreter(self):
        rc, out = run(
            vlo.main,
            [
                "--provider-python",
                "/nonexistent/python3",
                "--binary",
                "/nonexistent/binary",
            ],
        )
        self.assertEqual(77, rc, f"the provider-less run measured nothing:\n{out}")
        self.assertIn("SKIPPED:", out)
        self.assertNotIn("session-loss checks passed", out)

    def test_cancellation_without_a_session_registry(self):
        home = pathlib.Path(tempfile.mkdtemp(prefix="ads-nosess-"))
        rc, out = run(vcanc.main, ["--session", "1", "--home", str(home)])
        self.assertEqual(77, rc, out)
        self.assertIn("SKIPPED:", out)
        self.assertNotIn("invariants held", out)

    def test_a_missing_build_is_a_loud_two_not_a_seventy_seven(self):
        # A missing binary is our own bug (cargo build was skipped), not an environment skip;
        # keeping it distinct from 77 stops "you forgot to build" from being blessed as N/A.
        rc, _ = run(vrs.main, ["--binary", "/nonexistent/ads-mcp-classic"])
        self.assertEqual(2, rc)
        rc, _ = run(vfp.main, ["--binary", "/nonexistent/ads-mcp-classic"])
        self.assertEqual(2, rc)


class ProtocolMatrixHasCasesToRun(unittest.TestCase):
    def test_case_list_is_not_empty(self):
        # `main` prints "0 protocol cases behaved as specified" and returns 77 when this is empty;
        # the assertion here is the earlier tripwire that the case table did not silently vanish.
        self.assertTrue(vpm.CASES, "the protocol case table is empty")

    def test_every_case_declares_an_expectation(self):
        for case in vpm.CASES:
            with self.subTest(case=case.name):
                self.assertTrue(
                    case.expect or case.expect_ours, f"{case.name} asserts nothing"
                )


class SearchJudgmentsRejectFalseGreens(unittest.TestCase):
    def test_only_exact_document_ids_match(self):
        self.assertIsNone(
            ranking.rank([{"name": "example.ParamCache"}], ["example.Param"])
        )
        self.assertEqual(
            2,
            ranking.rank(
                [{"name": "example.ParamCache"}, {"name": "example.Param"}],
                ["example.Param"],
            ),
        )

    def test_unexpected_absence_and_stale_exemptions_fail(self):
        with self.assertRaisesRegex(ValueError, "Unresolved judgment"):
            ranking.Case("test", ("example.Class",)).resolve(set(), {}, "build")
        case = ranking.Case("test", ("example.Class",), ("build",), "Absent reference")
        self.assertEqual([], case.resolve(set(), {}, "build"))
        with self.assertRaisesRegex(ValueError, "Stale missing-target"):
            case.resolve({"example.Class"}, {}, "build")

    def test_a_guide_does_not_prove_its_unavailable_api_exists(self):
        case = ranking.Case(
            "test",
            ("guide", "example.NewClass"),
            ("old",),
            "New class absent",
            requires=("example.NewClass",),
        )
        self.assertEqual([], case.resolve({"guide"}, {}, "old"))
        with self.assertRaisesRegex(ValueError, "Stale missing-target"):
            case.resolve({"guide", "example.NewClass"}, {}, "old")

    def test_mcp_errors_and_malformed_replies_are_not_empty_results(self):
        client = Mock()
        for reply, error in [
            ((True, "broken"), RuntimeError),
            ((False, "{}"), ValueError),
            ((False, '[{"name":"incomplete"}]'), ValueError),
            ((False, "not JSON"), ValueError),
        ]:
            with self.subTest(reply=reply):
                client.tool.return_value = reply
                with self.assertRaises(error):
                    ranking.hits_of(client, "test")
        client.tool.return_value = (False, "No results found for 'test'.")
        self.assertEqual([], ranking.hits_of(client, "test"))

    def test_known_build_cannot_fall_back_to_another_namespace(self):
        with self.assertRaisesRegex(ValueError, "calibrated design namespace"):
            ranking.context_for({"keysight.ads.de.db_uu.Design"}, ranking.V24)

    def test_absence_is_separate_from_measured_success_and_empty_table_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            corpus = pathlib.Path(directory)
            with contextlib.closing(sqlite3.connect(corpus / "index.db")) as db, db:
                db.executescript(
                    "CREATE TABLE meta(key TEXT,value TEXT); CREATE TABLE docs(name TEXT);"
                )
                db.execute("INSERT INTO meta VALUES('ads_version','synthetic')")
                db.execute("INSERT INTO docs VALUES('example.Present')")
            args = SimpleNamespace(ours=corpus / "binary", stock=False, show=False)
            client = Mock()
            client.tool.side_effect = lambda tool, data: (
                (False, "body")
                if tool == "get_docs"
                else (
                    False,
                    json.dumps(
                        [{"name": "example.Present", "path": "present", "score": 1}]
                    ),
                )
            )
            cases = (
                ranking.Case("present", ("example.Present",)),
                ranking.Case(
                    "absent", ("example.Absent",), ("synthetic",), "No reference"
                ),
            )
            with patch.object(ranking, "CASES", cases), patch.object(
                ranking, "McpClient", return_value=client
            ), contextlib.redirect_stdout(io.StringIO()):
                result = ranking.evaluate(args, corpus)
            self.assertEqual(1, result["top1"])
            self.assertEqual(1, len(result["cases"]))
            self.assertEqual(1, len(result["unavailable"]))
            self.assertFalse(result["failures"])
            with patch.object(ranking, "CASES", ()), self.assertRaisesRegex(
                ValueError, "table is empty"
            ):
                ranking.evaluate(args, corpus)


if __name__ == "__main__":
    unittest.main()
