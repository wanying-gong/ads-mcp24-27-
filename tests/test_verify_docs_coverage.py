"""Test document coverage checks and response validation."""

from __future__ import annotations

import contextlib
import io
import json
import os
from unittest.mock import patch
import pathlib
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import verify_docs_coverage as vdc  # noqa: E402

_FIXTURES = tempfile.TemporaryDirectory(prefix="coverage-unit-")
CORPUS = pathlib.Path(_FIXTURES.name) / "650.shp"
CORPUS.mkdir()
(CORPUS / "index.db").touch()  # Presence guard only: serve_paths is replaced by controlled answers.
BIN = pathlib.Path(_FIXTURES.name) / "server-placeholder"
BIN.touch()
_ORIGINAL_BIN = vdc.BIN


def setUpModule():
    vdc.BIN = BIN


def tearDownModule():
    vdc.BIN = _ORIGINAL_BIN
    _FIXTURES.cleanup()

PAGES = {
    "api/keysight.ads.de/Workspace": {"kind": None},
    "api/keysight.ads.de": {"kind": "module"},
    "guides/getting-started/ael-bridge": {"kind": "guide"},
}


class ExplicitIndexEnvironment(unittest.TestCase):
    def test_ambient_selected_ads_cannot_redirect_an_explicit_index(self):
        # The real server/corpus integration belongs to the docs-parity matrix gate.
        from verify_docs_parity import index_environment
        with patch.dict(os.environ, HPEESOF_DIR="/different/ADS", ADS_MCP_TARGET_VERSION="different",
                        ADS_MCP_DOCS_BACKEND="native", ADS_MCP_NO_DOCS="1"):
            env = index_environment(CORPUS, pathlib.Path(_FIXTURES.name))
        self.assertNotIn("HPEESOF_DIR", env)
        self.assertNotIn("ADS_MCP_TARGET_VERSION", env)
        self.assertNotIn("ADS_MCP_NO_DOCS", env)
        self.assertEqual("index", env["ADS_MCP_DOCS_BACKEND"])
        self.assertEqual(str(CORPUS.resolve()), env["ADS_MCP_CORPUS"])


