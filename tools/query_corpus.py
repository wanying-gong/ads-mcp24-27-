#!/usr/bin/env python3
"""Query a corpus built by ``tools/build_docs_corpus.py``.

This developer preview uses the shared SQLite schema and a simple BM25 ordering.
Production retrieval, normalization and ranking live in ``mcp/crates/docs-index``.
Use the MCP search quality gate to evaluate production results.

Examples
--------
    tools/query_corpus.py "create schematic"
    tools/query_corpus.py --corpus corpus/641.update2.1 --kind member "workspace writable library"
    tools/query_corpus.py --module keysight.ads.de.db "create instance"
    tools/query_corpus.py --categories
    tools/query_corpus.py --get keysight.ads.de.Workspace
    tools/query_corpus.py --json "padstack" | jq -r '.[0].name'
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# (name, title, module, summary, content) — mirrors the FTS5 column order.
WEIGHTS = "10.0, 8.0, 3.0, 2.0, 1.0"


def default_corpus(repo: Path = ROOT) -> Path | None:
    """Newest corpus in ``corpus/`` (there is usually one per ADS version)."""
    cands = sorted((repo / "corpus").glob("*/index.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0].parent if cands else None


def _fts_expression(query: str) -> str:
    """Turn free text into a safe FTS5 MATCH expression.

    Strips FTS5 operators (a user typing ``AND`` or ``"..."`` must not break the
    query), then ORs prefix terms so that short queries still return something.
    """
    tokens = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    if not tokens:
        return ""
    terms = [f'"{t}"' for t in tokens]
    exact = " AND ".join(terms)
    loose = " OR ".join(f'"{t}"*' for t in tokens)
    return f"{exact} OR {loose}"


def search(corpus: Path, query: str, kind: str | None = None, module: str | None = None,
           limit: int = 8) -> list[dict]:
    conn = sqlite3.connect(f"{corpus / 'index.db'}")
    conn.row_factory = sqlite3.Row
    expr = _fts_expression(query)
    if not expr:
        conn.close()
        return []
    where, params = [], []
    if expr:
        where.append("docs_fts MATCH ?")
        params.append(expr)
    if kind:
        where.append("d.kind = ?")
        params.append(kind)
    if module:
        where.append("d.module LIKE ?")
        params.append(f"%{module}%")
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    # NB: MATCH may only appear in WHERE, never inside a CASE/select expression
    # (sqlite rejects it with "unable to use function MATCH in the requested context").
    score = f"bm25(docs_fts, {WEIGHTS})" if expr else "0"
    rows = conn.execute(
        f"""SELECT d.id, d.kind, d.name, d.title, d.module, d.role, d.signature, d.summary,
                   d.detail_path, d.page_file, {score} AS score
            FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid
            {clause}
            ORDER BY score ASC LIMIT ?""",
        [*params, limit * 3],
    ).fetchall()
    conn.close()

    out: list[dict] = []
    ql = query.lower()
    for r in rows:
        d = dict(r)
        # Exact/qualified name hits beat BM25 — mirrors a "keyword field" in the
        # Preview ordering: `Workspace` must outrank prose that
        # merely mentions a workspace.
        exact = 0.0
        if d["name"].lower() == ql:
            exact = -1000.0
        elif d["name"].lower().endswith("." + ql):
            exact = -500.0
        elif ql in d["name"].lower():
            exact = -100.0
        d["score"] = d["score"] + exact
        out.append(d)
    out.sort(key=lambda d: d["score"])
    return out[:limit]


def snippet(d: dict, width: int = 200) -> str:
    text = (d.get("summary") or "").strip().replace("\n", " ")
    return (text[: width] + "…") if len(text) > width else text


def get_page(corpus: Path, name: str) -> str:
    conn = sqlite3.connect(f"{corpus / 'index.db'}")
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM docs WHERE name = ? OR detail_path = ? LIMIT 1", (name, name)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM docs WHERE name LIKE ? LIMIT 1", (f"%{name}%",)).fetchone()
    conn.close()
    if row is None:
        raise SystemExit(f"no such document: {name}")
    d = dict(row)
    body = (corpus / d["page_file"]).read_text(encoding="utf-8", errors="replace")
    header = (f"# {d['name']}\n"
              + (f"signature: {d['signature']}\n" if d.get("signature") else "")
              + f"kind: {d['kind']}  role: {d['role']}  module: {d['module'] or '-'}\n"
              + f"detail_path: {d['detail_path']}\n" + "-" * 60 + "\n")
    return header + body


def categories(corpus: Path) -> dict:
    return json.loads((corpus / "meta.json").read_text())["categories"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("query", nargs="?", help="free-text query")
    ap.add_argument("--corpus", type=Path, default=None, help="corpus dir (default: newest under corpus/)")
    ap.add_argument("--kind", choices=["member", "page"], help="restrict to API members or guide pages")
    ap.add_argument("--module", help="substring filter on the module, e.g. keysight.ads.de.db")
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--get", metavar="NAME", help="print one document's full text (get_docs analogue)")
    ap.add_argument("--categories", action="store_true", help="print the top-level category index")
    args = ap.parse_args(argv)

    corpus = args.corpus or default_corpus()
    if corpus is None or not (corpus / "index.db").exists():
        print("no corpus found — run tools/build_docs_corpus.py --ads-root <root> first", file=sys.stderr)
        return 2

    if args.categories:
        print(json.dumps(categories(corpus), indent=2, sort_keys=True))
        return 0
    if args.get:
        print(get_page(corpus, args.get))
        return 0
    if not args.query:
        ap.error("a query is required (or use --get/--categories)")

    hits = search(corpus, args.query, kind=args.kind, module=args.module, limit=args.limit)
    if args.json:
        print(json.dumps([{k: h[k] for k in ("name", "kind", "title", "module", "role", "signature",
                                             "detail_path", "score")} for h in hits], indent=2))
        return 0
    if not hits:
        print(f"(no hits) corpus={corpus.name} query={args.query!r}")
        return 1
    print(f"corpus={corpus.name}  query={args.query!r}  kind={args.kind or 'any'}  → {len(hits)} hit(s)")
    for i, h in enumerate(hits, 1):
        sig = f"  ⟪{h['signature']}⟫" if h.get("signature") else ""
        print(f"{i:2}. [{h['score']:8.1f}] {h['name']}  ({h['role']}){sig}")
        print(f"     {snippet(h)}")
        print(f"     {h['detail_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
