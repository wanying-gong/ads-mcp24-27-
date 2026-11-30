"""Test documentation extraction, indexing and guide selection."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # dataclasses need the module registered
    spec.loader.exec_module(mod)
    return mod


bdc = _load("bdc", ROOT / "tools" / "build_docs_corpus.py")
qc = _load("qc", ROOT / "tools" / "query_corpus.py")

WIDGET_PAGE = """<html><head><title>Widget — ADS documentation</title>
<script>var junk = "SHOULD_NOT_APPEAR";</script></head>
<body><div role="main">
<h1>Widget<a class="headerlink" href="#x"></a></h1>
<dl class="py class"><dt class="sig sig-object py" id="demo.api.Widget">
<span class="sig-prename descclassname">demo.api.</span><span class="sig-name descname">Widget</span><span class="sig-paren">(</span><span class="sig-paren">)</span></dt>
<dd><p>An ADS widget for organizing your work.</p>
<dl class="py property"><dt class="sig sig-object py" id="demo.api.Widget.name">
<span class="sig-name descname">name</span></dt><dd><p>The widget name.</p></dd></dl>
<dl class="py method"><dt class="sig sig-object py" id="demo.api.Widget.rename">
<span class="sig-name descname">rename</span><span class="sig-paren">(</span>new_name: str<span class="sig-paren">)</span> → None</dt>
<dd><p>Rename the widget. Pass an empty string to clear it.</p></dd></dl>
</dd></dl>
<nav class="ks-stickytoc">ONTHISPAGE_NOISE</nav>
</div><footer>FOOTER_NOISE</footer></body></html>"""

GUIDE_PAGE = """<html><head><title>Getting started</title></head><body>
<div role="main"><h1>Getting started</h1>
<p>This guide explains how to create a widget and rename it.</p>
<table><tr><td>rename</td><td>changes the name</td></tr></table>
</div></body></html>"""


def make_inventory(entries: list[tuple[str, str, str, str]]) -> bytes:
    """(name, domain:role, uri, dispname) → objects.inv v2 bytes (Keysight dialect)."""
    header = ("# Sphinx inventory version 2\n# Project: ADS\n# Version: \n"
              "# The remainder of this file is compressed using zlib.\n")
    body = "\n".join(f"{n} {dr} 1 {uri} {disp}" for n, dr, uri, disp in entries)
    return (header + zlib.compress(body.encode())).encode() if isinstance(header, bytes) else \
        (header.encode() + zlib.compress(body.encode()))


class Fixture(unittest.TestCase):
    """Shared tmp corpus: 2 pages + an inventory pointing at member anchors."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="adsdocs-"))
        cls.html = cls.tmp / "doc" / "python" / "de" / "html"
        (cls.html / "pypde" / "docs" / "reference" / "demo" / "_autosummary").mkdir(parents=True)
        (cls.html / "pypde" / "docs" / "guide").mkdir(parents=True)
        (cls.html / "pypde" / "docs" / "reference" / "demo" / "_autosummary"
         / "demo.api.Widget.html").write_text(WIDGET_PAGE, encoding="utf-8")
        (cls.html / "pypde" / "docs" / "guide" / "intro.html").write_text(GUIDE_PAGE, encoding="utf-8")
        (cls.html / "index.html").write_text("<html><body>TOC_NOISE</body></html>", encoding="utf-8")
        (cls.html / "objects.inv").write_bytes(make_inventory([
            ("demo.api.Widget", "py:class",
             "pypde/docs/reference/demo/_autosummary/demo.api.Widget.html#demo.api.Widget", "-"),
            ("demo.api.Widget.name", "py:property",
             "pypde/docs/reference/demo/_autosummary/demo.api.Widget.html#demo.api.Widget.name", "-"),
            ("demo.api.Widget.rename", "py:method",
             "pypde/docs/reference/demo/_autosummary/demo.api.Widget.html#demo.api.Widget.rename", "-"),
            ("demo.api.Widget.gone", "py:method",
             "pypde/docs/reference/demo/_autosummary/missing.html#demo.api.Widget.gone", "-"),
            ("some.label", "std:label", "pypde/docs/guide/intro.html#x", "Label"),
        ]))
        cls.ads_root = cls.tmp / "ads"
        (cls.ads_root / "config").mkdir(parents=True)
        (cls.ads_root / "config" / "de_ver.cfg").write_text("VERSION=999.test\nPRODUCT=ADS Test\n")
        cls.corpus = cls.tmp / "corpus" / "999.test"
        cls.meta = bdc.build(cls.ads_root, cls.html, cls.corpus, verbose=False)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)


