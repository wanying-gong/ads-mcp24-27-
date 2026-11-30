#!/usr/bin/env python3
"""Check 40 unchanged user queries against explicit, build-resolvable document IDs.

Missing targets are declared per complete build, reported separately, and never
counted as ranking successes. New or stale missing-target declarations fail.
Optional stock comparison is informational: the selected corpus defines relevance.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from setup_runtime import ROOT, atomic_json
from verify_docs_parity import McpClient, index_environment
import stock_paths

V24, V25, V26, V27 = "602.update2.2", "623.update2.3", "641.update2.1", "650.shp"
OLD = (V24, V25)
SIMULATION = (
    "pypde/docs/examples/ex_create_sim_and_plot.html",
    "pypde/docs/examples/design_creation/ex_create_sim_and_plot.html",
    "edatoolbox/How-To/circuit_sim.html",
    "skills/simulate-and-plot",
    "keysight.edatoolbox.ads.CircuitSimulator",
)


@dataclass(frozen=True)
class Case:
    query: str
    targets: tuple[str, ...]
    unavailable: tuple[str, ...] = ()
    reason: str = ""
    requires: tuple[str, ...] = ()

    def resolve(
        self, names: set[str], context: dict[str, str], build: str
    ) -> list[str]:
        requested = [name.format(**context) for name in self.targets]
        found = [name for name in requested if name in names]
        if any(name not in names for name in self.requires):
            found = []
        if build in self.unavailable:
            if found:
                raise ValueError(
                    f"Stale missing-target declaration: {build}: {self.query}: {found}"
                )
            if not self.reason:
                raise ValueError(f"Missing target needs a reason: {self.query}")
            return []
        if not found:
            raise ValueError(f"Unresolved judgment: {build}: {self.query}: {requested}")
        return found


CASES = (
    Case("workspace", ("keysight.ads.de.Workspace",)),
    Case("open a workspace", ("keysight.ads.de.open_workspace",)),
    Case("active workspace", ("keysight.ads.de.active_workspace",)),
    Case("create schematic", ("{design}.create_schematic",)),
    Case("add an instance to a design", ("{design}.Design.add_instance",)),
    Case("add_instance", ("{design}.Design.add_instance",)),
    Case(
        "writable library names", ("keysight.ads.de.Workspace.writable_library_names",)
    ),
    Case("create a new library", ("keysight.ads.de.create_new_library",)),
    Case(
        "is the library open",
        (
            "keysight.ads.de.library_is_open",
            "keysight.ads.de.Library.is_open",
            "keysight.ads.de.is_open_library_in_workspace",
        ),
    ),
    Case(
        "cellview", ("keysight.ads.de.CellviewRef", "keysight.ads.de.cellview_exists")
    ),
    Case("dataset", ("keysight.ads.dataset.Dataset",)),
    Case("plot a dataset", ("dds/examples/ex_crq_extraction.html", *SIMULATION)),
    Case("simulation", SIMULATION),
    Case(
        "run a simulation",
        (
            *SIMULATION,
            "keysight.edatoolbox.ads.CircuitSimulator.run",
            "keysight.edatoolbox.ads.CircuitSimulator.run_netlist",
        ),
    ),
    Case(
        "em simulation",
        (
            "keysight.ads.de.experimental.pro_view.create_pro_view",
            "keysight.ads.emtools.create_empro_view",
            "keysight.ads.emtools.EmproSetup",
            "em/examples/ex_create_rfpro_view.html",
            "emtools/examples/rfpro/index.html",
            "emtools/examples/rfpro/ex_create_rfpro_view.html",
            "edatoolbox-ipc/examples/rfpro/index.html",
            "edatoolbox/How-To/sipro.html",
        ),
    ),
    Case(
        "mesh",
        ("{design}.MomentumMesh",),
        OLD,
        "No MomentumMesh reference in these installed Python manuals; this says nothing about native meshing capability.",
    ),
    Case(
        "layer stack",
        (
            "keysight.ads.subst.Substrate",
            "keysight.ads.subst.Substrate.layers",
            "technology/substrates",
        ),
    ),
    Case("substrate", ("keysight.ads.subst.Substrate",)),
    Case("via", ("{design}.Via",)),
    Case(
        "touchstone file",
        (
            "{data}.DataFile.is_touchstone",
            "{data}.DataFileFormat.TOUCHSTONE",
            "{data}.TouchstoneReadOptions",
        ),
        (V24,),
        "No Touchstone reference in this build's indexed Python manuals.",
    ),
    Case(
        "export s-parameters",
        (
            "{data}.write_file",
            "pwdatatools/api_reference/fileio/write_file.html",
            "{data}.TouchstoneWriteOptions",
            "pwdatatools/howto/work_with_s_parameter_data.html",
            "datatools/howto/work_with_s_parameter_data.html",
        ),
        (V24,),
        "This indexed Python reference has no S-parameter writer/format entry point.",
    ),
    Case(
        "netlist",
        (
            "keysight.ads.de.generate_netlist",
            "{design}.Design.generate_netlist",
            "{design}.Design.create_netlist",
            "keysight.ads.de.db.NetlistInstance",
            "keysight.ads.de.db.NetlistNode",
        ),
    ),
    Case(
        "palette",
        (
            "keysight.ads.de.app.create_layout_palette",
            "keysight.ads.de.app.create_schematic_palette",
        ),
        (V24,),
        "No ADS component-palette API reference; VS Code command-palette text is not a substitute.",
    ),
    Case(
        "design template",
        ("{dds}.DDSFile.insert_template", "{dds}.DDSFile.save_as_template"),
    ),
    Case(
        "parameterized cell",
        (
            "{design}.Design.make_pcell",
            "{design}.PCellInfo.make_pcell",
            "pydocs/howto/pcell.html",
        ),
    ),
    Case(
        "optimization",
        (
            "keysight.edatoolbox.circuit.OptimizationRange",
            "keysight.ads.ann.AnnSetup.modeler_optimizer",
            "keysight.ads.de.db.ModelParam.is_optimizable",
        ),
    ),
    Case(
        "harmonic balance",
        ("edatoolbox/Examples/ex_run_hb_simulation.html",),
        OLD,
        "No HB execution example in these indexed Python manuals; incidental licensing text does not explain execution.",
    ),
    Case(
        "load pull",
        (
            "{data}.LoadPullBlock",
            "{data}.LoadPullSweep",
            "pwdatatools/api_reference/loadpull.html",
            "pwdatatools/api_reference/loadpull/index.html",
            "pwdatatools/examples/loadpull/index.html",
            "datatools/api_reference/loadpull.html",
        ),
        (V24,),
        "No load-pull data API reference in this indexed build.",
    ),
    Case(
        "instance property",
        (
            "{design}.Instance",
            "{design}.Instance.props",
            "keysight.edatoolbox.circuit.Instance",
        ),
    ),
    Case(
        "net label",
        (
            "{design}.Design.add_net_connection_label",
            "{design}.InstPin.net_label",
            "{design}.Pin.net_label",
        ),
    ),
    Case(
        "is the ADS application running",
        ("keysight.ads.de.is_pde_app",),
        (V24,),
        "is_pde_app is absent from this indexed reference; running_automation is a different question.",
    ),
    Case(
        "call an AEL function",
        (
            "keysight.ads.ael.call",
            "keysight.ads.de.ael",
            "ael/examples/ex_calling_ael_and_python.html",
            "pypde/docs/examples/ex_calling_ael_and_python.html",
        ),
    ),
    Case(
        "build a design by connectivity",
        (
            "keysight.ads.de.experimental.DesignBuilder",
            "design/design-builder",
            "api/keysight.ads.de.experimental/Design Builder",
        ),
        (V24, V25, V26),
        "No DesignBuilder reference. NetlistStringBuilder edits strings and SmartMountPCellDesignBuilder has a different purpose.",
        requires=("keysight.ads.de.experimental.DesignBuilder",),
    ),
    Case("keysight.ads.de.Workspace", ("keysight.ads.de.Workspace",)),
    Case("keysight.ads.de", ("pypde/docs/reference/de/index.html",)),
    Case(
        "keysight.ads.de.db_uu.Design.add_instance",
        ("keysight.ads.de.db_uu.Design.add_instance",),
        (V24,),
        "The literal db_uu path is not documented in 602; its experimental_uu API is judged by the generic add_instance query.",
    ),
    Case(
        "Technology file",
        (
            "keysight.ads.de.tech.Tech",
            "keysight.ads.de.Tech",
            "keysight.ads.de.Library.tech",
            "api/keysight.ads.de.tech/Technology",
            "pypde/docs/reference/de/tech/tech.html",
            "technology/layers",
        ),
    ),
    Case(
        "preferences",
        (
            "{design}.Design.preferences",
            "keysight.ads.de.db.DesignPreferences",
            "keysight.ads.de.experimental.preferences.WorkspacePreference",
            "keysight.ads.de.experimental.preferences.LibSpecificPreference",
            "pypde/docs/reference/de/experimental/preferences.html",
            "pypde/docs/reference/de/db/preferences.html",
        ),
    ),
    Case("transaction", ("keysight.ads.de.db.Transaction", "{design}.Transaction")),
    Case(
        "report results to csv",
        (
            "{data}.CSVWriteOptions",
            "pwdatatools/howto/work_with_csv_data.html",
            "datatools/howto/work_with_csv_data.html",
        ),
        (V24,),
        "No CSV reference in this indexed build; report preference flags do not provide a CSV writer.",
    ),
)


def context_for(names: set[str], build: str) -> dict[str, str]:
    design = (
        "keysight.ads.de.db_uu"
        if "keysight.ads.de.db_uu.Design" in names
        else "keysight.ads.de.experimental_uu.db"
    )
    dds = (
        "keysight.ads.dds"
        if "keysight.ads.dds.DDSFile" in names
        else "keysight.ads.dds.experimental"
    )
    data = (
        "keysight.datatools"
        if "keysight.datatools.read_file" in names
        else "keysight.pwdatatools"
    )
    if build in (V24, V25, V26, V27):
        design = (
            "keysight.ads.de.experimental_uu.db"
            if build == V24
            else "keysight.ads.de.db_uu"
        )
        dds = "keysight.ads.dds.experimental" if build == V24 else "keysight.ads.dds"
        data = "keysight.datatools" if build == V27 else "keysight.pwdatatools"
        if design + ".Design" not in names:
            raise ValueError(
                f"The calibrated design namespace is missing: {build}: {design}"
            )
    return {"design": design, "dds": dds, "data": data}


def rank(hits: list[dict], targets: list[str]) -> int | None:
    return next(
        (index for index, hit in enumerate(hits, 1) if hit["name"] in targets), None
    )


def hits_of(client, query: str) -> list[dict]:
    error, text = client.tool("search_docs", {"query": query})
    if error:
        raise RuntimeError(f"search_docs failed for {query!r}: {text}")
    if text == f"No results found for '{query}'.":
        return []
    value = json.loads(text)
    if not isinstance(value, list) or any(
        not isinstance(hit, dict) or not {"name", "path", "score"} <= hit.keys()
        for hit in value
    ):
        raise ValueError(f"Invalid search reply for {query!r}")
    return [{key: hit[key] for key in ("name", "path", "score")} for hit in value]


def evaluate(args, corpus: Path) -> dict:
    with closing(sqlite3.connect(corpus / "index.db")) as db:
        build = db.execute("SELECT value FROM meta WHERE key='ads_version'").fetchone()[
            0
        ]
        names = {row[0] for row in db.execute("SELECT name FROM docs")}
    result = {"build": build, "cases": [], "unavailable": [], "failures": []}
    context = context_for(names, build)
    if not CASES:
        raise ValueError("The relevance table is empty")
    with tempfile.TemporaryDirectory(prefix="ads-mcp-ranking-") as home:
        env = index_environment(corpus, Path(home))
        env["ADS_MCP_DOCS_BACKEND"] = "auto"
        client = McpClient([str(args.ours.resolve())], env)
        checked_paths = set()
        try:
            for case in CASES:
                targets = case.resolve(names, context, build)
                hits = hits_of(client, case.query)
                if not targets:
                    result["unavailable"].append(
                        {
                            "query": case.query,
                            "reason": case.reason,
                            "targets": [p.format(**context) for p in case.targets],
                            "observed_top": hits[:3],
                        }
                    )
                    continue
                position = rank(hits, targets)
                row = {
                    "query": case.query,
                    "targets": targets,
                    "rank": position,
                    "top": hits[:5],
                }
                result["cases"].append(row)
                if position != 1:
                    result["failures"].append(f"{case.query}: relevant rank {position}")
                if hits_of(client, case.query) != hits:
                    result["failures"].append(f"{case.query}: unstable ordering")
                if hits:
                    scores = [hit["score"] for hit in hits]
                    if any(
                        type(score) is not int for score in scores
                    ) or scores != sorted(scores, reverse=True):
                        result["failures"].append(
                            f"{case.query}: invalid priority scores"
                        )
                    if hits[0]["path"] not in checked_paths:
                        error, body = client.tool("get_docs", {"path": hits[0]["path"]})
                        if error or not body.strip():
                            result["failures"].append(
                                f"{case.query}: unreadable first result"
                            )
                        checked_paths.add(hits[0]["path"])
                    if any(
                        part.startswith("_") and not part.startswith("__")
                        for hit in hits[:5]
                        for part in hit["name"].split(".")
                    ):
                        result["failures"].append(
                            f"{case.query}: private API crowded the first five"
                        )
                if args.show or position != 1:
                    print(
                        f"{build}: {case.query!r}: rank={position}; {[h['name'] for h in hits[:3]]}"
                    )
        finally:
            client.close()
        if args.stock:
            stock = stock_paths.stock_binary(args.ads_root)
            if stock is None:
                print("SKIPPED: no stock MCP in selected installation")
            else:
                stock_env = stock_paths.stock_env(args.ads_root, dict(os.environ))
                stock_env.update(
                    HOME=str(home),
                    HPEESOF_DIR=str(args.ads_root),
                    ADS_LICENSE_FILE=args.license,
                )
                reference = McpClient([str(stock)], stock_env)
                try:
                    result["stock_top"] = {
                        case.query: hits_of(reference, case.query)[:3] for case in CASES
                    }
                finally:
                    reference.close()
    rows = result["cases"]
    if not rows:
        raise ValueError("No relevance judgments were measured")
    result.update(
        top1=sum(row["rank"] == 1 for row in rows),
        top5=sum(row["rank"] is not None and row["rank"] <= 5 for row in rows),
        mrr=round(
            sum(1 / row["rank"] if row["rank"] else 0 for row in rows) / len(rows), 4
        ),
    )
    print(
        f"{build}: top1={result['top1']}/{len(rows)}, top5={result['top5']}/{len(rows)}, unavailable={len(result['unavailable'])}, MRR={result['mrr']}"
    )
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ours", type=Path, default=ROOT / "mcp/target/debug/ads-mcp-classic"
    )
    parser.add_argument("--corpus", type=Path, action="append")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--stock", action="store_true")
    parser.add_argument("--ads-root", type=Path, default=Path("/usr/local/ADS2027"))
    parser.add_argument(
        "--license", default=os.environ.get("ADS_LICENSE_FILE", "27009@localhost")
    )
    args = parser.parse_args(argv)
    if not args.ours.is_file():
        parser.error("Build the MCP binary before running this gate")
    if not args.corpus:
        built = sorted((ROOT / "corpus").glob("*/index.db"))
        if not built:
            parser.error(
                "No corpus built; run tools/build_docs_corpus.py for a selected ADS installation"
            )
        args.corpus = [built[-1].parent]
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "binary_sha256": hashlib.sha256(args.ours.read_bytes()).hexdigest(),
        "policy": "exact document IDs; declared absence is not a ranking success",
        "versions": [],
        "errors": [],
    }
    for corpus in args.corpus:
        try:
            report["versions"].append(evaluate(args, corpus.resolve()))
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            report["errors"].append(f"{corpus}: {type(error).__name__}: {error}")
    report["status"] = (
        "FAIL"
        if report["errors"] or any(v["failures"] for v in report["versions"])
        else "PASS"
    )
    if args.report:
        atomic_json(args.report.resolve(), report)
    for error in report["errors"]:
        print("FAIL:", error)
    return 0 if report["status"] == "PASS" and report["versions"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
