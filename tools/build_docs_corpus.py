#!/usr/bin/env python3
"""Build a documentation index from the selected ADS installation's Sphinx HTML.

SQLite FTS5 indexes member and guide pages. The builder validates a staged index
before replacing the live database. Content-addressed pages remain available to
readers of the previous database.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import tempfile
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from collections.abc import Container, Iterable, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable

try:
    from discover_ads import installation_metadata, kernel_number, product_year
    from file_lock import exclusive_lock
except ModuleNotFoundError:
    from tools.discover_ads import installation_metadata, kernel_number, product_year
    from tools.file_lock import exclusive_lock

BUILDER_VERSION = "6"
DOC_REL_PATH = Path("doc") / "python" / "de" / "html"

# Elements whose text is navigation or chrome, not documentation.
SKIP_TAGS = {"script", "style", "nav", "form", "button", "svg", "head", "noscript", "iframe"}
# Zero-width / pilcrow junk sphinx injects for anchor links.
JUNK_CHARS = {"", "¶", " ", "​"}


# ---------------------------------------------------------------------------
# objects.inv
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class InvEntry:
    name: str
    domain: str
    role: str
    priority: int
    uri: str
    dispname: str

    @property
    def is_python(self) -> bool:
        return self.domain == "py"


def parse_objects_inv(path: Path) -> list[InvEntry]:
    """Read a sphinx v2 inventory (4 ``#`` header lines, then a zlib stream).

    The header has **no blank separator line** — cutting on ``b"\\n\\n"`` eats
    the first bytes of the deflate stream and fails with "incorrect header check".
    """
    raw = path.read_bytes()
    pos = 0
    while raw[pos : pos + 1] == b"#":
        nl = raw.find(b"\n", pos)
        if nl < 0:
            break
        pos = nl + 1
    payload = zlib.decompress(raw[pos:])
    out: list[InvEntry] = []
    for line in payload.decode("utf-8", "replace").splitlines():
        parts = line.split(" ")
        if len(parts) < 4:
            continue
        name = parts[0]
        # Two dialects exist in the wild; Keysight's sphinx writes
        #   name <domain:role> <priority> <uri> <dispname>
        # while canonical sphinx splits domain and role.
        if ":" in parts[1]:
            domain, role = parts[1].split(":", 1)
            prio, uri = parts[2], parts[3]
            dispname = " ".join(parts[4:]).strip() or "-"
        else:
            if len(parts) < 5:
                continue
            domain, role, prio, uri = parts[1], parts[2], parts[3], parts[4]
            dispname = " ".join(parts[5:]).strip() or "-"
        try:
            priority = int(prio)
        except ValueError:
            priority = -1
        out.append(InvEntry(name, domain, role, priority, uri, dispname))
    return out


def parse_searchindex(path: Path) -> dict[str, tuple[str, str, str]]:
    """``searchindex.js`` → ``{dotted_name: (docname, anchor, role)}``.

    This is the reliable location source: sphinx writes ``-`` as the uri for most
    python objects in ``objects.inv`` (meaning "same as the name"), which does not
    resolve under Keysight's nested ``_autosummary`` layout.  ``objects`` in the
    search index carries ``[docname_idx, objtype_idx, priority, anchor, fullname]``.
    """
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    m = re.search(r"Search\.setIndex\((\{.*\})\)", raw, re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return {}
    docnames = data.get("docnames", [])
    objtypes = data.get("objtypes", {})
    out: dict[str, tuple[str, str, str]] = {}
    for parent, entries in (data.get("objects") or {}).items():
        for ent in entries:
            try:
                doc_idx, type_idx, _prio, anchor, fullname = ent[:5]
            except (ValueError, TypeError):
                continue
            if not (0 <= doc_idx < len(docnames)):
                continue
            name = f"{parent}.{fullname}" if parent else fullname
            role = str(objtypes.get(str(type_idx), "py:member")).split(":")[-1]
            out[name] = (docnames[doc_idx], anchor, role)
    return out


# ---------------------------------------------------------------------------
# HTML → text
# ---------------------------------------------------------------------------

class _TextExtractor(HTMLParser):
    """Collect readable text, keeping block structure and code indentation."""

    BLOCK_TAGS = {
        "p", "div", "section", "br", "dt", "dd", "li", "ul", "ol", "dl",
        "table", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "figcaption",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.headings: list[str] = []
        self._skip_depth = 0
        self._pre_depth = 0
        self._cell: list[str] = []
        self._in_main = False
        self._main_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        ad = dict(attrs)
        if tag == "div" and ad.get("role") == "main":
            self._in_main = True
            self._main_depth = 0
        if tag == "pre":
            self._pre_depth += 1
            self.parts.append("\n")
        elif tag in self.BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "td" or tag == "th":
            self.parts.append(" | ")
        cls = ad.get("class") or ""
        if re.match(r"h[1-6]", tag):
            self._pending_heading = tag

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag == "pre":
            self._pre_depth = max(0, self._pre_depth - 1)
            self.parts.append("\n")
        elif tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if not data:
            return
        if self._pre_depth:
            self.parts.append(data)
        else:
            self.parts.append(data)

    # helpers -------------------------------------------------------------

    def text(self) -> str:
        out = "".join(self.parts)
        for junk in JUNK_CHARS:
            out = out.replace(junk, "")
        out = out.replace("\r\n", "\n").replace("\r", "\n")
        out = re.sub(r"[ \t]+", " ", out)
        out = re.sub(r" ?\n ?", "\n", out)
        out = re.sub(r"\n{3,}", "\n\n", out)
        return out.strip()


@dataclass
class ExtractedPage:
    title: str
    summary: str
    content: str
    signature: str | None = None
    headings: list[str] = field(default_factory=list)


# Roles worth their own searchable row.  Class members (properties/methods) have
# no standalone page — they are anchor blocks inside the class page — yet they are
# exactly what an LLM asks for ("how do I get the writable libraries?"), so they
# get indexed as virtual members pointing at ``page.html#anchor``.
MEMBER_ROLES = {"method", "property", "attribute", "class", "function", "data", "exception"}


def extract_anchor(raw: str, anchor: str) -> ExtractedPage | None:
    """Pull one object's block (``dt id="anchor"`` + following ``dd``) out of a page."""
    m = re.search(r'id="%s"' % re.escape(anchor), raw)
    if not m:
        return None
    start = raw.rfind("<", 0, m.start())
    if start < 0:
        start = m.start()
    stop = len(raw)
    for pat in (r'<dt\b', r'<h[1-6]\b', r'</dl>'):
        mm = re.search(pat, raw[m.end():])
        if mm:
            stop = min(stop, m.end() + mm.start())
    chunk = raw[start:stop]
    sig: str | None = None
    sm = re.search(r"<dt[^>]*\bid=\"[^\"]*\"[^>]*>(.*?)</dt>", chunk, re.S)
    if sm:
        sig = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", sm.group(1)))).replace("", "").strip()
    ex = _TextExtractor()
    ex.feed(chunk)
    content = ex.text()
    if not content:
        return None
    return ExtractedPage(title=anchor, summary=_first_paragraph(content), content=content, signature=sig)


def _first_paragraph(text: str, max_len: int = 400) -> str:
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if len(block) >= 20 and not block.startswith("|"):
            return block[:max_len]
    return text[:max_len]


def extract_html(raw: str) -> ExtractedPage:
    """Clean one sphinx page into title / summary / plain text."""
    body = raw
    m = re.search(r'<(?:div|section)[^>]*\brole="main"[^>]*>', body)
    if m:
        body = body[m.end():]
        footer = re.search(r"<footer\b", body)
        if footer:
            body = body[: footer.start()]

    title = ""
    tm = re.search(r"<title>(.*?)</title>", raw, re.S)
    if tm:
        title = html.unescape(re.sub(r"\s+", " ", tm.group(1))).strip()
        title = re.sub(r"\s*[—-]\s*ADS.*$", "", title).strip()

    sig: str | None = None
    sm = re.search(r'<dt[^>]*class="[^"]*\bsig\b[^"]*"[^>]*>(.*?)</dt>', body, re.S)
    if sm:
        sig = html.unescape(re.sub(r"<[^>]+>", "", sm.group(1)))
        sig = re.sub(r"\s+", " ", sig).replace("", "").strip()

    ex = _TextExtractor()
    ex.feed(body)
    content = ex.text()
    if not title:
        first = content.splitlines()
        title = first[0].strip() if first else ""
    return ExtractedPage(title=title, summary=_first_paragraph(content), content=content, signature=sig)


# ---------------------------------------------------------------------------
# corpus building
# ---------------------------------------------------------------------------

def ads_version_of(ads_root: Path) -> tuple[str, str]:
    """(version_id, product_name) from ``config/de_ver.cfg``; falls back to dir name."""
    try:
        version, product = installation_metadata(ads_root)
    except FileNotFoundError:
        # The standalone HTML-fixture path has no ADS installation.
        version, product = ads_root.name, ""
    return version, product or version


def member_pages(html_root: Path) -> list[tuple[str, Path]]:
    """``_autosummary/<dotted.name>.html`` → (dotted_name, path)."""
    out: list[tuple[str, Path]] = []
    for p in sorted(html_root.rglob("*.html")):
        if "_autosummary" not in p.parts:
            continue
        name = p.name[: -len(".html")]
        if "." not in name:
            continue
        out.append((name, p))
    return out


def guide_pages(html_root: Path) -> list[tuple[str, Path]]:
    """Everything that isn't an autosummary member page → browsable docs."""
    out: list[tuple[str, Path]] = []
    for p in sorted(html_root.rglob("*.html")):
        if "_autosummary" in p.parts:
            continue
        rel = p.relative_to(html_root).as_posix()
        if rel in {"index.html", "search.html", "genindex.html", "py-modindex.html", "examples.html", "reference.html"}:
            continue
        if p.parent.name == "_images" or "_static" in p.parts:
            continue
        out.append((rel, p))
    return out


# ---------------------------------------------------------------------------
# section ("category") pages
# ---------------------------------------------------------------------------
#
# The official corpus hangs member listings off `api/<module>/<Section>` pages — "Classes",
# "Functions", "Teardrops", "Layer/Purpose Pairs" — and our corpus 404ed on 57 of them per
# version. They are not invented: sphinx *does* carry this structure, in three shapes, all
# measured on the installed trees:
#
#   A. module directory    `reference/de/db/index.html` (h1 = the dotted module name) with one
#                          sibling file per section, whose h1 is the section title
#                          (`db/properties.html` -> "Properties").
#   B. flat submodule file `reference/de/experimental/lpp.html`: one page that *is* the section
#                          (h1 "Layer/Purpose Pairs") and also names a submodule.
#   C. one page per module `emtools/html/reference/emtools.html`: sections as h2/h3 inside it
#                          ("Classes", "EM Setup", "xxPro").
#
# What is deliberately *not* generated: a section whose title exists only in Keysight's own
# corpus-side regrouping ("API", "Other"). No heading in any installed tree says that (measured),
# so synthesising those would be us inventing a grouping — they stay declared gaps.

_HEADING_RE = re.compile(r"<(h[1-3])[^>]*>(.*?)</\1>", re.S)
_MEMBER_LINK_RE = re.compile(r"_autosummary/([\w.]+)\.html")
# Sphinx also hangs members off the module page as same-page anchors instead of links to their own
# file — `href="#keysight.ads.dds.app.get_pyside_main_window"`. Accepting only the `_autosummary/`
# spelling silently emptied whole sections of the dds tree, whose module page lists members that way
# (measured), and an empty section is dropped by design.
_MEMBER_ANCHOR_RE = re.compile(r'href="#([\w.]*\.[\w.]+)"')
_MODULE_TITLE_RE = re.compile(r"^[a-z_][\w.]*$")
# Sphinx's headerlink glyph (private use area) rides along inside every heading.
_HEAD_GLYPHS = ("\uf0c1", "\u00b6", "\u200b")


def _heading_text(inner: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", "", inner))
    for glyph in _HEAD_GLYPHS:
        text = text.replace(glyph, "")
    return re.sub(r"\s+", " ", text).strip()


def _main_region(raw: str) -> str:
    """The document body only.

    Sphinx's sidebar links a sample member of *every* module on *every* page, so counting links in
    the whole document made every candidate section look populated by unrelated members — and a
    listing of members unrelated to its own heading is exactly the fabrication we forbid ourselves.
    """
    m = re.search(r'<(?:div|section)[^>]*\brole="main"[^>]*>', raw)
    body = raw[m.end():] if m else raw
    footer = re.search(r"<footer\b", body)
    if footer:
        body = body[: footer.start()]
    # Navigation is not content. Sphinx usually keeps the sidebar outside `role="main"`, but not
    # always, and a sidebar that links a sample member of every module would make every empty
    # heading look populated — which is the fabrication this rule exists to prevent.
    return re.sub(r"<nav\b[^>]*>.*?</nav>", "", body, flags=re.S)


def _segments(body: str) -> list[tuple[str, int, str]]:
    """``(title, level, fragment)`` per heading subtree, in document order."""
    hits = list(_HEADING_RE.finditer(body))
    out: list[tuple[str, int, str]] = []
    for i, m in enumerate(hits):
        title = _heading_text(m.group(2))
        if not title:
            continue
        end = hits[i + 1].start() if i + 1 < len(hits) else len(body)
        out.append((title, int(m.group(1)[1]), body[m.end():end]))
    return out


def _members_in(frag: str, member_names: frozenset[str]) -> list[str]:
    """Documented members a fragment links, via either of the two link shapes sphinx uses.

    Filtered through `member_names`, so the question is answered by the documented namespace rather
    than by the shape of an href.
    """
    return [n for n in (*_MEMBER_LINK_RE.findall(frag), *_MEMBER_ANCHOR_RE.findall(frag))
            if n in member_names]


def module_page_map(html_root: Path, inv: list[InvEntry]) -> dict[str, Path]:
    """module name -> the page sphinx documents it on, from ``objects.inv``.

    Shape C is invisible to a directory scan (one page, no per-section files) and its module name
    appears nowhere in the file name, so the inventory's own ``module`` entries are the authority.
    """
    out: dict[str, Path] = {}
    for e in inv:
        if e.role != "module" or not e.uri:
            continue
        rel = e.uri.split("#", 1)[0]
        if not rel.endswith(".html"):
            rel += ".html"
        page = html_root / rel
        if page.is_file():
            out[e.name] = page
    return out


def member_prefixes(names: Iterable[str]) -> frozenset[str]:
    """Every dotted prefix of every member name — the test for "this is a documented group".

    Decides whether a flat file `experimental/symbol.html` names a submodule: the file name says
    `symbol`, the members inside say `keysight.ads.de.experimental.generate_symbol`, so neither the
    file stem nor a dot count can settle it. Membership of the documented namespace can.
    """
    out: set[str] = set()
    for name in names:
        parts = name.split(".")
        for i in range(2, len(parts)):
            out.add(".".join(parts[:i]))
    return frozenset(out)


def section_pages(html_root: Path, module_pages: dict[str, Path], groups: frozenset[str],
                  member_names: frozenset[str]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return ``(section_rows, module_rows)`` for one sphinx tree.

    A section becomes a page only when its own subtree links at least one documented member: an
    empty heading is not a page, and a listing of members the corpus does not have would be a
    promise it cannot keep.
    """
    sections: dict[str, dict[str, str]] = {}
    modules: dict[str, dict[str, str]] = {}

    def add(module: str, title: str, frag: str, detail: str) -> None:
        claimed = _members_in(frag, member_names)
        if not claimed:
            return  # empty section: not a page
        name = f"api/{module}/{title}"
        # The claimed list is stored, not just used: "which members does no section list?" is a
        # question the index has to answer exactly, and re-deriving it in Rust from the section's
        # prose would put name matching back in the wrong layer.
        sections.setdefault(name, {"name": name, "title": title, "module": module, "html": frag,
                                   "detail": detail,
                                   "members": json.dumps(sorted(set(claimed)))})

    def emit(module: str, page: Path) -> None:
        body = _main_region(page.read_text(encoding="utf-8", errors="replace"))
        heads = _segments(body)
        detail = page.relative_to(html_root).as_posix()
        own = heads[0][0] if heads and heads[0][1] == 1 else ""
        if own and own != module:
            add(module, own, body, detail)  # shape B: the page *is* the section
        for title, level, frag in heads:
            if level >= 2:
                add(module, title, frag, detail)
        return body

    def submodule_names(module: str, page: Path, stem: str, groups: frozenset[str]) -> set[str]:
        """Which module a sibling page really documents — from two independent kinds of evidence.

        Measured on the installed trees, and neither source alone is enough:
          * the file stem: `experimental/lpp.html` is published by the official corpus as
            `api/keysight.ads.de.experimental.lpp`, a *public alias* whose members live under
            `…experimental._lpp` — so a rule that demands documented members under the name drops
            it, while the file name is real evidence of the namespace Keysight uses;
          * the members inside: `experimental/symbol.html` documents
            `…experimental.generate_symbol.*` and `tech/layers.html` documents `…tech.nested.*`, so
            the stem is simply the wrong name there.

        Emitting both is honest rather than exhaustive: every candidate page is built from a real
        page in the tree that links real members, and paths the official corpus lacks are additions
        of ours, not substitutions.
        """
        # Two guards on the file-stem reading, both measured:
        #   * `stem.islower()` — a module directory also holds class pages
        #     (`experimental_simulation/Job.html`), and naming a module after a class invents one;
        #   * the page must not be a documented member's own page: `reference/dds/page.html` has h1
        #     "Page", which is the class `keysight.ads.dds.Page`. Reading its stem as a module made
        #     `keysight.ads.dds.page` exist as a name, and the deliberately bogus path
        #     `no/such/page` then resolved to it through the suffix stage.
        own_title = _segments(_main_region(page.read_text(encoding="utf-8", errors="replace")))
        title = own_title[0][0] if own_title and own_title[0][1] == 1 else ""
        out: set[str] = set()
        if stem.islower() and f"{module}.{title}" not in member_names:
            out.add(f"{module}.{stem}")
        body = page.read_text(encoding="utf-8", errors="replace")
        for member in _members_in(_main_region(body), member_names):
            if not member.startswith(module + "."):
                continue
            parts = member.split(".")
            for i in range(len(parts) - 1, len(module.split(".")), -1):
                cand = ".".join(parts[:i])
                if cand in groups:
                    out.add(cand)
                    break
        return out

    for module, page in module_pages.items():
        emit(module, page)
        modules.setdefault(module, {"name": module, "title": module,
                                    "detail": page.relative_to(html_root).as_posix()})

    for index in sorted(html_root.rglob("index.html")):
        if "_autosummary" in index.parent.parts:
            continue
        heads = _segments(_main_region(index.read_text(encoding="utf-8", errors="replace")))
        module = heads[0][0] if heads else ""
        if not module or "." not in module or not _MODULE_TITLE_RE.match(module):
            continue
        for sibling in sorted(index.parent.glob("*.html")):
            if sibling.name == "index.html":
                continue
            stem = sibling.name[: -len(".html")]
            for target in submodule_names(module, sibling, stem, groups):
                emit(target, sibling)
                modules.setdefault(target, {"name": target, "title": target,
                                            "detail": sibling.relative_to(html_root).as_posix()})
            emit(module, sibling)

    return list(sections.values()), list(modules.values())


def inventory_guide(name: str, canonical: Path, root: Path, rule: dict,
                    documented_apis: Container[str], year: int | None) -> Path | None:
    for candidate in rule.get("variants", []):
        apis = [api.replace("{db}", candidate.get("db", ""))
                for api in [*rule["apis"], *candidate.get("apis", [])]]
        if not apis or not all(isinstance(api, str) and api for api in apis):
            raise ValueError(f"Invalid guide prerequisites for {name}")
        if candidate.get("years") and year not in candidate["years"]:
            continue
        if all(api in documented_apis or any(
                f"{api}.{member}" in documented_apis for member in ("__init__", "__call__")
        ) for api in apis):
            if "source" not in candidate:
                return canonical
            source = root / candidate["source"]
            if (not source.is_file() or source.suffix != ".md"
                    or not source.resolve().is_relative_to((root / "variants").resolve())
                    or any(part.is_symlink() for part in (source, *source.parents))):
                raise ValueError(f"Invalid inventory-selected guide variant for {name}")
            return source
    return None


def authored_guides(
    root: Path, version: str | None = None, documented_apis: Container[str] = (),
    *, product: str = "",
) -> list[tuple[str, Path]]:
    """Select authored guides for a build or list the canonical guide sources.

    Verified builds use the configured variants. Other builds use their own
    documented API inventory to select eligible guides.
    """
    if not root.is_dir():
        return []
    scope_file = root / "versions.json"
    scope = json.loads(scope_file.read_text()) if scope_file.is_file() else None
    if scope is not None and scope.get("schema_version") != 1:
        raise ValueError(f"Unsupported authored-guide scope: {scope_file}")
    canonical = {
        path.relative_to(root).with_suffix("").as_posix(): path
        for path in sorted(root.rglob("*.md"))
        if path.relative_to(root).parts[0] != "variants"
    }
    variants = scope.get("variants", {}) if scope else {}
    resolved = {}
    for kernel, replacements in variants.items():
        if not kernel.isdecimal() or not isinstance(replacements, dict):
            raise ValueError(f"Invalid guide variant mapping: {scope_file}")
        resolved[kernel] = {}
        for name, relative in replacements.items():
            path = root / relative
            if (name not in canonical or not path.is_file() or path.suffix != ".md"
                    or not path.resolve().is_relative_to((root / "variants").resolve())
                    or any(part.is_symlink() for part in (path, *path.parents))):
                raise ValueError(f"Invalid guide variant for {kernel}: {name} -> {relative}")
            resolved[kernel][name] = path
    kernel = kernel_number(version) if version else None
    requirements = scope.get("inventory_requires", {}) if scope else {}
    year = product_year(product)
    if scope and kernel:
        verified = scope.get("verified_builds")
        if verified is not None:
            use_inventory = version not in verified
        else:
            kernel_sets = (scope["default_kernels"], *scope["overrides"].values())
            use_inventory = not any(kernel in kernels for kernels in kernel_sets)
        if use_inventory:
            return [
                (name, variant)
                for name, path in canonical.items()
                if (variant := inventory_guide(name, path, root, requirements.get(name, {}),
                                               documented_apis, year)) is not None
            ]
    selected = []
    for name, path in canonical.items():
        if (version and scope is not None
                and kernel not in scope["overrides"].get(name, scope["default_kernels"])):
            continue
        selected.append((name, resolved.get(kernel, {}).get(name, path)))
    return selected


def indexed_guide_sources(root: Path, corpus: Path) -> dict[str, Path]:
    """Read the source choices recorded with this index, including dynamic variants."""
    with closing(sqlite3.connect((corpus / "index.db").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        try:
            row = db.execute("SELECT value FROM meta WHERE key='guide_sources'").fetchone()
        except sqlite3.OperationalError as error:
            if "no such table: meta" not in str(error):
                raise
            row = None
    if row is None:
        return dict(authored_guides(root, corpus.name))
    sources = {}
    for name, relative in json.loads(row[0]).items():
        path = root / relative
        if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
            raise ValueError(f"Indexed guide source is unavailable: {relative}")
        sources[name] = path
    return sources


def module_of(name: str, classes: frozenset[str] = frozenset()) -> str:
    """The Python module a dotted member belongs to.

    Taking ``name.rsplit(".", 1)[0]`` is wrong: for ``keysight.ads.de.BoxF.contains``
    that yields the *class*, so a module listing ends up with one entry per class
    (measured: 506 "modules" where the API has ~80). Keysight's own index lists real
    modules only, and so does ours.

    The class boundary is found two ways, because neither alone is enough:

    * a segment starting with an uppercase letter (``Workspace``), or
    * a dotted prefix that sphinx recorded with a class role — needed because private
      classes are lowercase-ish (``_RepeatParamCollection``) and the heuristic misses
      them, which was how 6397 anchor-derived rows ended up grouped by class.

    >>> module_of("keysight.ads.de.Workspace.__init__")
    'keysight.ads.de'
    >>> module_of("keysight.ads.de.db_uu.Design.add_instance")
    'keysight.ads.de.db_uu'
    >>> module_of("keysight.ads.de.app.window.main_pyside2_widget")
    'keysight.ads.de.app.window'
    >>> module_of("a.b._Foo.bar", frozenset({"a.b._Foo"}))
    'a.b'
    """
    parts = name.split(".")[:-1]
    keep: list[str] = []
    prefix = ""
    for part in parts:
        prefix = part if not prefix else f"{prefix}.{part}"
        if part[:1].isupper() or prefix in classes:
            break
        keep.append(part)
    return ".".join(keep)


#: sphinx roles that mark a name as a class-like container rather than a module.
CLASS_ROLES = frozenset({"class", "exception", "enum", "type", "objclass"})


def category_of(rel_dir: str) -> str:
    """Map an HTML directory to a human category (mirrors the sidebar grouping)."""
    parts = [p for p in rel_dir.split("/") if p not in {"docs", "reference", "html", "_autosummary"}]
    return "/".join(parts) or "root"


SCHEMA = """
CREATE TABLE docs (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,          -- member | page
    name        TEXT NOT NULL,          -- dotted member name or relative html path
    title       TEXT NOT NULL,
    module      TEXT NOT NULL,
    category    TEXT NOT NULL,
    role        TEXT NOT NULL,          -- method/property/class/function/page…
    signature   TEXT,
    summary     TEXT NOT NULL,
    page_file   TEXT NOT NULL,          -- pages/<sha1>.txt
    detail_path TEXT NOT NULL,          -- html path relative to the doc root
    content     TEXT NOT NULL,          -- indexed, also on disk for exact reads
    members     TEXT                    -- category rows only: JSON list of qualified member names
                                        -- this section lists; the index needs it exactly, not by
                                        -- re-matching names out of the section's prose
);
CREATE VIRTUAL TABLE docs_fts USING fts5(
    name, title, module, summary, content,
    content='docs', content_rowid='id', tokenize="porter unicode61"
);
CREATE TRIGGER docs_ai AFTER INSERT ON docs BEGIN
    INSERT INTO docs_fts(rowid, name, title, module, summary, content)
    VALUES (new.id, new.name, new.title, new.module, new.summary, new.content);
END;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _write_page(pages_dir: Path, content: str) -> str:
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()
    target = pages_dir / f"{digest}.txt"
    if not target.exists():
        tmp = target.with_suffix(".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    return f"pages/{digest}.txt"


def discover_html_roots(ads_root: Path) -> list[tuple[str, Path]]:
    """Every sphinx python-doc tree the install ships, as ``(tree_name, html_dir)``.

    Reading only ``doc/python/de/html`` was too narrow: the stock MCP answers for
    ``keysight.ads.dds``, ``keysight.ads.emtools`` and friends, which live in sibling
    trees (measured against 2027: stock advertised 5 modules our corpus could not see).
    ``de`` is ordered first because it is what agents ask about and because member
    dedupe is first-wins.
    """
    # 2026+ centralises documentation; 2025 keeps it beside each component.
    # Prefer the central tree if an installation contains both layouts, so a
    # stale component copy cannot supply removed API pages or duplicate guides.
    found = {p.parent.name: p for p in sorted((ads_root / "doc" / "python").glob("*/html"))
             if p.is_dir()}
    for page_root in sorted(ads_root.glob("*/python/docs/html")):
        if page_root.is_dir():
            component = page_root.parents[2].name
            found.setdefault(component, page_root)
    return sorted(found.items(), key=lambda item: (item[0] != "de", item[0]))


def _namespaced(tree: str, rel: str) -> tuple[str, str]:
    """(name, category-prefix) for a doc page, namespaced per documentation tree.

    The ``de`` tree keeps its historical spelling (``pypde/docs/...``, ``pydocs/howto``)
    because the docs tools and the parity checks are tuned to it; every other tree is
    prefixed with its own name so ``dds/howto/x`` cannot collide with ``de/howto/x``.
    """
    return (rel, "") if tree == "de" else (f"{tree}/{rel}", tree)


def build(ads_root: Path, html_roots: Path | Sequence[Path] | Sequence[tuple[str, Path]],
          out_dir: Path, version_tag: str | None = None, verbose: bool = True,
          guides_root: Path | None = None) -> dict[str, Any]:
    """Publish a validated generation; a failed build leaves the previous index intact.

    Writers serialize on a persistent lock file. Pages are content-addressed and
    retained across generations, so readers holding the previous SQLite inode can
    finish safely. index.db is the commit point and its meta table is authoritative;
    meta.json is a diagnostic snapshot written after the index is published.
    """
    installation = ads_root.resolve()
    destination = out_dir.resolve()
    if destination == installation or installation in destination.parents:
        raise ValueError("The documentation index must be outside the ADS installation")
    out_dir.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(out_dir / ".build.lock"):
        with tempfile.TemporaryDirectory(prefix=".build-", dir=out_dir) as temporary:
            stage = Path(temporary)
            with closing(sqlite3.connect(stage / "index.db")) as connection:
                meta = _build_generation(ads_root, html_roots, stage, version_tag,
                                         verbose=False, guides_root=guides_root, connection=connection)
            with closing(sqlite3.connect((stage / "index.db").resolve().as_uri() + "?mode=ro",
                                         uri=True)) as connection:
                if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise RuntimeError("The new documentation index failed integrity validation")
                if not connection.execute("SELECT count(*) FROM docs").fetchone()[0]:
                    raise RuntimeError("The source produced no usable documentation pages")
                for (relative,) in connection.execute("SELECT DISTINCT page_file FROM docs"):
                    page = stage / relative
                    if page.parent != stage / "pages" or not page.is_file():
                        raise RuntimeError(f"The new documentation index references a missing page: {relative}")
            (out_dir / "pages").mkdir(exist_ok=True)
            for page in (stage / "pages").iterdir():
                os.replace(page, out_dir / "pages" / page.name)
            with (stage / "index.db").open("r+b") as database:
                os.fsync(database.fileno())
            os.replace(stage / "index.db", out_dir / "index.db")
            try:
                os.replace(stage / "meta.json", out_dir / "meta.json")
                if (stage / "skipped.log").is_file():
                    os.replace(stage / "skipped.log", out_dir / "skipped.log")
                else:
                    (out_dir / "skipped.log").unlink(missing_ok=True)
            except OSError as error:
                # The committed database remains usable; diagnostic sidecars are not the index.
                print(f"WARNING: index published, but a diagnostic snapshot was not updated: {error}",
                      file=sys.stderr)
    if verbose:
        print(f"corpus/{meta['ads_version']}: {meta['n_members']} members, "
              f"{meta['n_pages']} pages, {meta['n_sections']} section pages, "
              f"{meta['n_skipped']} skipped → {out_dir}")
    return meta


def _build_generation(ads_root: Path, html_roots: Path | Sequence[Path] | Sequence[tuple[str, Path]],
                      out_dir: Path, version_tag: str | None = None, verbose: bool = False,
                      guides_root: Path | None = None, *, connection: sqlite3.Connection) -> dict[str, Any]:
    """Build an unpublished generation; only build() may replace the live index."""
    if version_tag:
        ver, product = version_tag, version_tag
    else:
        ver, product = ads_version_of(ads_root)

    roots: list[tuple[str, Path]]
    if isinstance(html_roots, Path):
        roots = [(html_roots.parent.name, html_roots)]
    else:
        roots = [(r[0], r[1]) if isinstance(r, tuple) else (r.parent.name, r) for r in html_roots]
    if not roots:
        raise SystemExit("no html doc trees given")
    for _, root in roots:
        if not root.is_dir():
            raise SystemExit(f"no html docs at {root}")

    # Pre-pass over every inventory: `module_of` needs the full class set (a class can be
    # documented in one tree and used as a parent in another), and member dedupe is
    # first-wins across trees.
    trees: list[tuple[str, Path, list[InvEntry], dict[str, tuple[str, str, str]]]] = []
    roles: dict[str, str] = {}
    n_inventory_total = 0
    for tree, root in roots:
        inv_path = root / "objects.inv"
        inv = parse_objects_inv(inv_path) if inv_path.is_file() else []
        for e in inv:
            if e.is_python:
                roles.setdefault(e.name, e.role)
        n_inventory_total += len(inv)
        trees.append((tree, root, inv, parse_searchindex(root / "searchindex.js")))
    # Class names come from sphinx's own roles, so `module_of` can stop at a class even
    # when the name is private and therefore not CamelCase.
    class_names = frozenset(n for n, r in roles.items() if r in CLASS_ROLES)
    # "Is `a.b.c` a documented group?" — answered by the documented namespace itself, because a
    # flat file's stem and a member's name can disagree (`symbol.html` documenting
    # `…experimental.generate_symbol.*`).
    groups = member_prefixes(roles)

    out_dir.mkdir(parents=True, exist_ok=True)
    pages_dir = out_dir / "pages"
    pages_dir.mkdir(exist_ok=True)
    conn = connection
    try:
        conn.executescript(SCHEMA)
    except sqlite3.OperationalError as error:
        if "no such module: fts5" in str(error).lower():
            raise RuntimeError(
                "The documentation builder needs Python with SQLite FTS5. "
                "Run setup/build_docs_corpus with an FTS5-enabled Python; "
                "the ADS worker can still use the selected ADS bundled Python."
            ) from error
        raise

    skipped: list[str] = []
    n_members = n_pages = n_sections = 0


    def insert(kind, name, title, module, category, role, signature, summary, content, detail,
               members=None):
        page_file = _write_page(pages_dir, content)
        conn.execute(
            "INSERT INTO docs(kind,name,title,module,category,role,signature,summary,page_file,detail_path,content,members)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (kind, name, title, module, category, role, signature, summary, page_file, detail, content,
             members),
        )

    # Authored guides are inserted *before* the sphinx pages, and the sphinx loop below
    # skips their names: an override by deletion would need a DELETE trigger on docs_fts
    # (the schema has only an INSERT trigger), and "ours wins, cleanly" is the whole rule.
    documented = set(roles) | groups
    authored = authored_guides(guides_root, ver, documented, product=product) if guides_root else []
    verified_guides = set(dict(authored_guides(guides_root, ver))) if authored else set()
    authored_names: set[str] = set()
    for name, path in authored:
        text = path.read_text(encoding="utf-8")
        title = next(
            (ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")),
            name.rsplit("/", 1)[-1],
        )
        if name not in verified_guides:
            text = (f"> Selected using this build's API inventory ({ver}). "
                    "Examples require execution validation for this build.\n\n" + text)
        category = name.rsplit("/", 1)[0] if "/" in name else "guides"
        # The official surface has two prose kinds and we keep both: `guide` for prose you
        # read, `skill` for a one-call procedural recipe (measured: 25 guide + 3 skill pages).
        # Flattening skills into guides would make `get_docs("skills/…")` answer with the
        # wrong kind, and the coverage gate treats a kind mismatch as a failure.
        role = "skill" if name.startswith("skills/") else "guide"
        insert("page", name, title, "", category, role, None,
               _first_paragraph(text), text, f"guides/{name}.md")
        authored_names.add(name)
        n_pages += 1

    for tree, root, _inv, _locs in trees:
        prefix = "" if tree == "de" else tree + "/"
        for name, path in member_pages(root):
            try:
                ex = extract_html(path.read_text(encoding="utf-8", errors="replace"))
            except Exception as exc:  # noqa: BLE001 - degrade, don't crash (PHASE2 §2.2)
                skipped.append(f"{path.name}: {type(exc).__name__}: {exc}")
                continue
            rel = path.relative_to(root).as_posix()
            module = module_of(name, class_names)
            cat = category_of(path.parent.relative_to(root).as_posix())
            insert("member", name, ex.title or name, module, f"{prefix}{cat}",
                   roles.get(name, "member"), ex.signature, ex.summary, ex.content, rel)
            n_members += 1

        for rel, path in guide_pages(root):
            try:
                ex = extract_html(path.read_text(encoding="utf-8", errors="replace"))
            except Exception as exc:  # noqa: BLE001
                skipped.append(f"{path.name}: {type(exc).__name__}: {exc}")
                continue
            name, cat_prefix = _namespaced(tree, rel)
            if name in authored_names:
                continue  # our authored page of this name wins
            cat = category_of(str(Path(rel).parent))
            insert("page", name, ex.title or name, "", f"{cat_prefix + '/' if cat_prefix else ''}{cat}",
                   "page", None, ex.summary, ex.content, rel)
            n_pages += 1

    # Section ("category") pages: `api/<module>/<Section>` member listings, built from the three
    # sphinx shapes documented on section_pages(). A real member or page of the same name always
    # outranks a synthesised listing, hence the existence check.
    for tree, root, inv, _locs in trees:
        try:
            sections, _submodule_pages = section_pages(root, module_page_map(root, inv), groups,
                                                        frozenset(roles))
        except OSError as exc:  # noqa: BLE001 - degrade, don't crash (PHASE2 §2.2)
            skipped.append(f"{tree}: section_pages: {exc}")
            continue
        existing = {r[0] for r in conn.execute("SELECT name FROM docs")}
        for s in sections:
            if s["name"] in existing:
                continue
            try:
                ex = extract_html('<title>{}</title><div role="main">{}</div>'.format(
                    html.escape(s["title"]), s["html"]))
            except Exception as exc:  # noqa: BLE001
                skipped.append(f"{s['name']}: {type(exc).__name__}: {exc}")
                continue
            insert("category", s["name"], s["title"], s["module"], f"api/{s['module']}",
                   "category", None, ex.summary or _first_paragraph(ex.content), ex.content,
                   s["detail"], s.get("members"))
            existing.add(s["name"])
            n_sections += 1
        # No module rows are inserted. A module page is *synthesised* by docs-index from the rows
        # that really exist (members, else our section rows) — see the `api/` stage in `get()`.
        # Inserting them here was tried and is a trap: the file-stem heuristic turns a class page
        # (`reference/dds/page.html`, h1 "Page") into a fabricated module `keysight.ads.dds.page`,
        # which then answers the deliberately bogus path `no/such/page` through the suffix stage —
        # the exact failure `row_by_suffix`'s comment was written to prevent.

    # Virtual members from objects.inv: everything sphinx documented as an anchor
    # inside another page.  Pages are read once and cached, per tree.
    seen = {r[0] for r in conn.execute("SELECT name FROM docs WHERE kind='member'")}
    anchors_added = anchors_failed = 0
    for tree, html_root, inv, locs in trees:
      prefix = "" if tree == "de" else tree + "/"
      page_cache: dict[str, str | None] = {}
      for e in sorted(inv, key=lambda e: e.name):
        if not e.is_python or e.role not in MEMBER_ROLES or e.name in seen:
            continue
        loc = locs.get(e.name)
        if loc:
            rel, anchor, role = loc[0] + ".html", loc[1] or e.name, loc[2]
        else:
            # NB: strip the anchor *before* the .html test — uris normally carry
            # "page.html#anchor", and testing endswith('.html') on the raw uri
            # silently drops every anchored member.
            rel_full = e.uri or ""
            if "#" in rel_full:
                rel, anchor = rel_full.split("#", 1)
            else:
                rel, anchor = rel_full, e.name
            if not rel.endswith(".html"):
                anchors_failed += 1
                continue
            role = e.role
        if rel not in page_cache:
            f = html_root / rel
            page_cache[rel] = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else None
        raw = page_cache[rel]
        if raw is None:
            anchors_failed += 1
            continue
        try:
            ex = extract_anchor(raw, anchor)
        except Exception as exc:  # noqa: BLE001
            skipped.append(f"{e.name}: {type(exc).__name__}: {exc}")
            ex = None
        if ex is None:
            anchors_failed += 1
            continue
        # Same module rule as the autosummary rows above — there are two insert
        # sites for members, and the anchor-derived ones are the majority (6397 of
        # 7232 in 2026), so fixing only the first one changes nothing observable.
        insert("member", e.name, e.name, module_of(e.name, class_names),
               prefix + category_of(str(Path(rel).parent)), role, ex.signature, ex.summary, ex.content,
               f"{prefix}{rel}#{anchor}")
        seen.add(e.name)
        n_members += 1
        anchors_added += 1
    if verbose:
        print(f"  anchors: +{anchors_added} virtual members, {anchors_failed} unresolved")

    categories: dict[str, int] = {}
    for cat, cnt in conn.execute("SELECT category, COUNT(*) FROM docs GROUP BY category ORDER BY category"):
        categories[cat] = cnt

    for k, v in {
        "ads_root": str(ads_root),
        "ads_version": ver,
        "ads_product": product,
        "builder_version": BUILDER_VERSION,
        "n_members": str(n_members),
        "n_pages": str(n_pages),
        "n_sections": str(n_sections),
        "n_guides_authored": str(len(authored_names)),
        "guide_sources": json.dumps({name: path.relative_to(guides_root).as_posix()
                                     for name, path in authored}),
        "n_inventory": str(n_inventory_total),
        "doc_trees": ",".join(t for t, _, _, _ in trees),
        "n_skipped": str(len(skipped)),
    }.items():
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, v))
    conn.commit()

    meta = {
        "ads_root": str(ads_root),
        "ads_version": ver,
        "ads_product": product,
        "builder_version": BUILDER_VERSION,
        "n_members": n_members,
        "n_pages": n_pages,
        "n_sections": n_sections,
        "n_guides_authored": len(authored_names),
        "n_inventory": n_inventory_total,
        "n_skipped": len(skipped),
        "categories": categories,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if skipped:
        (out_dir / "skipped.log").write_text("\n".join(skipped) + "\n", encoding="utf-8")
    if verbose:
        print(f"corpus/{ver}: {n_members} members, {n_pages} pages, "
              f"{n_sections} section pages, "
              f"{n_inventory_total} inventory entries, {len(skipped)} skipped → {out_dir}")
    return meta


def locate_html(ads_root: Path) -> Path:
    return ads_root / DOC_REL_PATH


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--ads-root", type=Path, help="ADS installation root (HPEESOF_DIR); read-only")
    src.add_argument("--html", type=Path, help="direct path to a sphinx html dir (testing)")
    ap.add_argument("--tree", action="append", default=None, metavar="NAME",
                    help="with --ads-root, restrict to named doc trees (e.g. --tree de); default: all")
    ap.add_argument("--out", type=Path, default=None, help="output dir (default corpus/<ads_version>)")
    ap.add_argument("--version-tag", default=None, help="override the version id used for the corpus dir")
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent,
                    help="repo root that holds corpus/ (default: parent of tools/)")
    ap.add_argument("--guides-dir", type=Path, default=None,
                    help="dir of authored markdown guides to merge (default <repo>/docs_corpus/guides)")
    ap.add_argument("--no-authored-guides", action="store_true",
                    help="build only from the ADS sphinx trees")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args(argv)

    if args.ads_root:
        ads_root = args.ads_root
        installation_metadata(ads_root)
        roots = [(t, p) for t, p in discover_html_roots(ads_root) if not args.tree or t in args.tree]
        if not roots:
            raise SystemExit(f"no Python HTML documentation in the central or component layouts under {ads_root}"
                             + (f" for --tree {','.join(args.tree)}" if args.tree else ""))
        target: object = roots
    else:
        html_root = args.html
        ads_root = html_root.parent.parent.parent.parent if html_root.parts else Path(".")
        target = html_root
    out = args.out or (args.repo / "corpus" / (args.version_tag or ads_version_of(ads_root)[0]))
    guides = None
    if not args.no_authored_guides:
        guides = args.guides_dir or (args.repo / "docs_corpus" / "guides")
    build(ads_root, target, out, version_tag=args.version_tag, verbose=not args.quiet,
          guides_root=guides)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