class TestInventory(Fixture):
    def test_unlisted_builds_use_the_selected_build_inventory(self):
        guides = ROOT / "docs_corpus/guides"
        name = "getting-started/first-script"
        rule = json.loads((guides / "versions.json").read_text())["inventory_requires"][name]
        self.assertIn(name, dict(bdc.authored_guides(guides, "651.update0.1")))
        for stamp, year, variant in [
            ("601.update1.1", 2024, rule["variants"][0]),
            ("622.update2.0", 2025, rule["variants"][1]),
            ("641.update2.2", 2026, rule["variants"][2]),
            ("649.update3.1", 2026, rule["variants"][2]),
            ("652.update1.0", 2027, rule["variants"][2]),
        ]:
            with self.subTest(stamp=stamp):
                required = {api.replace("{db}", variant["db"])
                            for api in rule["apis"] + variant.get("apis", [])}
                product = f"ADS {year} Update"
                available = dict(bdc.authored_guides(guides, stamp, required, product=product))
                self.assertEqual(available[name], guides / variant.get("source", f"{name}.md"))
                required.remove(f'{variant["db"]}.create_schematic')
                self.assertNotIn(name, dict(bdc.authored_guides(guides, stamp, required, product=product)))

    def test_header_has_no_blank_separator(self):
        """Cutting on b'\\n\\n' eats deflate bytes → 'incorrect header check'."""
        entries = bdc.parse_objects_inv(self.html / "objects.inv")
        self.assertEqual(len(entries), 5)

    def test_domain_role_dialect(self):
        entries = {e.name: e for e in bdc.parse_objects_inv(self.html / "objects.inv")}
        self.assertTrue(entries["demo.api.Widget.rename"].is_python)
        self.assertEqual(entries["demo.api.Widget.rename"].role, "method")
        self.assertFalse(entries["some.label"].is_python)

    def test_uri_is_resolvable(self):
        e = [x for x in bdc.parse_objects_inv(self.html / "objects.inv") if x.name == "demo.api.Widget"][0]
        self.assertTrue((self.html / e.uri.split("#")[0]).is_file())


class TestExtraction(Fixture):
    def test_strips_chrome_and_keeps_doc(self):
        ex = bdc.extract_html(WIDGET_PAGE)
        self.assertNotIn("SHOULD_NOT_APPEAR", ex.content)
        self.assertNotIn("ONTHISPAGE_NOISE", ex.content)
        self.assertNotIn("FOOTER_NOISE", ex.content)
        self.assertIn("organizing your work", ex.content)
        self.assertEqual(ex.title, "Widget")
        self.assertIn("Widget", ex.signature)

    def test_anchor_block_extraction(self):
        ex = bdc.extract_anchor(WIDGET_PAGE, "demo.api.Widget.rename")
        self.assertIsNotNone(ex)
        self.assertIn("Rename the widget", ex.content)
        self.assertIn("new_name", ex.signature or "")
        self.assertNotIn("organizing your work", ex.content)  # only this member's block

    def test_anchor_missing_returns_none(self):
        self.assertIsNone(bdc.extract_anchor(WIDGET_PAGE, "demo.api.Widget.nope"))


