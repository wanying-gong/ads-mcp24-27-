"""Regression tests for the zero-fabrication guide gate.

The gate exists because we shipped fabricated APIs in our own guides once (`db.create_instance`,
`new_sheet`, `docs_summary`) and because it initially reported success for code that raised. These
tests attack the gate itself: each fixture is a guide that *must* be rejected, and one is a guide
that must be accepted. A gate with no negative tests is a gate that decays.

Execution against live ADS is not exercised here (that needs a license and tens of seconds); these
run the static half, which is where the fabrication rules live.
"""

from __future__ import annotations

import contextlib
import io
import pathlib
import sqlite3
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import check_guide_examples as cge  # noqa: E402

REAL_CORPORA = [REPO / "corpus" / "650.shp", REPO / "corpus" / "641.update2.1"]
_FIXTURE_ROOT = tempfile.TemporaryDirectory(prefix="guide-unit-corpora-")
CORPORA = []
for stamp in ("650.shp", "641.update2.1"):
    corpus = pathlib.Path(_FIXTURE_ROOT.name) / stamp
    corpus.mkdir()
    names = ["keysight.ads.de.active_workspace", "keysight.ads.de.LibraryMode.READ_ONLY"]
    if stamp == "650.shp":
        names.append("keysight.ads.de.experimental.DesignBuilder")
    with sqlite3.connect(corpus / "index.db") as db:
        db.execute("CREATE TABLE docs(name TEXT)")
        db.executemany("INSERT INTO docs VALUES (?)", [(name,) for name in names])
    db.close()
    CORPORA.append(corpus)


def tearDownModule():
    _FIXTURE_ROOT.cleanup()


def problems_for(markdown: str, session=None) -> list[str]:
    """Static findings for one page; pass a fake session to include the executed checks."""
    with tempfile.TemporaryDirectory() as tmp:
        md = pathlib.Path(tmp) / "page.md"
        md.write_text(markdown, encoding="utf-8")
        return cge.check_file(md, CORPORA, session)


class CorpusAvailability(unittest.TestCase):
    def test_both_synthetic_corpora_are_present(self):
        # If a corpus goes missing the assertions below would silently pass everything.
        for corpus in CORPORA:
            self.assertTrue((corpus / "index.db").is_file(), f"missing corpus: {corpus}")


