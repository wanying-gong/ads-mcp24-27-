"""Test cancellation results and failure reporting."""

from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import verify_cancellation as vc  # noqa: E402


def verdicts(**named):
    return {k: {"verdict": v, "detail": f"{k} detail"} for k, v in named.items()}


class AnyIncompleteVerdictIsRed(unittest.TestCase):
    def test_error_verdict_is_fatal(self):
        broken = vc.evaluate(verdicts(ours="error"), "ignored")
        self.assertTrue(broken, "an `error` verdict used to be ignored and exit 0")
        self.assertIn("error", broken[0])

    def test_missing_verdict_key_is_fatal(self):
        broken = vc.evaluate({"ours": {"detail": "the probe blew up"}}, "ignored")
        self.assertTrue(broken, "a result without a verdict proves nothing")

    def test_unknown_verdict_is_fatal(self):
        broken = vc.evaluate(verdicts(ours="probably_fine"), "ignored")
        self.assertTrue(broken, "a verdict the gate has never heard of may not be treated as a pass")

    def test_empty_results_is_not_a_pass_from_evaluate(self):
        # `evaluate` alone cannot catch it — `main` refuses to print "invariants held" for nothing,
        # which `MainRefusesToClaimAnInvariantItDidNotTest` covers. This pins the helper's contract.
        self.assertEqual([], vc.evaluate({}, "ignored"))

    def test_closed_and_desync_stay_fatal(self):
        for fatal in vc.FATAL_VERDICTS:
            with self.subTest(verdict=fatal):
                self.assertTrue(vc.evaluate(verdicts(ours=fatal), "ignored"))

    def test_both_binaries_error_is_two_findings(self):
        broken = vc.evaluate(verdicts(ours="error", stock="error"), "ignored")
        self.assertEqual(2, len(broken), broken)


class MeasuredBehaviourIsJudged(unittest.TestCase):
    def test_expected_verdict_is_green(self):
        # Positive control: the gate still says OK when the probe really measured the contract.
        self.assertEqual([], vc.evaluate(verdicts(ours="ignored"), "ignored"))
        self.assertEqual([], vc.evaluate(verdicts(ours="honoured"), "honoured"))
        self.assertEqual([], vc.evaluate(verdicts(ours="suppressed"), "suppressed"))
        self.assertTrue(vc.evaluate(verdicts(ours="suppressed"), "ignored"))

    def test_wrong_but_completed_verdict_is_red(self):
        self.assertTrue(vc.evaluate(verdicts(ours="honoured"), "ignored"))

    def test_silent_divergence_from_stock_is_red(self):
        broken = vc.evaluate(verdicts(ours="honoured", stock="ignored"), "honoured")
        self.assertTrue(any("undocumented divergence" in b for b in broken), broken)

    def test_agreement_with_stock_is_green(self):
        self.assertEqual([], vc.evaluate(verdicts(ours="ignored", stock="ignored"), "ignored"))


class MainRefusesToClaimAnInvariantItDidNotTest(unittest.TestCase):
    def run_main(self, argv):
        saved = sys.argv
        sys.argv = ["verify_cancellation.py", *argv]
        buf = io.StringIO()
        try:
            try:
                with contextlib.redirect_stdout(buf):
                    rc = vc.main()
            except BaseException as exc:  # noqa: BLE001 - a crash is also "did not exit 0"
                rc, _ = 90, buf.write(f"\n{type(exc).__name__}: {exc}\n")
        finally:
            sys.argv = saved
        return rc, buf.getvalue()

    def test_missing_session_registry_is_a_seveny_seven_not_a_zero(self):
        missing_home = pathlib.Path(tempfile.mkdtemp(prefix="ads-nosession-home-"))
        rc, out = self.run_main(["--session", "1", "--home", str(missing_home)])
        self.assertEqual(77, rc, f"no session means nothing was measured; exit must not be 0:\n{out}")
        self.assertIn("SKIPPED:", out)
        self.assertNotIn("invariants held", out)

    def test_sessionless_green_output_is_unreachable(self):
        # Belt and braces: even with a registry present, the probe must run before the success text.
        home = pathlib.Path(tempfile.mkdtemp(prefix="ads-fake-home-"))
        (home / "hpeesof" / "de" / "sessions").mkdir(parents=True)
        rc, out = self.run_main(["--session", "1", "--home", str(home),
                                 "--binary", str(home / "no-such-binary")])
        self.assertNotEqual(0, rc, f"a probe that never ran may not exit 0:\n{out}")
        self.assertNotIn("invariants held", out)


if __name__ == "__main__":
    unittest.main()