class TestCorpus(Fixture):
    def test_counts(self):
        self.assertEqual(self.meta["n_pages"], 1)          # index.html excluded
        self.assertGreaterEqual(self.meta["n_members"], 3)  # class + 2 anchors
        self.assertEqual(self.meta["ads_version"], "999.test")
        self.assertEqual(self.meta["ads_product"], "ADS Test")

    def test_missing_anchor_is_dropped_not_fatal(self):
        names = qc.search(self.corpus, "rename", limit=10)
        self.assertNotIn("demo.api.Widget.gone", {h["name"] for h in names})

    def test_exact_name_outranks_prose(self):
        hits = qc.search(self.corpus, "name", limit=5)
        self.assertEqual(hits[0]["name"], "demo.api.Widget.name")
        self.assertLess(hits[0]["score"], -100)

    def test_topk_relevance(self):
        hits = qc.search(self.corpus, "rename widget", limit=3)
        self.assertIn("demo.api.Widget.rename", [h["name"] for h in hits][:2])

    def test_get_returns_stored_page(self):
        text = qc.get_page(self.corpus, "demo.api.Widget")
        self.assertIn("organizing your work", text)
        self.assertIn("detail_path:", text)

    def test_pages_are_content_addressed(self):
        files = list((self.corpus / "pages").glob("*.txt"))
        self.assertTrue(files)
        for f in files:
            import hashlib
            self.assertEqual(f.name, hashlib.sha1(f.read_text(encoding="utf-8").encode()).hexdigest() + ".txt")

    def test_meta_json_is_valid_json(self):
        m = json.loads((self.corpus / "meta.json").read_text())
        self.assertIn("categories", m)

    def test_idempotent(self):
        first = {f.name for f in (self.corpus / "pages").glob("*.txt")}
        bdc.build(self.ads_root, self.html, self.corpus, verbose=False)
        second = {f.name for f in (self.corpus / "pages").glob("*.txt")}
        self.assertEqual(first, second)


def _page(title: str, body: str) -> str:
    """A sphinx page with the chrome the real builder has to see through."""
    return (f'<html><head><title>{title} &#8212; ADS documentation</title></head><body>'
            f'<div role="main"><nav class="sphinxsidebar">'
            f'<a href="_autosummary/demo.api.Widget.html">SIDEBAR_NOISE</a></nav>'
            f'<article><h1>{title}<a class="headerlink" href="#x">\uf0c1</a></h1>{body}'
            f'</article></div></body></html>')


def _section(title: str, links: list[str]) -> str:
    """One ``<h2>`` group listing members, in either link shape sphinx uses."""
    hrefs = "".join(f'<li><a class="reference internal" href="{h}">{h.rsplit(".", 1)[-1]}</a></li>'
                    for h in links)
    return (f'<section id="s"><h2>{title}<a class="headerlink" href="#s">\uf0c1</a></h2>'
            f'<ul>{hrefs}</ul></section>')