class FabricationIsRejected(unittest.TestCase):
    def test_api_missing_from_corpus_in_runnable_block(self):
        # The original failure mode: an API that looks plausible and exists nowhere.
        probs = problems_for(
            "# Title\n\nUse it like this.\n\n"
            "```python\nimport keysight.ads.de as de\nde.not_a_real_api(1)\n```\n"
        )
        self.assertTrue(
            any("not_a_real_api" in p and "not in the corpus" in p for p in probs),
            f"expected a fabrication finding, got {probs}",
        )

    def test_api_missing_from_corpus_in_manual_block(self):
        # A `manual` block is exempt from execution only. Without this rule the block header is
        # a hiding place: everything inside it used to be unchecked.
        probs = problems_for(
            "# Title\n\nShape sketch.\n\n"
            "```python manual\nimport keysight.ads.de as de\nde.hidden_fabrication(1)\n```\n"
        )
        self.assertTrue(
            any("hidden_fabrication" in p for p in probs),
            f"manual block must still be name-checked, got {probs}",
        )

    def test_version_scoped_api_needs_a_marker_in_the_block(self):
        # DesignBuilder is 2027-only; showing it is fine, showing it silently is not.
        bare = problems_for(
            "# Title\n\nSketch.\n\n"
            "```python manual\nfrom keysight.ads.de.experimental import DesignBuilder\n"
            "b = DesignBuilder(design)\n```\n"
        )
        self.assertTrue(any("version" in p for p in bare), f"expected version finding, got {bare}")

        marked = problems_for(
            "# Title\n\nSketch.\n\n"
            "```python manual\nfrom keysight.ads.de.experimental import DesignBuilder  # 2027+\n"
            "b = DesignBuilder(design)\n```\n"
        )
        self.assertTrue(
            all("version" not in p for p in marked),
            f"a version-marked sketch must pass, got {marked}",
        )

    def test_prose_may_name_an_api_only_to_say_it_is_absent(self):
        # The prose exemption is narrow on purpose: a mention must say the thing is not real.
        honest = problems_for(
            "# Title\n\n`de.LibraryMode.READ_WRITE` does not exist; use one of the real "
            "`de.LibraryMode` members instead.\n"
        )
        self.assertTrue(all("READ_WRITE" not in p for p in honest), f"{honest}")

        smuggled = problems_for(
            "# Title\n\nCall `de.LibraryMode.READ_WRITE` to open a library writable.\n"
        )
        self.assertTrue(
            any("READ_WRITE" in p for p in smuggled),
            f"an unhedged mention of a non-existent API must fail, got {smuggled}",
        )

    def test_swallowed_exception_is_warned_about(self):
        # `except Exception` around an API call hides a wrong name from reader and gate alike.
        # It stays a warning rather than a failure — cleanup code legitimately does this — but a
        # warning nobody sees is the same as no warning, so the text is pinned here.
        with tempfile.TemporaryDirectory() as tmp:
            md = pathlib.Path(tmp) / "page.md"
            md.write_text(
                "# Title\n\nRobust code.\n\n"
                "```python\nimport keysight.ads.de as de\n"
                "try:\n    de.active_workspace()\nexcept Exception:\n    pass\n```\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cge.check_file(md, CORPORA, None)
            self.assertIn("catches Exception", buf.getvalue())

    def test_fixed_temporary_path_is_rejected_even_in_failure_examples(self):
        for marker in ("", " manual", " failing"):
            problems = problems_for(
                f'```python{marker}\nimport shutil\nshutil.rmtree("/tmp/my_wrk")\n```\n'
                'Measured: RuntimeError: test\n')
            self.assertTrue(any("fixed /tmp path" in problem for problem in problems))

    def test_unique_owned_temporary_root_is_allowed(self):
        problems = problems_for(
            '```python\nimport tempfile, shutil\n'
            'root = tempfile.mkdtemp(prefix="example_")\nshutil.rmtree(root)\n```\n')
        self.assertFalse(any("fixed /tmp path" in problem for problem in problems))

    def test_failing_block_may_only_use_absent_apis(self):
        # The mirror rule: a block that demonstrates an error must demonstrate a *real* error.
        good = problems_for(
            "# Title\n\nThe message you get:\n\n"
            "```python failing\nfrom keysight.ads.de import not_a_thing\n```\n\n"
            "Measured: `ImportError: cannot import name 'not_a_thing'`.\n"
        )
        self.assertEqual([], good)

        real_api = problems_for(
            "# Title\n\nThe message you get:\n\n"
            "```python failing\nfrom keysight.ads.de import active_workspace\n```\n\n"
            "Measured: `ImportError`.\n"
        )
        # A real API presented as broken cannot be caught statically: a real API *does* raise,
        # which is exactly what a legitimate `failing` block shows (DesignHierarchy(design) raises
        # TypeError and is a real API). Only running it tells the two apart, so that is where the
        # check lives — see the executed half below.
        self.assertEqual([], real_api)

        class Succeeds:
            """A worker that reports success for everything — the block was not really broken."""
            broken = None
            def run(self, code):
                return None

        executed = problems_for(
            "# Title\n\nThe message you get:\n\n"
            "```python failing\nfrom keysight.ads.de import active_workspace\n```\n\n"
            "Measured: `ImportError`.\n",
            session=Succeeds(),
        )
        self.assertTrue(
            any("ran successfully" in p for p in executed),
            f"a 'failing' block that does not fail must be caught by executing it, got {executed}",
        )

        class WrongFailure:
            def run(self, code):
                return "ImportError: required SDK missing"

        wrong = problems_for(
            "```python failing\nimport keysight.ads.de as de\nde.active_workspace()\n```\n"
            "Measured: `RuntimeError: No workspace is open.`\n", session=WrongFailure())
        self.assertTrue(any("expected RuntimeError" in problem for problem in wrong), wrong)

        no_evidence = problems_for(
            "# Title\n\nThe message you get:\n\n"
            "```python failing\nfrom keysight.ads.de import not_a_thing\n```\n\n"
            "That is what happens.\n"
        )
        self.assertTrue(
            any("measured" in p.lower() for p in no_evidence),
            f"a failing block must quote the observed error, got {no_evidence}",
        )


class HonestGuidesPass(unittest.TestCase):
    @unittest.skipUnless(all((path / "index.db").is_file() for path in REAL_CORPORA),
                         "integration: build both local ADS corpora to check shipped guides")
    def test_shipped_guides_are_clean(self):
        # The whole authored corpus must be gate-clean, otherwise the matrix is red for a reason
        # someone will learn to ignore.
        guides = sorted((REPO / "docs_corpus" / "guides").rglob("*.md"))
        self.assertTrue(guides, "no authored guides found")
        for md in guides:
            with self.subTest(guide=str(md.relative_to(REPO))):
                self.assertEqual([], cge.check_file(md, REAL_CORPORA, None))





class InterpreterExceptionEvidence(unittest.TestCase):
    def test_the_gate_records_actual_types_without_a_typed_public_error(self):
        # Ordinary Python only: this tests evidence capture, not ADS functionality.
        namespace = {}

        class PlainErrorClient:
            def tool(self, tool, arguments):
                try:
                    exec(arguments["code"], namespace)
                    payload = {"success": True}
                except Exception as error:
                    payload = {"success": False, "error": str(error), "stderr": ""}
                import json
                return False, json.dumps(payload)

        session = object.__new__(cge.AdsSession)
        session.broken = None
        session.client = PlainErrorClient()
        self.assertTrue(session.run("raise ValueError('example')").startswith("ValueError: example"))
        self.assertTrue(session.run("raise NameError('missing')").startswith("NameError: missing"))
        self.assertIsNone(session.run("guide_value = 41"))
        self.assertIsNone(session.run("assert guide_value + 1 == 42"))

class VersionSelectedExecution(unittest.TestCase):
    def test_cli_executes_the_selected_source_at_the_same_page_path(self):
        import json
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            guides = root / "docs_corpus/guides"
            variant = guides / "variants/602/topic.md"
            variant.parent.mkdir(parents=True)
            canonical = guides / "topic.md"
            canonical.write_text("# Topic\n\n```python\nWRONG_VARIANT = True\n```\n")
            variant.write_text("# Topic 2024\n\n```python\nSELECTED_2024 = True\n```\n")
            (guides / "versions.json").write_text(json.dumps({"schema_version": 1,
                "default_kernels": ["602"], "overrides": {},
                "variants": {"602": {"topic": "variants/602/topic.md"}}}))
            ads = root / "ADS2024"
            (ads / "config").mkdir(parents=True)
            (ads / "config/de_ver.cfg").write_text("VERSION=602.test\n")
            corpus = root / "corpus/602.test"
            corpus.mkdir(parents=True)
            with sqlite3.connect(corpus / "index.db") as connection:
                connection.execute("CREATE TABLE docs(name TEXT)")
            binary = root / "server"
            binary.touch()
            calls = []
            class Session:
                def __init__(self, root): pass
                def run(self, code):
                    if "WRONG_VARIANT" in code: raise AssertionError("wrong source executed")
                    calls.append(code)
                    return None
                def close(self): pass
            with patch.object(cge, "ROOT", root), patch.object(cge, "BIN", binary), \
                 patch.object(cge, "CORPORA", [corpus]), patch.object(cge, "AdsSession", Session), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cge.main(["--ads-root", str(ads), str(canonical)]), 0)
            self.assertTrue(any("SELECTED_2024" in code for code in calls))

    def test_sdk_only_reference_requires_success_in_the_same_full_build(self):
        from types import SimpleNamespace
        source = "# Example\n\n```python\nimport keysight.extra as extra\n```\n"
        matching = SimpleNamespace(stamp="650.shp", api_available=lambda ref: ref == "keysight.extra",
                                   run=lambda code: None)
        with tempfile.TemporaryDirectory() as directory:
            page = pathlib.Path(directory) / "example.md"
            page.write_text(source)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cge.check_file(page, [CORPORA[0]], matching), [])
                matching.api_available = lambda ref: False
                self.assertTrue(cge.check_file(page, [CORPORA[0]], matching))
                matching.api_available = lambda ref: True
                matching.stamp = "641.update2.1"
                self.assertTrue(cge.check_file(page, [CORPORA[0]], matching))


if __name__ == "__main__":
    unittest.main()
