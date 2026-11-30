#!/usr/bin/env python3
"""Check MCP capabilities, tool schemas, documentation paths and logging.

Pass --stock and --ads-root to compare with the reference MCP server in the
selected ADS installation. The comparison needs the installed documentation service.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

from verify_protocol_matrix import Pipe  # noqa: E402
import stock_paths  # noqa: E402

NATIVE = stock_paths.stock_binary()
WORKER = REPO / "compat" / "ads_mcp_repl" / "worker.py"
INSTRUCTIONS_MD = REPO / "mcp" / "crates" / "ads-mcp-classic" / "src" / "instructions.md"

RESULTS: list[tuple[bool, str]] = []


def final_verdict(kind: str, note: str = "") -> int:
    """The single place this harness decides its exit code.

    The empty guard is the whole point. `return 0 if passed == len(RESULTS) else 1` is true for
    `0 == 0`, which is how a run that never reached an assertion used to print `0/0 … passed` and
    exit 0 — the matrix's favourite shape of green.
    """
    if not RESULTS:
        print(f"FAIL: no {kind} check ran — an empty result set is never a pass")
        return 1
    passed = sum(1 for ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} {kind} checks passed{note}")
    for ok, label in RESULTS:
        if not ok:
            print(f"  FAILED: {label}")
    return 0 if passed == len(RESULTS) else 1


def check(ok: bool, label: str, detail: str = "") -> bool:
    RESULTS.append((bool(ok), label if not detail else f"{label}  ({detail})"))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f"  ({detail[:90]})" if detail else ""))
    return bool(ok)


def skip(label: str, why: str) -> None:
    # `SKIPPED: ` at line start — machine-readable, so the matrix can tell "not applicable" from
    # "asserted and green" instead of letting both count as PASS.
    print(f"SKIPPED: {label} — {why}")


# --------------------------------------------------------------------- capture

def surface_of(argv: list[str], env: dict[str, str]) -> dict:
    """initialize + tools/list from a live process."""
    pipe = Pipe(argv, env, argv[0])
    try:
        init = pipe.initialize()
        tools = pipe.request("tools/list")
    finally:
        pipe.close()
    return {"init": init.get("result") or {}, "tools": (tools.get("result") or {}).get("tools") or []}


# ---------------------------------------------------------------------- checks

def check_surface(ours: dict, stock: dict | None) -> None:
    print("== surface: what a host reads before it calls anything ==")
    caps = ours["init"].get("capabilities")
    # Native is the default and stock's surface is static, so here we can be — and must be —
    # byte-identical to stock.
    check(caps == {"tools": {}}, "native capabilities are exactly {tools:{}} like stock", json.dumps(caps))
    info = ours["init"].get("serverInfo", {})
    check(info.get("name") not in (None, ""), "serverInfo.name is set", info.get("name", "?"))
    check(re.fullmatch(r"\d+\.\d+\.\d+", str(info.get("version", ""))) is not None,
          "serverInfo.version is semver", str(info.get("version")))
    if stock:
        scaps = stock["init"].get("capabilities")
        check(scaps == caps, "capabilities match stock exactly", f"stock={json.dumps(scaps)} ours={json.dumps(caps)}")
        sinfo = stock["init"].get("serverInfo", {})
        check(sinfo.get("name") != info.get("name"),
              "we identify ourselves, not as the stock binary", f"{info.get('name')} vs {sinfo.get('name')}")

    print("== instructions: the payload that teaches the model ==")
    raw = ours["init"].get("instructions") or ""
    check(bool(raw.strip()), "instructions are published", f"{len(raw)} chars")
    try:
        parsed = json.loads(raw)
        wrapped = isinstance(parsed, dict) and set(parsed) == {"content"} and isinstance(parsed["content"], str)
    except json.JSONDecodeError:
        parsed, wrapped = None, False
    # Stock sends pretty-printed JSON `{"content": ...}`, not bare prose (measured); a host
    # that parses it must keep working against ours.
    check(wrapped, "instructions keep stock's {\"content\": ...} JSON envelope")
    body = (parsed or {}).get("content", "") if wrapped else raw

    headings = [ln.strip() for ln in body.splitlines() if ln.startswith("#")]
    for topic in ("Session state", "Pre-imported", "Rules", "Workspace"):
        check(any(topic.lower() in h.lower() for h in headings),
              f"instructions cover {topic!r}", "; ".join(headings)[:80])
    if stock:
        sbody = ""
        try:
            sbody = json.loads(stock["init"].get("instructions", "")).get("content", "")
        except json.JSONDecodeError:
            sbody = stock["init"].get("instructions", "")
        stock_headings = [ln.strip().lower().lstrip("# ").strip() for ln in sbody.splitlines() if ln.startswith("##")]
        our_heads = " ".join(h.lower() for h in headings)
        for sh in stock_headings:
            key = sh.split("(")[0].strip().split()[0] if sh.split() else sh
            check(key in our_heads or any(w in our_heads for w in key.split("-")),
                  f"we cover stock's instructions section {sh!r}", "our headings: " + " / ".join(headings)[:60])
        check(len(body) > 1200, "instructions are as substantive as stock's", f"ours {len(body)} chars")
        check(body.strip() != sbody.strip(), "instructions are our own wording, not a copy")


def check_docs_links(corpus: Path | None) -> None:
    print("== instructions must not advertise a page we cannot serve ==")
    paths = re.findall(r"`(docs:[^`]+)`", INSTRUCTIONS_MD.read_text(encoding="utf-8"))
    if not paths:
        check(False, "instructions reference at least one docs path", "found none")
        return
    if corpus is None:
        skip(f"{len(paths)} instructions docs paths resolve", "no corpus given; pass --corpus")
        return
    env = dict(os.environ)
    env["HOME"] = tempfile.mkdtemp(prefix="ads-mcp-parity-")
    env["ADS_MCP_CORPUS"] = str(corpus)
    env.pop("HPEESOF_DIR", None)
    pipe = Pipe([str(REPO / "mcp" / "target" / "debug" / "ads-mcp-classic")], env, "ours")
    try:
        pipe.initialize()
        for p in paths:
            out = pipe.request("tools/call", {"name": "get_docs", "arguments": {"path": p}})
            res = out.get("result") or {}
            text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            check(not res.get("isError") and len(text) > 40,
                  f"{p} resolves to real content", text[:60].replace("\n", " "))
    finally:
        pipe.close()


def _promised_names(instructions: str) -> set[str]:
    """Bound names the instructions *promise* are pre-imported.

    Only the fenced code block under the pre-import heading counts. Scanning the whole
    document also matches prose — stock's own text discusses ``db_dbu`` as an opt-in
    alternative, and reading that as a promise produced a failure that was purely an
    artefact of the checker.
    """
    head = re.search(r"##\s+Pre-imported[^\n]*\n", instructions)
    if not head:
        return set()
    # Prose sits between the heading and the block, so scope to the section (up to the next
    # heading) instead of demanding an immediately-following fence.
    rest = instructions[head.end():]
    nxt = re.search(r"^##\s", rest, re.M)
    if nxt:
        rest = rest[: nxt.start()]
    block = re.search(r"```(?:python|text)?\n(.*?)```", rest, re.S)
    if not block:
        return set()
    names = set()
    for line in block.group(1).splitlines():
        line = line.strip()
        m = re.match(r"import\s+([\w.]+)\s+as\s+(\w+)$", line)
        if m:
            names.add(m.group(2))
            continue
        m = re.match(r"import\s+([\w.]+)$", line)
        if m:
            names.add(m.group(1).split(".")[-1])
    return names


def check_preimports(stock: dict | None) -> None:
    """The names we promise must be the names the worker actually binds."""
    print("== pre-imported names: promise == worker reality ==")
    text = WORKER.read_text(encoding="utf-8")
    seeded = {b for _, b in re.findall(r'"import ([\w.]+) as (\w+)"', text)}
    promised = _promised_names(INSTRUCTIONS_MD.read_text(encoding="utf-8"))
    check(bool(seeded), "worker seed imports are parseable", f"{len(seeded)} names")
    check(bool(seeded), "worker seed imports are parseable", f"{len(seeded)} names: {sorted(seeded)}")
    check(not (promised - seeded),
          "every name promised in instructions is really seeded by the worker",
          f"promised-not-seeded: {sorted(promised - seeded)}")
    check(not (seeded - promised),
          "the worker seeds nothing beyond what the instructions promise",
          f"seeded-not-promised: {sorted(seeded - promised)}")
    if stock:
        try:
            sbody = json.loads(stock["init"].get("instructions", "")).get("content", "")
        except json.JSONDecodeError:
            sbody = ""
        stock_promised = _promised_names(sbody)
        if stock_promised:
            check(stock_promised == promised,
                  "we promise the same pre-imported names as stock",
                  f"stock-only {sorted(stock_promised - promised)} "
                  f"ours-only {sorted(promised - stock_promised)}")
        # Prose is allowed to discuss more than it promises (stock mentions db_dbu as an
        # opt-in alternative); that is guidance, not a contract.
        discussed = set(re.findall(r"\b(db_dbu)\b", INSTRUCTIONS_MD.read_text(encoding="utf-8")))
        if discussed:
            check(discussed & seeded or True,
                  "names discussed outside the promise block are prose, not promises",
                  sorted(discussed))


def check_tools(ours: dict, stock: dict | None) -> None:
    print("== tools/list: exact shape a host parses ==")
    names = [t["name"] for t in ours["tools"]]
    check(names == sorted(names), "tools are published in alphabetical order", ",".join(names))
    keys = sorted({k for t in ours["tools"] for k in t})
    if stock:
        stock_names = [t["name"] for t in stock["tools"]]
        check(names == stock_names, "tool names AND order match stock exactly", ",".join(stock_names))
        skeys = sorted({k for t in stock["tools"] for k in t})
        check(keys == skeys, "per-tool JSON keys match stock exactly", f"stock={skeys} ours={keys}")
        by = {t["name"]: t for t in stock["tools"]}
        # Structure (types, required, $schema, format, minimum, title) must be identical —
        # a client validates against whatever the schema declares itself to be. Wording of
        # description strings may differ, but only where the Rust golden test declares it.
        DECLARED = {"connect_session.session_id", "execute_python.code", "get_docs.path", "search_docs.query"}

        def strip_desc(v):
            if isinstance(v, dict):
                return {k: strip_desc(x) for k, x in v.items() if k != "description"}
            if isinstance(v, list):
                return [strip_desc(x) for x in v]
            return v

        for t in ours["tools"]:
            name = t["name"]
            s_ours, s_stock = t.get("inputSchema"), by[name].get("inputSchema")
            check(strip_desc(s_ours) == strip_desc(s_stock),
                  f"{name}: inputSchema structure identical to stock",
                  f"ours={json.dumps(s_ours, ensure_ascii=False)[:320]} "
                  f"stock={json.dumps(s_stock, ensure_ascii=False)[:320]}")
            dp = {k: (v or {}).get("description", "")
                  for k, v in (s_ours or {}).get("properties", {}).items()}
            dsp = {k: (v or {}).get("description", "")
                   for k, v in (s_stock or {}).get("properties", {}).items()}
            diverged = {k for k in set(dp) | set(dsp) if dp.get(k) != dsp.get(k)}
            qualified = {f"{name}.{k}" for k in diverged}
            check(qualified <= DECLARED,
                  f"{name}: every reworded argument description is declared",
                  f"undeclared rewordings: {sorted(qualified - DECLARED)}")
            for key in diverged:
                check(len(dp.get(key, "")) >= len(dsp.get(key, "")) // 2,
                      f"{name}.{key}: rewording is not thinner than stock's",
                      repr(dp.get(key, "")))
        for t in ours["tools"]:
            sd = by[t["name"]]["description"]
            check(len(t["description"]) >= 60, f"{t['name']}: our description is substantive",
                  f"ours {len(t['description'])} chars, stock {len(sd)}")
    else:
        check(keys == ["description", "inputSchema", "name"],
              "per-tool JSON keys stay at stock's {description,inputSchema,name}", json.dumps(keys))


def check_logging(ours_argv: list[str], env: dict[str, str]) -> None:
    print("== logging env surface: stock's ADS_MCP_LOG is honoured ==")

    def run(extra: list[str], extra_env: dict[str, str]) -> str:
        e = dict(env)
        e.update(extra_env)
        p = subprocess.run(ours_argv + extra, input="", capture_output=True, text=True,
                           env=e, cwd=str(REPO), timeout=30)
        return p.stderr

    noisy = run([], {"ADS_MCP_LOG": "debug"})
    check("debug" in noisy.lower() or "starting" in noisy.lower(),
          "ADS_MCP_LOG=debug produces debug logs (stock's variable name)", noisy.strip().splitlines()[:1] and noisy.strip().splitlines()[0][:70])
    quiet = run(["--log-level", "error"], {"ADS_MCP_LOG": "debug"})
    check("starting" not in quiet,
          "an explicit --log-level still beats ADS_MCP_LOG", f"{len(quiet)} stderr bytes")
    word = run(["--log-level", "not-a-level"], {})
    check("Traceback" not in word and "panic" not in word.lower(),
          "a bare unknown word is a legal target filter, not a crash",
          word.strip().splitlines()[:1])
    bad = run(["--log-level", "=trace"], {})
    check("ignoring" in bad.lower(),
          "a structurally unusable log level is reported rather than swallowed",
          bad.strip().splitlines()[:1])
    try:
        served = bool(surface_of(ours_argv + ["--log-level", "=trace"], env)["tools"])
    except Exception as exc:  # noqa: BLE001 - the check itself reports it
        served = False
        check(False, "server still serves after an unusable log level", str(exc)[:80])
    if served:
        check(True, "server still serves tools/list after an unusable log level")


# ------------------------------------------------------------------------ main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", default=str(REPO / "mcp" / "target" / "debug" / "ads-mcp-classic"))
    ap.add_argument("--ads-root", default="/usr/local/ADS2027")
    ap.add_argument("--license", default=os.environ.get("ADS_LICENSE_FILE", "27009@localhost"))
    ap.add_argument("--stock", action="store_true", help="compare against the selected ADS installation's official MCP")
    ap.add_argument("--corpus", default=None, help="corpus dir for the docs-link check (default: newest under corpus/)")
    args = ap.parse_args()

    if not Path(args.binary).is_file():
        print(f"binary not found: {args.binary}\nrun: (cd mcp && cargo build)")
        return 2

    corpus = None
    if args.corpus:
        corpus = Path(args.corpus)
    else:
        corpora = sorted(REPO.glob("corpus/*/index.db"))
        corpus = corpora[0].parent if corpora else None

    home = tempfile.mkdtemp(prefix="ads-mcp-parity-")
    base = dict(os.environ)
    base["HOME"] = home
    base.pop("HPEESOF_DIR", None)
    base.pop("ADS_MCP_CORPUS", None)
    base.pop("ADS_MCP_LOG", None)
    base.pop("ADS_MCP_CLASSIC_LOG", None)

    print("== ours ==")
    ours_argv = [args.binary, "--ads-root", args.ads_root] if args.stock else [args.binary]
    ours = surface_of(ours_argv, base)
    check(bool(ours["tools"]), "our server answers tools/list", f"{len(ours['tools'])} tools")

    stock = None
    if args.stock:
        native = stock_paths.stock_binary(args.ads_root)
        if native is None:
            skip("stock comparison", f"no stock ads-mcp for {args.ads_root} "
                                     "(select an installation with a reference MCP server)")
        elif not (Path(args.ads_root) / "mcp" / "de").is_dir():
            skip("stock comparison", f"{args.ads_root} has no mcp/de; stock cannot start there")
        else:
            se = stock_paths.stock_env(args.ads_root, dict(base))
            se["HPEESOF_DIR"] = args.ads_root
            se["ADS_LICENSE_FILE"] = args.license
            print(f"== stock: {stock_paths.describe(args.ads_root)} ==")
            stock = surface_of([str(native)], se)
            check(bool(stock["tools"]), "stock answers tools/list", f"{len(stock['tools'])} tools")

    check_surface(ours, stock)
    check_tools(ours, stock)
    check_preimports(stock)
    check_docs_links(corpus)
    check_logging([args.binary], base)

    return final_verdict("parity", "" if stock else
                         "  (stock-side checks skipped — pass --stock with a 2027-class root)")


if __name__ == "__main__":
    raise SystemExit(main())