class TestSectionPages(unittest.TestCase):
    """`api/<module>/<Section>` pages, from all three shapes sphinx uses (PHASE2 §2.3c)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="adssecs-"))
        cls.html = cls.tmp / "html"
        demo = cls.html / "pypde" / "docs" / "reference" / "demo"
        other = cls.html / "pypde" / "docs" / "reference" / "other"
        (demo / "_autosummary").mkdir(parents=True)
        other.mkdir(parents=True)
        (demo / "_autosummary" / "demo.api.Widget.html").write_text(
            _page("demo.api.Widget", "<p>A widget.</p>"), encoding="utf-8")
        # shape A needs the module page: index.html whose h1 *is* the dotted module name
        (demo / "index.html").write_text(
            _page("demo.api", _section("Classes", ["_autosummary/demo.api.Widget.html"])),
            encoding="utf-8")
        # shape A: one sibling file per section, h1 is the section title
        (demo / "collections.html").write_text(
            _page("Collections", _section("Classes", ["_autosummary/demo.api.Widget.html"])),
            encoding="utf-8")
        # a heading that lists nothing is not a page
        (demo / "empty.html").write_text(_page("Nothing Here", "<p>prose only</p>"),
                                         encoding="utf-8")
        # a member's own page must not be read as a section, nor its stem as a submodule
        (demo / "page.html").write_text(_page("Page", "<p>A page.</p>"), encoding="utf-8")
        # shape B: one page that is the section, members reachable only by same-page anchors and
        # under a *private* module name
        (demo / "lpp.html").write_text(
            _page("Layer/Purpose Pairs",
                  _section("Classes", ["#demo.api._lpp.LppDb"])), encoding="utf-8")
        # shape C: one page per module, sections are h2 inside it
        (other / "index.html").write_text(
            _page("demo.other", _section("Classes", ["#demo.other.Thing"])), encoding="utf-8")
        (cls.html / "objects.inv").write_bytes(make_inventory([
            ("demo.api", "py:module", "pypde/docs/reference/demo/index.html#module-demo.api", "-"),
            ("demo.other", "py:module", "pypde/docs/reference/other/index.html#module-demo.other", "-"),
            ("demo.api.Widget", "py:class", "pypde/docs/reference/demo/_autosummary/demo.api.Widget.html#demo.api.Widget", "-"),
            ("demo.api.Widget.rename", "py:method", "pypde/docs/reference/demo/_autosummary/demo.api.Widget.html#demo.api.Widget.rename", "-"),
            ("demo.api.Page", "py:class", "pypde/docs/reference/demo/page.html#demo.api.Page", "-"),
            ("demo.api._lpp.LppDb", "py:class", "pypde/docs/reference/demo/_autosummary/x.html#demo.api._lpp.LppDb", "-"),
            ("demo.other.Thing", "py:class", "pypde/docs/reference/other/index.html#demo.other.Thing", "-"),
        ]))
        cls.inv = bdc.parse_objects_inv(cls.html / "objects.inv")
        names = frozenset(e.name for e in cls.inv if e.is_python)
        cls.sections, _ = bdc.section_pages(cls.html, bdc.module_page_map(cls.html, cls.inv),
                                            bdc.member_prefixes(names), names)
        cls.paths = {s["name"] for s in cls.sections}

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_module_directory_sibling_is_a_section(self):
        self.assertIn("api/demo.api/Collections", self.paths)

    def test_headings_inside_a_module_page_are_sections(self):
        # shape C: no per-section files exist here, and the module name is nowhere in the file name
        self.assertIn("api/demo.other/Classes", self.paths)

    def test_anchors_count_as_member_evidence(self):
        # shape B with private members: the dds tree hangs members off as `href="#dotted.name"`,
        # and a rule that only understood `_autosummary/x.html` links emptied whole sections of it.
        self.assertIn("api/demo.api/Layer/Purpose Pairs", self.paths)
        self.assertIn("api/demo.api._lpp/Classes", self.paths)

    def test_empty_heading_is_not_a_page(self):
        self.assertNotIn("api/demo.api/Nothing Here", self.paths)

    def test_a_member_page_is_neither_a_section_nor_a_module(self):
        # `page.html` documents the class `demo.api.Page`. Reading it as a section invented
        # `api/demo.api/Page`; reading its stem as a module invented `keysight.ads.dds.page` in the
        # real tree, which then answered the bogus path `no/such/page`.
        self.assertNotIn("api/demo.api/Page", self.paths)
        self.assertFalse([p for p in self.paths if p.startswith("api/demo.api.page/")])
        self.assertFalse([p for p in self.paths if p.startswith("api/demo.api.Widget/")])

    def test_sidebar_links_do_not_make_a_section(self):
        # Every fixture page carries the same sidebar member link; if that counted, "Nothing Here"
        # would look populated and every empty heading would become a page.
        self.assertTrue(all("SIDEBAR_NOISE" not in s["html"] for s in self.sections))


class TestRobustness(unittest.TestCase):
    def test_broken_page_is_skipped_not_crash(self):
        tmp = Path(tempfile.mkdtemp(prefix="adsdocs-bad-"))
        try:
            html = tmp / "doc" / "python" / "de" / "html"
            (html / "pypde" / "reference" / "x" / "_autosummary").mkdir(parents=True)
            (html / "pypde" / "guide").mkdir(parents=True)
            (html / "pypde" / "reference" / "x" / "_autosummary" / "x.Broken.html").write_bytes(b"\xff\xfe not html \x00")
            (html / "pypde" / "guide" / "ok.html").write_text("<html><body><div role=main><p>fine text here</p></div></body></html>")
            meta = bdc.build(tmp / "ads", html, tmp / "c", version_tag="bad.test", verbose=False)
            self.assertGreaterEqual(meta["n_pages"], 1)     # good page still indexed
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ModuleOfTest(unittest.TestCase):
    """``module`` must be the real Python module, not the containing class."""

    CASES = {
        "keysight.ads.de.Workspace.__init__": "keysight.ads.de",
        "keysight.ads.de.BoxF.contains": "keysight.ads.de",
        "keysight.ads.de.db_uu.Design.add_instance": "keysight.ads.de.db_uu",
        "keysight.ads.de.app.window.main_pyside2_widget": "keysight.ads.de.app.window",
        "keysight.ads.de.LibraryMode.READ_ONLY": "keysight.ads.de",
        "_pde_app.CommandClickType.DOUBLE_CLICK": "_pde_app",
        "keysight.ads.de.Workspace": "keysight.ads.de",     # the class row itself
        "keysight.ads.de.BoxF": "keysight.ads.de",
        "flat": "",                                          # nothing left after dropping the leaf
    }

    def test_cases(self):
        for name, want in self.CASES.items():
            self.assertEqual(bdc.module_of(name), want, name)

    def test_private_classes_need_the_role_table(self):
        """A private class is not CamelCase, so only sphinx's role says it is a class."""
        name = "keysight.ads.de.db._parameters._RepeatParamCollection.__delitem__"
        self.assertEqual(bdc.module_of(name), "keysight.ads.de.db._parameters._RepeatParamCollection",
                         "without the class set the heuristic keeps walking")
        self.assertEqual(bdc.module_of(name, frozenset({"keysight.ads.de.db._parameters._RepeatParamCollection"})),
                         "keysight.ads.de.db._parameters")

    def test_module_is_never_a_member_name(self):
        """The 506-modules bug, stated as an invariant over a built corpus."""
        import sqlite3

        for db in sorted((ROOT / "corpus").glob("*/index.db")):
            conn = sqlite3.connect(f"{db}")
            try:
                # Only class names count: a module can legitimately share its dotted
                # name with a module-level function (keysight.ads.de.app.addon does).
                bad = conn.execute(
                    "SELECT count(*) FROM docs WHERE kind='member' "
                    "AND module IN (SELECT name FROM docs WHERE kind='member' AND role='class')"
                ).fetchone()[0]
                modules = conn.execute("SELECT count(DISTINCT module) FROM docs WHERE kind='member'").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(bad, 0, f"{db}: a class is being listed as a module")
            self.assertLess(modules, 200, f"{db}: {modules} distinct modules smells like per-class grouping")