def make_spec(pages) -> pathlib.Path:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ads-cov-spec-", dir=_FIXTURES.name))
    spec = {"ads_root": "/usr/local/ADS2027", "ads_version": "2027", "index": {"kind": "category"},
            "n_pages": len(pages) if isinstance(pages, dict) else 0, "pages": pages}
    (tmp / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (tmp / "gaps.json").write_text(json.dumps({CORPUS.name: []}), encoding="utf-8")
    return tmp


def run_main(answers, pages=PAGES, extra=()):
    """Run the gate with `serve_paths` replaced by a fixed answer table."""
    tmp = make_spec(pages)
    saved = vdc.serve_paths
    calls = []

    def fake(corpus, paths):
        calls.append(list(paths))
        return {p: answers.get(p, (False, {"kind": "module", "content": "text"})) for p in paths}

    vdc.serve_paths = fake
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = vdc.main(["--corpus", str(CORPUS), "--spec", str(tmp / "spec.json"),
                           "--gaps", str(tmp / "gaps.json"), *extra])
    finally:
        vdc.serve_paths = saved
    return rc, buf.getvalue(), calls


class EveryRequestFailingIsRed(unittest.TestCase):
    def test_native_error_payloads_with_false_marker_are_not_coverage(self):
        for variant in ("missing", "error"):
            answers = {path: (False,
                f"Page '{path}' not found. Use get_docs(\"\") for the top-level index."
                if variant == "missing" else {"error": "corpus unavailable"})
                for path in list(PAGES) + [""]}
            with self.subTest(variant=variant):
                rc, output, _ = run_main(answers)
                self.assertEqual(rc, 1, output)
                self.assertIn("served 0", output)

    def test_all_jsonrpc_errors_are_not_served(self):
        # The reproduced false green: every official path answers an error / empty body.
        answers = {p: (True, "jsonrpc error -32603: internal error") for p in list(PAGES) + [""]}
        rc, out, calls = run_main(answers)
        self.assertEqual(1, rc, f"a server that fails every request must not PASS:\n{out}")
        self.assertNotIn("PASS: every official page is served", out)
        self.assertIn("FAIL", out)
        self.assertTrue(calls, "the gate must actually have asked the server")

    def test_all_empty_payloads_are_not_served(self):
        answers = {p: (False, "") for p in list(PAGES) + [""]}
        rc, out, _ = run_main(answers)
        self.assertEqual(1, rc, f"empty bodies are misses, not coverage:\n{out}")
        self.assertIn("payload-empty", out)

    def test_empty_dict_payload_is_not_served(self):
        answers = {p: (False, {}) for p in list(PAGES) + [""]}
        rc, out, _ = run_main(answers)
        self.assertEqual(1, rc, out)

    def test_whitespace_text_member_page_is_not_served(self):
        answers = {"api/keysight.ads.de/Workspace": (False, "   \n "),
                   "api/keysight.ads.de": (False, {"kind": "module", "content": "x"}),
                   "guides/getting-started/ael-bridge": (False, {"kind": "guide", "content": "x"}),
                   "": (False, {"kind": "category", "modules": [{"path": "a"}]})}
        rc, out, _ = run_main(answers)
        self.assertEqual(1, rc, f"a member page whose body is whitespace is not served:\n{out}")
        self.assertIn("MISSING api/keysight.ads.de/Workspace", out)


class EmptyOracleIsRed(unittest.TestCase):
    def test_missing_pages_key_fails_before_any_request(self):
        tmp = make_spec({})
        saved = vdc.serve_paths

        def explode(corpus, paths):
            raise AssertionError("the gate asked the server despite having no reference")

        vdc.serve_paths = explode
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = vdc.main(["--corpus", str(CORPUS), "--spec", str(tmp / "spec.json"),
                               "--gaps", str(tmp / "gaps.json")])
        finally:
            vdc.serve_paths = saved
        self.assertEqual(1, rc, f"an empty 'pages' map must fail, not report n=1 served=1:\n{buf.getvalue()}")
        self.assertIn("no usable 'pages' map", buf.getvalue())

    def test_pages_none_fails(self):
        tmp = make_spec(None)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vdc.main(["--corpus", str(CORPUS), "--spec", str(tmp / "spec.json"),
                           "--gaps", str(tmp / "gaps.json")])
        self.assertEqual(1, rc, buf.getvalue())

    def test_write_gaps_refuses_to_bless_a_run_that_served_nothing(self):
        answers = {p: (True, "boom") for p in list(PAGES) + [""]}
        rc, out, _ = run_main(answers, extra=["--write-gaps"])
        self.assertEqual(1, rc, f"recording 'everything is a gap' from a dead server must fail:\n{out}")


class ShapeIsPartOfServed(unittest.TestCase):
    def test_wrong_kind_is_red(self):
        answers = {"api/keysight.ads.de/Workspace": (False, "member text"),
                   "api/keysight.ads.de": (False, {"kind": "category", "modules": [{"p": 1}]}),
                   "guides/getting-started/ael-bridge": (False, {"kind": "guide", "content": "x"}),
                   "": (False, {"kind": "category", "modules": [{"path": "a"}]})}
        rc, out, _ = run_main(answers)
        self.assertEqual(1, rc, f"official kind=module, ours=category must be red:\n{out}")
        self.assertIn("SHAPE", out)

    def test_index_kind_is_checked_against_the_spec_index(self):
        answers = {p: (False, {"kind": "module", "content": "x"}) for p in PAGES}
        answers[""] = (False, {"kind": "module", "content": "x"})
        answers["api/keysight.ads.de"] = (False, {"kind": "module", "content": "x"})
        answers["api/keysight.ads.de/Workspace"] = (False, "member text")
        rc, out, _ = run_main(answers)
        self.assertEqual(1, rc, f"the top-level index must answer kind=category:\n{out}")

    def test_honest_answers_are_green(self):
        # Positive control: the tightened gate still says PASS when everything really is served.
        answers = {"api/keysight.ads.de/Workspace": (False, "the member page body"),
                   "api/keysight.ads.de": (False, {"kind": "module", "content": "x"}),
                   "guides/getting-started/ael-bridge": (False, {"kind": "guide", "content": "x"}),
                   "": (False, {"kind": "category", "modules": [{"path": "a"}]})}
        rc, out, _ = run_main(answers)
        self.assertEqual(0, rc, out)
        self.assertIn("PASS", out)

    def test_ratchet_still_bites(self):
        answers = {"api/keysight.ads.de/Workspace": (False, "body"),
                   "api/keysight.ads.de": (False, {"kind": "module", "content": "x"}),
                   "guides/getting-started/ael-bridge": (False, {"kind": "guide", "content": "x"}),
                   "": (False, {"kind": "category", "modules": [{"path": "a"}]})}
        rc, out, _ = run_main(answers, extra=["--min-served", "999"])
        self.assertEqual(1, rc, f"the ratchet must be able to fail the run:\n{out}")


class ClassifyIsAHonestSplit(unittest.TestCase):
    def test_unanswered_path_counts_as_unserved(self):
        unserved, empty, shape = vdc.classify(PAGES, {}, ["api/keysight.ads.de"])
        self.assertEqual(["api/keysight.ads.de"], unserved)
        self.assertEqual([], empty)
        self.assertEqual([], shape)

    def test_payload_is_empty_covers_every_empty_shape(self):
        for payload in (None, "", "   \n\t ", {}, [], set()):
            self.assertTrue(vdc.payload_is_empty(payload), f"{payload!r} is not empty?")
        for payload in ("body", {"kind": "module"}, ["x"], 0, False):
            self.assertFalse(vdc.payload_is_empty(payload), f"{payload!r} should count as content")


if __name__ == "__main__":
    unittest.main()
