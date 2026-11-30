#!/usr/bin/env python3
"""Judge production search against explicit, version-resolvable relevance cases.

This supplements the older broad-fragment smoke gate. It tests default auto routing,
repeatability, unknown-query behaviour, and version isolation over each real corpus.
Reports retain identifiers/ranks only, never installed documentation bodies.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from mcp_test_client import unpack
from setup_runtime import ROOT, atomic_json
from verify_docs_parity import index_environment
from verify_protocol_matrix import Pipe

# Targets are documentation identifiers, not synthetic API replacements. A prefix
# ending in '*' accepts members of that documented class for a conceptual query.
CASES = [
    ("旋转元件", ["{design}.Instance.orient", "{design}.Ref.orient"]),
    ("移动元件", ["{design}.Instance.move"]),
    ("刷新元件标注", ["{design}.Instance.update_item_annotation"]),
    ("参数修改回调", ["{design}.Instance.invoke_item_parameter_changed_callback", "keysight.ads.de.db.invoke_parameter_changed_callback"]),
    ("创建RFPro视图", ["keysight.ads.emtools.create_empro_view", "keysight.ads.de.experimental.pro_view.create_pro_view"]),
    ("更新RFPro视图", ["keysight.ads.emtools.update_empro_view"]),
    ("Workspace", ["keysight.ads.de.Workspace"]),
    ("substrate", ["keysight.ads.subst.Substrate"]),
    ("add an instance to a design", ["{design}.Design.add_instance"]),
    ("openWorkspace", ["keysight.ads.de.open_workspace"]),
    ("open_workspace(", ["keysight.ads.de.open_workspace"]),
    ("打开工作区", ["keysight.ads.de.open_workspace"]),
    ("保存设计", ["{design}.Design.save_design"]),
    ("生成网表", ["{design}.Design.generate_netlist", "keysight.ads.de.generate_netlist"]),
    ("save design", ["{design}.Design.save_design"]),
    ("close a design", ["{design}.Design.close_design"]),
    ("generate a netlist", ["{design}.Design.generate_netlist", "keysight.ads.de.generate_netlist"]),
    ("import touchstone", ["{data}.TouchstoneReadOptions*"]),
    ("read s parameters", ["{data}.SMatrixIOReadOptions*"]),
    ("delete component", ["{design}.Instance.delete_object"]),
    ("open library", ["keysight.ads.de.Workspace.open_library", "keysight.ads.de.Library.open"]),
    ("is the library open", ["keysight.ads.de.library_is_open", "keysight.ads.de.Library.is_open", "keysight.ads.de.is_open_library_in_workspace"]),
    ("deprecated API", ["{deprecations}"]),
    ("读取数据集", ["keysight.ads.dataset.open_dataset_for_reading", "{data}.DataFile.read_as_block", "{data}.DataFile.read_as_group"]),
    ("create layout", ["{design}.create_layout"]),
    ("{design}.Design.add_instance", ["{design}.Design.add_instance"]),
]

# Verified absent from this build's installed manuals. Other missing targets
# remain failures: an extraction regression must not silently shrink the suite.
UNAVAILABLE_CASES = {"623.update2.3": {
    "close a design", "import touchstone", "read s parameters", "delete component", "deprecated API", "移动元件",
}, "602.update2.2": {
    "更新RFPro视图",
    "close a design", "import touchstone", "read s parameters", "delete component", "deprecated API", "移动元件",
}}


def matches(name: str, target: str) -> bool:
    return name.startswith(target[:-1]) if target.endswith("*") else name == target


def rank(hits: list[dict], targets: list[str]) -> int | None:
    return next((number for number, hit in enumerate(hits, 1)
                 if any(matches(hit["name"], target) for target in targets)), None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, action="append", required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "mcp/target/debug/ads-mcp-classic")
    parser.add_argument("--baseline", type=Path, help="optional earlier identifier observations")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    baseline = json.loads(args.baseline.read_text()) if args.baseline else {}
    report = {"created_at": datetime.now(timezone.utc).isoformat(),
              "binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
              "policy": "explicit targets; top-1 and top-5; baseline rank limited to its recorded five hits",
              "versions": []}
    failures = []
    for corpus in args.corpus:
        corpus = corpus.resolve()
        with sqlite3.connect(corpus / "index.db") as db:
            stamp = db.execute("SELECT value FROM meta WHERE key='ads_version'").fetchone()[0]
            names = {row[0] for row in db.execute("SELECT name FROM docs")}
        data = "keysight.datatools" if "keysight.datatools.read_file" in names else "keysight.pwdatatools"
        design = ("keysight.ads.de.db_uu" if "keysight.ads.de.db_uu.Design" in names
                  else "keysight.ads.de.experimental_uu.db")
        deprecated = next((name for name in sorted(names) if name.endswith("deprecations.html")), "")
        result = {"version": stamp, "corpus": str(corpus), "cases": [], "unavailable_cases": []}
        earlier = {row["query"]: row["top"] for row in baseline.get(stamp, [])}
        with tempfile.TemporaryDirectory(prefix="search-quality-") as home:
            env = index_environment(corpus, Path(home))
            env["ADS_MCP_DOCS_BACKEND"] = "auto"
            pipe = Pipe([str(args.binary.resolve())], env, "quality")
            try:
                pipe.initialize()

                def search(query):
                    reply = unpack(pipe.request("tools/call", {"name": "search_docs", "arguments": {"query": query}}))
                    payload = reply["payload"]
                    if reply["isError"]:
                        raise AssertionError(f"Search failed: {reply}")
                    if isinstance(payload, str) and payload == f"No results found for '{query}'.":
                        return []
                    if not isinstance(payload, list):
                        raise AssertionError(f"Unexpected search result: {reply}")
                    return [{key: hit[key] for key in ("name", "path", "score")} for hit in payload]

                result["deterministic"] = True
                for query, patterns in CASES:
                    query = query.format(design=design)
                    targets = [pattern.format(data=data, design=design, deprecations=deprecated) for pattern in patterns]
                    if not any(any(matches(name, target) for name in names) for target in targets):
                        if query not in UNAVAILABLE_CASES.get(stamp, set()):
                            raise AssertionError(f"Judgment cannot resolve in {stamp}: {query}: {targets}")
                        # Only judge ranking for APIs actually documented in this build.
                        # Missing targets are disclosed separately, never counted as hits.
                        result["unavailable_cases"].append({"query": query, "targets": targets,
                            "reason": "No target in the selected build's documentation"})
                        print(f"UNAVAILABLE {stamp}: {query}: {targets}")
                        continue
                    hits = search(query)
                    position = rank(hits, targets)
                    result["cases"].append({"query": query, "targets": targets,
                        "rank": position, "baseline_rank": rank(earlier[query], targets) if query in earlier else None,
                        "baseline_observed": query in earlier, "top": hits[:5]})
                    if position != 1:
                        failures.append(f"{stamp}: {query}: relevant rank {position}")
                    if search(query) != hits:
                        result["deterministic"] = False
                        failures.append(f"{stamp}: {query}: unstable ordering")
                result["unknown_queries_empty"] = True
                for query in ("完全不存在的术语龘龘", "zz_adsmcp_missing_zz", "!!!"):
                    if search(query):
                        result["unknown_queries_empty"] = False
                        failures.append(f"{stamp}: unrelated results for {query!r}")
                foreign = "keysight.pwdatatools" if data == "keysight.datatools" else "keysight.datatools"
                if search("touchstone") and any(hit["name"].startswith(foreign + ".") for hit in search("touchstone")):
                    failures.append(f"{stamp}: foreign version namespace leaked")
                result["namespace"] = data
            finally:
                pipe.close()
        rows = result["cases"]
        if not rows:
            raise AssertionError(f"No relevance judgments could be evaluated for {stamp}")
        result["top1"] = sum(row["rank"] == 1 for row in rows)
        result["top5"] = sum(row["rank"] is not None and row["rank"] <= 5 for row in rows)
        result["mrr"] = round(sum(1 / row["rank"] if row["rank"] else 0 for row in rows) / len(rows), 4)
        result["baseline_cases"] = sum(row["baseline_observed"] for row in rows)
        result["baseline_top1"] = sum(row["baseline_observed"] and row["baseline_rank"] == 1 for row in rows)
        report["versions"].append(result)
        print(f"{stamp}: top1={result['top1']}/{len(rows)}, top5={result['top5']}/{len(rows)}, MRR={result['mrr']}")
    report["failures"] = failures
    report["status"] = "PASS" if not failures else "FAIL"
    atomic_json(args.report.resolve(), report)
    for failure in failures:
        print("FAIL:", failure)
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
