#!/usr/bin/env python3
"""Check format evidence and missing-format refusal against each selected index."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from mcp_test_client import unpack
from setup_runtime import ROOT, atomic_json
from verify_docs_parity import index_environment
from verify_protocol_matrix import Pipe

FIXTURE = ROOT / "tests/fixtures/docs/format_queries.json"


def has_format(text: str, format_: str) -> bool:
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return format_ in re.findall(r"[a-z0-9]+", text.casefold())


def queries(path: Path) -> list[dict]:
    rows = json.loads(path.read_text(encoding="utf-8"))["queries"]
    if not rows or len({r["query"] for r in rows}) != len(rows):
        raise ValueError("Format queries must be nonempty and unique")
    if any(
        not r["query"].strip()
        or r["format"] not in {"csv", "touchstone", "hdf5", "mdf"}
        for r in rows
    ):
        raise ValueError("Invalid format query fixture")
    return rows


def check_hits(hits, documents: dict, format_: str):
    available = sum(has_format(text, format_) for text in documents.values())
    if bool(hits) != bool(available):
        raise AssertionError(
            f"{format_}: format documents={available}, returned hits={len(hits)}"
        )
    for hit in hits:
        key = (hit["name"], hit["path"].removeprefix("docs:"))
        if key not in documents or not has_format(documents[key], format_):
            raise AssertionError(
                f"Returned document lacks {format_} evidence: {hit['name']}"
            )
    return available


def evaluate(corpus: Path, binary: Path, cases: list[dict]) -> dict:
    with closing(
        sqlite3.connect((corpus / "index.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        stamp = db.execute("SELECT value FROM meta WHERE key='ads_version'").fetchone()[
            0
        ]
        documents = {}
        for kind, module, name, title, content in db.execute(
            "SELECT kind,module,name,title,content FROM docs"
        ):
            if kind == "member":
                short = (
                    name[len(module) + 1 :]
                    if module and name.startswith(module + ".")
                    else name
                )
                path = (
                    f"api/{module}/{short}"
                    if module and name.startswith(module + ".")
                    else f"api/{name}"
                )
            else:
                path = name.removesuffix(".html")
            documents[(name, path)] = " ".join((name, title, content))
    result = {"build": stamp, "queries": []}
    with tempfile.TemporaryDirectory(prefix="adsmcp-format-home-") as home:
        pipe = Pipe(
            [str(binary.resolve())], index_environment(corpus, Path(home)), "formats"
        )
        try:
            pipe.initialize()
            for case in cases:
                query, format_ = case["query"], case["format"]
                reply = unpack(
                    pipe.request(
                        "tools/call",
                        {"name": "search_docs", "arguments": {"query": query}},
                    )
                )
                if reply.get("isError") or "rpc_error" in reply:
                    raise AssertionError(f"Search failed for {query}")
                payload = reply["payload"]
                if payload == f"No results found for '{query}'.":
                    payload = []
                if not isinstance(payload, list):
                    raise AssertionError(f"Invalid search reply for {query}")
                available = check_hits(payload, documents, format_)
                result["queries"].append(
                    {
                        "query": query,
                        "format": format_,
                        "format_document_count": available,
                        "hit_names": [h["name"] for h in payload],
                    }
                )
        finally:
            pipe.close()
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, action="append", required=True)
    parser.add_argument(
        "--binary", type=Path, default=ROOT / "mcp/target/debug/ads-mcp-classic"
    )
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    report = {
        "status": "PASS",
        "scope": "Installed-document format evidence, not software format capability",
        "versions": [],
    }
    try:
        cases = queries(args.fixture)
        for corpus in args.corpus:
            result = evaluate(corpus.resolve(), args.binary, cases)
            report["versions"].append(result)
            print(f"{result['build']}: {len(result['queries'])} format queries passed")
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        AssertionError,
        sqlite3.Error,
    ) as error:
        report.update(status="FAIL", error=str(error))
    atomic_json(args.report, report)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