class MultiTreeTest(unittest.TestCase):
    """An install ships several sphinx trees; one corpus must cover them all without collisions."""

    def _tree(self, root: Path, tree: str, member: str, guide_rel: str) -> None:
        html = root / "doc" / "python" / tree / "html"
        page_rel = f"{member.rsplit('.', 1)[0]}.html"
        page = html / page_rel
        page.parent.mkdir(parents=True, exist_ok=True)
        # Shaped like real sphinx output: the id sits on the <dt> itself and uses double
        # quotes, which is what extract_anchor() looks for.
        page.write_text(
            f'<html><body><dl class="class"><dt class="sig sig-object py" id="{member}">'
            f'<code><span class="pre">{member}(x)</span></code></dt>'
            f'<dd><p>Doc for {member}.</p></dd></dl></body></html>',
            encoding="utf-8",
        )
        (html / "objects.inv").write_bytes(
            make_inventory([(member, "py:class", f"{page_rel}#{member}", member)]))
        guide = html / guide_rel
        guide.parent.mkdir(parents=True, exist_ok=True)
        guide.write_text("<html><body><section><h1>Guide</h1><p>Body of the guide.</p></section></body></html>",
                         encoding="utf-8")

    def test_two_trees(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            installation = root / "ads"
            # Same guide path in both trees: without namespacing the second one would
            # collide with the first.
            self._tree(installation, "de", "keysight.ads.de.Widget", "howto/intro.html")
            self._tree(installation, "dds", "keysight.ads.dds.Panel", "howto/intro.html")
            roots = bdc.discover_html_roots(installation)
            self.assertEqual([t for t, _ in roots], ["de", "dds"], "de first, then alphabetical")
            out = root / "corpus"
            bdc.build(installation, roots, out, version_tag="999.test", verbose=False)
            conn = sqlite3.connect(f"{out / 'index.db'}")
            try:
                modules = {r[0] for r in conn.execute("SELECT DISTINCT module FROM docs WHERE kind='member'")}
                names = {r[0] for r in conn.execute("SELECT name FROM docs WHERE kind='page'")}
                cats = {r[0] for r in conn.execute("SELECT DISTINCT category FROM docs WHERE kind='page'")}
            finally:
                conn.close()
            self.assertEqual(modules, {"keysight.ads.de", "keysight.ads.dds"})
            self.assertIn("howto/intro.html", names, "de keeps its historical spelling")
            self.assertIn("dds/howto/intro.html", names, "other trees are namespaced")
            self.assertNotIn("de", cats, "de categories are not prefixed")
            self.assertIn("dds/howto", cats)

    def test_component_layout_is_discovered_without_mixing_duplicate_trees(self):
        with tempfile.TemporaryDirectory() as td:
            installation = Path(td)
            legacy_de = installation / "de/python/docs/html"
            legacy_de.mkdir(parents=True)
            legacy_dds = installation / "dds/python/docs/html"
            legacy_dds.mkdir(parents=True)
            self.assertEqual(bdc.discover_html_roots(installation),
                             [("de", legacy_de), ("dds", legacy_dds)])
            central_de = installation / "doc/python/de/html"
            central_de.mkdir(parents=True)
            self.assertEqual(bdc.discover_html_roots(installation),
                             [("de", central_de), ("dds", legacy_dds)])


class SchemaContractTest(unittest.TestCase):
    """The Rust corpus fixture must use the same DDL the builder uses.

    ``mcp/crates/docs-index`` builds throwaway corpora from ``tests/corpus_schema.sql``.
    If the builder's schema drifts and that copy does not, the Rust tests would be
    testing a corpus format that no longer exists — hence this lock.
    """

    @staticmethod
    def _normalize(text: str) -> str:
        """Drop ``--`` comments and collapse whitespace.

        Splitting on ``;`` is not an option: the FTS sync trigger legitimately contains
        ``BEGIN ... ; END``, so naive statement splitting invents a statement named
        ``END``. Comparing the whole normalized text is simpler and stricter.
        """
        body = "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))
        return " ".join(body.split())

    def test_rust_fixture_schema_equals_builder_schema(self):
        copy = (ROOT / "tests" / "corpus_schema.sql").read_text()
        self.assertEqual(self._normalize(copy), self._normalize(bdc.SCHEMA),
                         "tests/corpus_schema.sql drifted from tools/build_docs_corpus.py::SCHEMA")

    def test_built_corpus_matches_the_builder_schema(self):
        """The shipped corpora, if present, must agree with the current schema too."""
        import re
        import sqlite3

        expected = re.findall(r"CREATE (?:VIRTUAL )?TABLE ([A-Za-z_][\w]*)", self._normalize(bdc.SCHEMA))
        self.assertIn("docs_fts", expected, "the builder is supposed to create an FTS5 table")
        checked = 0
        for db in sorted((ROOT / "corpus").glob("*/index.db")):
            conn = sqlite3.connect(f"{db}")
            try:
                have = {" ".join((row[0] or "").split())
                        for row in conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
            finally:
                conn.close()
            for table in expected:
                prefix = f"CREATE VIRTUAL TABLE {table}" if table == "docs_fts" else f"CREATE TABLE {table}"
                self.assertTrue(any(h.startswith(prefix) for h in have), f"{db} lacks {prefix}")
            checked += 1
        if checked == 0:
            self.skipTest("no corpus built yet (run tools/build_docs_corpus.py)")


class AuthoredGuidesTest(unittest.TestCase):
    """Check guide applicability and index contents."""

    def test_guides_for_other_kernels_are_not_published(self):
        _meta, rows, _corpus = self._build({
            "versions.json": json.dumps({"schema_version": 1, "default_kernels": ["999"],
                                         "overrides": {"legacy": ["888"]}}),
            "current.md": "# Current\nFor this build.",
            "legacy.md": "# Legacy\nFor a different build.",
        })
        self.assertIn("current", rows)
        self.assertNotIn("legacy", rows)

    def test_kernel_variant_keeps_the_canonical_page_name(self):
        _meta, rows, corpus = self._build({
            "versions.json": json.dumps({"schema_version": 1, "default_kernels": ["999"],
                "overrides": {}, "variants": {"999": {"topic": "variants/999/topic.md"}}}),
            "topic.md": "# Modern source\nModern instructions.",
            "variants/999/topic.md": "# Matching source\nOnly this kernel's instructions.",
        })
        self.assertIn("topic", rows)
        self.assertNotIn("variants/999/topic", rows)
        self.assertEqual(rows["topic"][0], "Matching source")
        self.assertIn("Only this kernel", (corpus / rows["topic"][3]).read_text())

    def test_variant_outside_the_variant_directory_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid guide variant"):
            self._build({
                "versions.json": json.dumps({"schema_version": 1, "default_kernels": ["999"],
                    "overrides": {}, "variants": {"999": {"topic": "other.md"}}}),
                "topic.md": "# Topic\nCanonical.", "other.md": "# Other\nWrong location.",
            })

    def _build(self, guides: dict[str, str]):
        tmp = Path(tempfile.mkdtemp(prefix="adsdocs-guides-"))
        html = tmp / "doc" / "python" / "de" / "html"
        (html / "pypde" / "docs" / "guide").mkdir(parents=True)
        (html / "pypde" / "docs" / "guide" / "intro.html").write_text(GUIDE_PAGE, encoding="utf-8")
        ads_root = tmp / "ads"
        (ads_root / "config").mkdir(parents=True)
        (ads_root / "config" / "de_ver.cfg").write_text("VERSION=999.test\nPRODUCT=ADS Test\n")
        gdir = tmp / "guides"
        for rel, text in guides.items():
            target = gdir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        corpus = tmp / "corpus" / "999.test"
        meta = bdc.build(ads_root, html, corpus, verbose=False, guides_root=gdir)
        conn = sqlite3.connect(f"{corpus / 'index.db'}")
        conn.text_factory = bytes
        try:
            rows = {r[0].decode(): (r[1].decode(), r[2].decode(), r[3].decode(), r[4].decode())
                    for r in conn.execute("SELECT name, title, category, role, page_file FROM docs")}
        finally:
            conn.close()
        return meta, rows, corpus

    def test_missing_guides_dir_is_not_an_error(self):
        self.assertEqual(bdc.authored_guides(Path("/nonexistent/guides")), [])

    def test_guides_land_as_guide_rows(self):
        meta, rows, corpus = self._build({
            "getting-started/topic.md": "# Topic Title\n\nThe summary sentence.\n\n## Detail\n\nBody.\n",
        })
        _title, category, role, page_file = rows["getting-started/topic"]
        self.assertEqual(role, "guide")
        self.assertEqual(category, "getting-started", "the parent directory is the category")
        self.assertEqual(_title, "Topic Title", "the title is the page's `# ` heading")
        self.assertIn("getting-started/topic", rows, "the row name drops the .md suffix")
        self.assertEqual(meta["n_guides_authored"], 1)
        self.assertEqual((corpus / page_file).read_text(encoding="utf-8"),
                         "# Topic Title\n\nThe summary sentence.\n\n## Detail\n\nBody.\n")

    def test_our_page_wins_over_a_sphinx_page_of_the_same_name(self):
        # Without this, a Keysight page arriving later would shadow ours silently and the
        # link in instructions.md would resolve to content we did not write.
        _meta, rows, _corpus = self._build({
            "pypde/docs/guide/intro.md": "# Ours\n\nWritten by us.\n",
        })
        self.assertIn("pypde/docs/guide/intro", rows)
        _title, _cat, role, page_file = rows["pypde/docs/guide/intro"]
        self.assertEqual(role, "guide", "the authored row is the one that survived")
        self.assertEqual(_title, "Ours", "the title comes from the page's own `# ` heading")

    def test_every_applicable_guide_is_in_its_built_corpus(self):
        """Catches 'authored a page, forgot to rebuild the corpora'."""
        shipped = bdc.authored_guides(ROOT / "docs_corpus" / "guides")
        self.assertTrue(shipped, "the repo is supposed to ship guide pages")
        corpora = sorted((ROOT / "corpus").glob("*/index.db"))
        if not corpora:
            self.skipTest("no corpus built yet (run tools/build_docs_corpus.py)")
        for db in corpora:
            names = {name for name, _ in bdc.authored_guides(ROOT / "docs_corpus/guides", db.parent.name)}
            conn = sqlite3.connect(f"{db}")
            conn.text_factory = bytes
            try:
                have = {r[0].decode(): (r[1].decode(), r[2].decode())
                        for r in conn.execute(
                            "SELECT name, role, page_file FROM docs WHERE role IN ('guide','skill')")}
            finally:
                conn.close()
            for name in names:
                self.assertIn(name, have, f"{db.name} is missing the authored guide {name}")
                # And it must be *our* file, not a sphinx page that happens to share the name.
                self.assertIn(have[name][0], ("guide", "skill"))

    def test_shipped_guides_only_name_apis_that_exist_in_the_corpus(self):
        """A guide that invents an API is worse than no guide at all.

        Every `keysight.ads.*` dotted name must resolve in each corpus to which versions.json
        assigns that guide. A name that exists in only one applicable version would tell
        users of another version to call something absent, so its paragraph must state a version
        (`new in 2027`, `absent from 2026`, …). That keeps version honesty mechanical instead
        of a matter of taste. Prose without a dotted name is free.
        """
        corpora = sorted((ROOT / "corpus").glob("*/index.db"))
        if not corpora:
            self.skipTest("no corpus built yet (run tools/build_docs_corpus.py)")
        known: dict[str, set[str]] = {}
        for db in corpora:
            conn = sqlite3.connect(f"{db}")
            conn.text_factory = bytes
            try:
                known[db.parent.name] = {r[0].decode() for r in conn.execute("SELECT name FROM docs")}
            finally:
                conn.close()

        def resolves(ref: str, names: set[str]) -> bool:
            return any(ref == k or ref in k or k.startswith(ref + ".") or ref.startswith(k + ".")
                       for k in names)

        dotted = re.compile(r"\bkeysight\.ads(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
        version_note = re.compile(r"\b(?:19|20)\d\d\b")
        # Same two exemptions as tools/check_guide_examples.py, so one rule has one meaning:
        # a name may be cited to say it is *not* there, provided the paragraph says so.
        negation = re.compile(
            r"\b(?:does not exist|do not exist|no such (?:attribute|method|api|name|option)|"
            r"is not (?:documented|available|present|importable|supported)|not available|"
            r"not importable|does not import|absent from|removed in|no row|no page|"
            r"not in (?:the|any) (?:corpora|corpus)|nor in the official corpus|"
            r"raises `?AttributeError)\b", re.I)
        measured = re.compile(
            r"\bmeasured\b[^\n]{0,80}\b\w*(?:Error|Exception)\b|No module named|cannot import name",
            re.I | re.S)
        checked = 0
        guide_root = ROOT / "docs_corpus/guides"
        sources = {(name, path) for version in known
                   for name, path in bdc.authored_guides(guide_root, version)}
        for name, path in sorted(sources):
            applicable = {version: names for version, names in known.items()
                          if dict(bdc.authored_guides(guide_root, version)).get(name) == path}
            if not applicable:
                continue
            text = path.read_text(encoding="utf-8")
            # The unit of a claim is a paragraph — or, for a fenced block, the block itself —
            # never a source line. Markdown wraps at an arbitrary column, so a per-line rule
            # tests typography: a sentence whose "absent from 2026" fell onto the next wrapped
            # line failed for no reason, and the fix was to re-wrap the prose. This matches the
            # unit tools/check_guide_examples.py uses, so one rule has one meaning.
            units: list[str] = []
            for chunk in re.split(r"(```.*?```)", text, flags=re.S):
                if chunk.startswith("```"):
                    units.append(chunk)
                else:
                    units.extend(b for b in re.split(r"\n\s*\n", chunk) if b.strip())
            for unit in units:
                for ref in sorted({m.group(0) for m in dotted.finditer(unit)}):
                    checked += 1
                    missing = [ver for ver, names in applicable.items() if not resolves(ref, names)]
                    if missing and not any(resolves(ref, names) for names in applicable.values()):
                        # Absent from every corpus: only allowed as a counter-example the page
                        # explicitly marks as not real, or as an error message it observed.
                        self.assertTrue(
                            negation.search(unit) or measured.search(unit),
                            f"{name}.md references {ref}, which no corpus has at all, and the "
                            "paragraph neither says it does not exist nor quotes a measured error",
                        )
                    elif missing:
                        # Present in some versions only: the paragraph must name the version.
                        self.assertTrue(
                            version_note.search(unit),
                            f"{name}.md references {ref}, absent from {', '.join(missing)}; "
                            "the paragraph must say which version it appeared in",
                        )
        self.assertGreater(checked, 0, "the guides are supposed to reference real APIs")
        # And the version rule must actually be exercised, not vacuously satisfied: at least
        # one shipped reference is version-gated (DesignBuilder is 2027-only, measured).
        gated = [
            (ln, ref.group(0))
            for _n, p in bdc.authored_guides(ROOT / "docs_corpus" / "guides")
            for ln in p.read_text(encoding="utf-8").splitlines()
            for ref in dotted.finditer(ln)
            if any(not resolves(ref.group(0), names) for names in known.values())
        ]
        self.assertTrue(gated, "expected at least one version-gated API reference in the guides")


if __name__ == "__main__":
    unittest.main()
