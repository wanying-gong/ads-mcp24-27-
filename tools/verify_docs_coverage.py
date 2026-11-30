#!/usr/bin/env python3
"""Gate: can our server serve every page the official docs surface has?

The reference
is `tests/fixtures/docs/native_corpus_spec.json` (built by tools/native_corpus_spec.py: official paths,
kinds and API identifiers — no prose), and the test is behavioural: for each official path we
call our own `get_docs` and require a non-error answer.

Why behavioural and not a set comparison against `docs.name`: our rows are keyed by the
sphinx name (`keysight.ads.de.Workspace`) while the official vocabulary is
`api/keysight.ads.de/Workspace`, and the mapping lives in `name_candidates()` in
mcp/crates/docs-index/src/lib.rs — including the case that trips up a naive implementation,
`api/keysight.ads.de.app/dds.exec_python`, whose split point is the *module* boundary, not the
last dot. Reimplementing that mapping here would let the gate drift from the code it audits.

Two verdicts, deliberately separated:
  * `unserved`  — official has it, we 404. Either alias it (api/*) or write the page (guides,
    skills, examples). The gate fails on these.
  * `shape`     — we serve it but with a different `kind`. Stock-compatible shape is
    contractual, so this fails too.

Usage
-----
  python3 tools/verify_docs_coverage.py --corpus corpus/650.shp
  python3 tools/verify_docs_coverage.py --corpus corpus/641.update2.1 --list-missing
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from verify_docs_parity import McpClient, index_environment  # noqa: E402

SPEC = ROOT / "tests/fixtures/docs/native_corpus_spec.json"
BIN = ROOT / "mcp/target/debug/ads-mcp-classic"


# Page kinds that stock (and therefore we) answer as a JSON object with a `kind` field.
JSON_KINDS = ("module", "category", "guide", "example", "skill")


def payload_is_empty(payload: object) -> bool:
    """Nothing there is nothing there — a 200 with an empty body is not a served page.

    This is the hole the gate used to have: `isError == False` *was* the served criterion, so a
    server answering every official path with an empty result, or with a JSON-RPC error that the
    client translated into an empty success, printed `served 829 … PASS`.
    """
    if payload is None:
        return True
    if isinstance(payload, str):
        return not payload.strip()
    if isinstance(payload, (dict, list, tuple, set)):
        return len(payload) == 0
    return False


def classify(pages: dict[str, dict], answers: dict[str, tuple[bool, object]],
             paths: list[str], index_kind: str | None = None
             ) -> tuple[list[str], list[str], list[str]]:
    """Split the official paths into (unserved, empty_payload, shape_bad).

    A path is *served* only when all three hold: the call did not error, the payload is non-empty,
    and the payload's shape is what the official spec says it must be. Kept free of subprocesses so
    `tests/test_verify_docs_coverage.py` can feed it a fake answer table — including the one where
    every single request fails.
    """
    unserved: list[str] = []
    empty: list[str] = []
    shape_bad: list[str] = []
    for path in paths:
        if path not in answers:
            unserved.append(path)          # never asked, never answered
            continue
        is_err, payload = answers[path]
        missing = (isinstance(payload, str) and payload ==
                   f"Page '{path.removeprefix('docs:')}' not found. Use get_docs(\"\") for the top-level index.")
        error_payload = isinstance(payload, dict) and ("error" in payload or payload.get("success") is False)
        if is_err or missing or error_payload:
            unserved.append(path)
            continue
        if payload_is_empty(payload):
            # An empty body is a miss, not a pass — and it is reported separately so "the corpus
            # is empty" cannot masquerade as "coverage is complete".
            empty.append(path)
            unserved.append(path)
            continue
        want = (pages.get(path) or {}).get("kind")
        if want is None and path == "" and index_kind:
            want = index_kind
        got = payload.get("kind") if isinstance(payload, dict) else None
        # Stock answers member pages as plain text with no kind field, so a missing kind is
        # only a divergence where the official page *is* a JSON page.
        if want in JSON_KINDS and got != want:
            shape_bad.append(path)
    return unserved, empty, shape_bad


def serve_paths(corpus: pathlib.Path, paths: list[str]) -> dict[str, tuple[bool, object]]:
    """Ask our server for each path; returns path -> (is_error, parsed_or_text).

    Our binary selects its corpus through `ADS_MCP_CORPUS` (the flag name `--docs-dir` belongs
    to stock), and needs a HOME it may read session records from — the same sandbox the other
    harnesses use.
    """
    import os
    import tempfile
    home = pathlib.Path(tempfile.mkdtemp(prefix="ads-mcp-cov-home-"))
    env = index_environment(corpus, home)
    client = McpClient([str(BIN)], env)
    out: dict[str, tuple[bool, object]] = {}
    try:
        for path in paths:
            is_err, text = client.tool("get_docs", {"path": path})
            try:
                payload = json.loads(text)
            except ValueError:
                payload = text
            out[path] = (is_err, payload)
    finally:
        client.close()
        __import__("shutil").rmtree(home, ignore_errors=True)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True, help="corpus dir with index.db")
    ap.add_argument("--spec", default=str(SPEC))
    ap.add_argument("--list-missing", action="store_true", help="print every unserved path")
    ap.add_argument("--min-served", type=int, default=0, help="ratchet: fail if fewer than N "
                        "official paths are served. Full parity is not reached yet, and a gate "
                        "that is permanently red gets ignored, so the matrix pins today's number "
                        "and only allows it to go up — a coverage regression still breaks the build.")
    ap.add_argument("--allow-missing", default="", help="comma-separated prefixes tolerated "
                        "(for work still in flight); the count is always printed")
    ap.add_argument("--gaps", default=str(ROOT / "tests" / "fixtures" / "docs" / "coverage_gaps.json"),
                    help="checked-in declaration of the official pages we do not serve, keyed by "
                         "corpus stamp. The gate compares the measured set with it *exactly*: a "
                         "new gap breaks the build, and so does a gap that silently disappeared "
                         "(that means the file was not shrunk). Paths only — no Keysight text.")
    ap.add_argument("--write-gaps", action="store_true",
                    help="record today's unserved paths into --gaps and exit 0 (audited refresh)")
    args = ap.parse_args(argv)

    corpus = pathlib.Path(args.corpus)
    if not (corpus / "index.db").is_file():
        raise SystemExit(f"no index.db under {corpus}")
    if not BIN.is_file():
        raise SystemExit(f"build the server first: cargo build --manifest-path {ROOT/'mcp/Cargo.toml'}")
    spec = json.loads(pathlib.Path(args.spec).read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        print(f"FAIL: {args.spec} is not an object — no official vocabulary to check against")
        return 1
    pages = spec.get("pages")
    if not isinstance(pages, dict) or not pages:
        # `spec["pages"]` missing/empty used to leave `paths == [""]`, i.e. one request, and a
        # gate that reported `served 1 / 1 PASS` for checking nothing at all.
        print(f"FAIL: {args.spec} carries no usable 'pages' map "
              f"(got {type(pages).__name__} with {len(pages) if isinstance(pages, (dict, list)) else '?'} "
              "entries) — official-page coverage cannot be measured from an empty reference. "
              "Rebuild it: python3 tools/native_corpus_spec.py")
        return 1
    bad = [k for k, v in pages.items() if not isinstance(v, dict)]
    if bad:
        print(f"FAIL: {args.spec} has {len(bad)} page entries that are not objects, e.g. {bad[:3]}")
        return 1
    index_kind = (spec.get("index") or {}).get("kind") if isinstance(spec.get("index"), dict) else None

    # The official "" index is what our top level answers; the `index` path is an alias of it.
    paths = sorted(pages) + [""]
    allow = tuple(p for p in args.allow_missing.split(",") if p)

    try:
        answers = serve_paths(corpus, paths)
    except Exception as exc:  # noqa: BLE001 - transport breakdown must be a red, not a traceback
        print(f"FAIL: our server broke the transport while answering the official paths: {exc}",
              file=sys.stderr)
        return 1
    if len(answers) != len(paths):
        print(f"FAIL: asked for {len(paths)} official paths, got {len(answers)} answers — the "
              "answer table lost requests")
        return 1
    if not answers:
        print("SKIPPED: no official path was requested — nothing was covered")
        return 77
    unserved, empty, shape_bad = classify(pages, answers, paths, index_kind)
    shape_bad = [(p, (pages.get(p) or {}).get("kind"),
                  (answers[p][1].get("kind") if isinstance(answers[p][1], dict) else None))
                 for p in shape_bad]

    n = len(paths)
    served = n - len(unserved)
    print(f"corpus {corpus.name}: official {n} paths "
          f"(+top-level index) — served {served}, unserved {len(unserved)}, "
          f"shape mismatches {len(shape_bad)}"
          + (f" [ratchet {args.min_served}]" if args.min_served else ""))
    print(f"  payload-empty answers (treated as unserved): {len(empty)}"
          + (f" e.g. {empty[:4]}" if empty else ""))
    by_cat: dict[str, int] = {}
    for p in unserved:
        by_cat[p.split("/")[0] if p else "index"] = by_cat.get(p.split("/")[0] if p else "index", 0) + 1
    if by_cat:
        print("  unserved by category:", ", ".join(f"{k}={v}" for k, v in sorted(by_cat.items())))

    # Declared gaps, compared as sets. A prefix allow-list would let a new 404 hide inside a
    # known-bad category, so the file names every path and the comparison is exact in both
    # directions: more unserved than declared is a regression, fewer means the declaration is a
    # lie that has to be deleted.
    gaps_path = pathlib.Path(args.gaps)
    declared: list[str] = []
    if gaps_path.is_file():
        declared = json.loads(gaps_path.read_text(encoding="utf-8")).get(corpus.name, [])
    declared_set = set(declared)

    hard = [p for p in unserved
            if p not in declared_set and not (allow and p.startswith(allow))]
    if args.list_missing or hard:
        for p in (unserved if args.list_missing else hard)[: (1000 if args.list_missing else 40)]:
            print(f"    MISSING {p}")
    for p, want, got in shape_bad[:20]:
        print(f"    SHAPE   {p}: official kind={want}, ours kind={got}")

    if args.write_gaps:
        if served == 0:
            # Recording "everything is a gap" from a run where the server answered nothing would
            # turn a broken build into a permanent, blessed blind spot.
            print("\nFAIL: refusing --write-gaps: nothing was served, so there is no trustworthy "
                  "gap set to record")
            return 1
        data = json.loads(gaps_path.read_text(encoding="utf-8")) if gaps_path.is_file() else {}
        data[corpus.name] = sorted(unserved)
        gaps_path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {len(unserved)} declared gaps for {corpus.name} into {gaps_path}")
        return 0
    stale = sorted(declared_set - set(unserved))
    if hard:
        print(f"\nFAIL: {len(hard)} official pages stopped being served — a coverage "
              "regression, not a known gap:")
        for p in hard[:20]:
            print(f"    NEW     {p}")
    if stale:
        print(f"\nFAIL: {len(stale)} declared gaps are served today — the declaration is out of "
              f"date, shrink it (or refresh with --write-gaps): {stale[:10]}")

    if served == 0:
        print("\nFAIL: not one official page was served with a non-empty, correctly shaped "
              "payload — this is a broken server or a broken corpus, not full coverage")
    if hard or shape_bad or served < args.min_served or stale or served == 0:
        if served < args.min_served:
            print(f"\nFAIL: served {served} < ratchet {args.min_served} — official-page coverage "
                  "went backwards")
        print(f"\nFAIL: {len(hard)} undeclared unserved of {len(unserved)} unserved "
              f"({len(declared)} declared), {len(shape_bad)} shape mismatches")
        return 1
    print(f"PASS: every official page is served with the official kind, except the "
          f"{len(declared)} declared in {gaps_path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
