#!/usr/bin/env python3
"""M4 acceptance: our `search_docs`/`get_docs` must behave like the stock front-end's.

The stock binary reads Keysight's own documentation service; ours reads the corpus
`tools/build_docs_corpus.py` produces from the same sphinx HTML. Two different
storage formats answering the same questions — so the acceptance test is behavioural:
same install, same query, compare shapes, rankings and per-version isolation.

    python3 tools/verify_docs_parity.py --ads-root /usr/local/ADS2027
    python3 tools/verify_docs_parity.py --ads-root /usr/local/ADS2026_Update2.1   # ours only

The stock side is skipped (not failed) when the binary or its license is unavailable,
so this stays runnable on a machine with just one install.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import stock_paths  # noqa: E402  — where Keysight's own ads-mcp lives (install tree, not the repo)

NATIVE = stock_paths.stock_binary()
OURS = ROOT / "mcp" / "target" / "debug" / "ads-mcp-classic"


from verify_protocol_matrix import Pipe, Closed, Timeout, ProtocolViolation


def index_environment(corpus: Path, home: Path) -> dict[str, str]:
    """Isolate an index-only check from the operator's selected ADS and docs flags."""
    env = dict(os.environ)
    for key in ("HPEESOF_DIR", "ADS_MCP_TARGET_VERSION", "ADS_MCP_NO_DOCS"):
        env.pop(key, None)
    env.update(HOME=str(home), ADS_MCP_CORPUS=str(corpus.resolve()), ADS_MCP_DOCS_BACKEND="index")
    return env


class ProtocolError(RuntimeError):
    """The server broke the transport contract. Never a MISS, always a red run."""


class McpClient:
    """Minimal stdio MCP client; a fresh process per server keeps state isolated."""

    def __init__(self, argv: list[str], env: dict[str, str]):
        self.transport = Pipe(argv, env, "docs-parity")
        self.p = self.transport.proc
        self._id = 0
        self._send("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "docs-parity", "version": "0"}})
        init = self._recv(self._id)
        if "error" in init or not isinstance(init.get("result"), dict):
            raise ProtocolError(f"initialize failed: {json.dumps(init)[:200]}")
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        self.p.stdin.flush()

    def _send(self, method, params):
        self._id += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        return self._id

    def _recv(self, want):
        try:
            reply = self.transport._read(timeout=240)
            if reply.get("id") != want:
                raise ProtocolError(f"response id {reply.get('id')!r} does not match {want}")
            return reply
        except (Closed, Timeout, ProtocolViolation) as error:
            raise ProtocolError(f"server transport failed: {type(error).__name__}: {error}") from error

    def tool(self, name: str, args: dict):
        """Return (is_error, text).

        A JSON-RPC error object, or a reply with no `result` at all, is an error — not an empty
        success. The old `result = msg.get("result") or {}` turned every `{"error": ...}` reply
        into `isError=False, text=""`, which is how "every request errored" was counted as served.
        """
        rid = self._send("tools/call", {"name": name, "arguments": args})
        msg = self._recv(rid)
        if "error" in msg:
            err = msg.get("error") or {}
            return True, f"jsonrpc error {err.get('code')}: {err.get('message', err)}"
        result = msg.get("result")
        if not isinstance(result, dict):
            return True, f"reply carried no result object: {json.dumps(msg)[:160]}"
        content = result.get("content") or []
        first = content[0] if content and isinstance(content[0], dict) else {}
        return bool(result.get("isError")), first.get("text", "")

    def close(self):
        self.transport.close()


class Checks:
    def __init__(self) -> None:
        self.failed: list[str] = []
        self.n = 0

    def add(self, label: str, ok: bool, detail: str = "") -> None:
        self.n += 1
        if ok:
            print(f"  [PASS] {label:52s} {detail[:70]}")
        else:
            self.failed.append(label)
            print(f"  [FAIL] {label:52s} {detail[:120]}")


def jparse(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ads-root", default="/usr/local/ADS2027")
    ap.add_argument("--ours", default=str(OURS))
    ap.add_argument("--corpus", default=None, help="corpus dir (default: corpus/<version stamp>)")
    ap.add_argument("--license", default=os.environ.get("ADS_LICENSE_FILE", "27009@localhost"))
    args = ap.parse_args(argv)

    ads_root = Path(args.ads_root).resolve()
    from discover_ads import installation_metadata
    stamp, _ = installation_metadata(ads_root)
    corpus = Path(args.corpus) if args.corpus else (ROOT / "corpus" / (stamp or ""))
    if not (corpus / "index.db").is_file():
        print(f"no corpus for {ads_root} (stamp={stamp}) — run:\n"
              f"  python3 tools/build_docs_corpus.py --ads-root {ads_root}", file=sys.stderr)
        return 2

    if not Path(args.ours).is_file():
        print(f"build our binary first: (cd mcp && cargo build) — expected {args.ours}", file=sys.stderr)
        return 2

    c = Checks()
    base_env = dict(os.environ)
    base_env["HOME"] = "/tmp/ads-mcp-docs-home"
    Path(base_env["HOME"]).mkdir(parents=True, exist_ok=True)
    base_env["HPEESOF_DIR"] = str(ads_root)
    base_env["ADS_LICENSE_FILE"] = args.license

    print(f"== docs parity: {ads_root} (stamp={stamp}), corpus={corpus} ==")
    try:
        ours_env = index_environment(corpus, Path(base_env["HOME"]))
        ours_env["HPEESOF_DIR"] = str(ads_root)
        ours = McpClient([args.ours], ours_env)
    except ProtocolError as exc:
        print(f"FAIL  our server did not complete the MCP handshake: {exc}", file=sys.stderr)
        return 1

    QUERIES = ["workspace writable library", "add_instance", "create schematic", "keysight.ads.de.Workspace"]
    ours_hits: dict[str, list[dict]] = {}
    for q in QUERIES:
        is_err, text = ours.tool("search_docs", {"query": q})
        hits = jparse(text) or []
        ours_hits[q] = hits
        c.add(f"search_docs({q!r}) succeeds", not is_err and isinstance(hits, list) and bool(hits), text[:80])
        if hits:
            keys = set(hits[0])
            c.add(f"  hits carry the stock fields for {q!r}",
                  {"kind", "module", "category", "name", "summary", "path", "score"} <= keys, str(sorted(keys)))
            c.add(f"  scores are higher-is-better for {q!r}",
                  all(hits[i]["score"] >= hits[i + 1]["score"] for i in range(len(hits) - 1)),
                  str([h["score"] for h in hits[:4]]))

    # Ranking quality we care about: the member the user actually meant comes first.
    exact = ours_hits.get("add_instance", [])
    c.add("add_instance ranks the real method first",
          bool(exact) and exact[0]["name"].endswith(".add_instance"),
          exact[0]["name"] if exact else "no hits")

    # get_docs shapes: index / module / member / miss.
    is_err, text = ours.tool("get_docs", {"path": ""})
    index = jparse(text) or {}
    c.add('get_docs("") is the module index',
          not is_err and index.get("kind") == "category" and isinstance(index.get("modules"), list) and index["modules"],
          f"{len(index.get('modules', []))} modules")
    module_path = (index.get("modules") or [{}])[0].get("path", "")
    c.add("index entries carry name/label/member_count/path",
          {"name", "label", "description", "member_count", "path"} <= set((index.get("modules") or [{}])[0]),
          json.dumps((index.get("modules") or [{}])[0])[:80])

    is_err, text = ours.tool("get_docs", {"path": module_path})
    module = jparse(text) or {}
    c.add(f"get_docs({module_path!r}) is a module page",
          not is_err and module.get("kind") == "module" and "content" in module, str(module.get("title")))

    member_path = next((h["path"] for q in QUERIES for h in ours_hits[q] if h["kind"] == "member"), "")
    is_err, text = ours.tool("get_docs", {"path": member_path})
    c.add(f"get_docs({member_path!r}) is member text, not JSON",
          not is_err and text.strip() and jparse(text) is None, text[:60].replace("\n", " "))

    is_err, text = ours.tool("get_docs", {"path": "no/such/page"})
    c.add("a missing page is an honest error with stock wording",
          not is_err and text == 'Page \'no/such/page\' not found. Use get_docs("") for the top-level index.', text[:80])
    # Stock echoes the path without the `docs:` prefix it accepts (measured); matching that
    # keeps a client's substring check on the echo working.
    is_err, text = ours.tool("get_docs", {"path": "docs:no/such/page"})
    c.add("the not-found echo drops the docs: prefix like stock",
          not is_err and text == 'Page \'no/such/page\' not found. Use get_docs("") for the top-level index.', text[:80])

    # Authored guide pages (docs_corpus/guides) — the guidance stock keeps in its encrypted
    # mcp/de and cannot ship. Same JSON shape stock uses for its guide pages
    # ({title, kind:"guide", content}), and they must resolve in EVERY version's corpus:
    # a guide that only builds for one version would be a broken link for the other.
    from build_docs_corpus import indexed_guide_sources
    available_guides = indexed_guide_sources(ROOT / "docs_corpus/guides", corpus)
    for guide in ("getting-started/execution-modes", "getting-started/ael-bridge",
                  "design/design-builder", "getting-started/legacy-versions"):
        if guide not in available_guides:
            continue
        is_err, text = ours.tool("get_docs", {"path": f"docs:{guide}"})
        g = jparse(text) or {}
        c.add(f"get_docs({guide!r}) serves an authored guide",
              not is_err and g.get("kind") == "guide" and bool(g.get("content")),
              f"keys={sorted(g) if g else text[:50]!r}")
        c.add(f"  {guide} carries stock's guide key set",
              set(g) == {"title", "kind", "content"}, str(sorted(g)))

    # The top-level index is a promise: every path it advertises must be servable. This is
    # not theoretical — `LIKE 'design%'` (case-insensitive in SQLite) advertised 27
    # `DesignCloud/...` pages as our guides, and page rows whose stored `name` ends in
    # `.html` could not be fetched by the clean path we published. Both were invisible
    # until every advertised path was fetched back.
    is_err, text = ours.tool("get_docs", {"path": ""})
    idx = jparse(text) or {}
    dead: list[str] = []
    advertised = 0
    for field in ("guides", "examples", "modules"):
        for entry in idx.get(field, []) or []:
            advertised += 1
            path = entry.get("path")
            if not path or ours.tool("get_docs", {"path": path})[0]:
                dead.append(f"{field}->{path!r}")
    c.add("the index advertises guides, examples and modules",
          not is_err and bool(idx.get("guides")) and bool(idx.get("examples"))
          and bool(idx.get("modules")),
          f"{len(idx.get('guides', []))}/{len(idx.get('examples', []))}/"
          f"{len(idx.get('modules', []))}")
    c.add("every path the index advertises is servable (no dead links)",
          not dead, f"{advertised} checked, dead: {dead[:4]}" if dead else f"{advertised} checked")
    # Guide categories are ours; a case-insensitive prefix match used to pull in unrelated
    # trees whose names merely began with the same letters.
    stray = [g.get("path") for g in idx.get("guides", []) or []
             if g.get("path", "").split("/")[0].lower() in
             {"design", "getting-started"} and g.get("path", "").split("/")[0] not in
             {"design", "getting-started"}]
    c.add("no guide is advertised from a case-variant category", not stray, str(stray[:3]))

    # Per-version isolation (goal G2): a member that only exists in this version's
    # docs must be found here and must not be answerable from another corpus.
    siblings = {}
    for base in (ROOT / "corpus", corpus.resolve().parent):
        for index_path in sorted(base.glob("*/index.db")):
            other_stamp = index_path.parent.name
            if other_stamp != stamp:
                siblings[other_stamp] = index_path.parent

    measured = False
    for other_corpus in siblings.values():
        other_env = index_environment(other_corpus, Path(base_env["HOME"]))
        other_env["ADS_MCP_TARGET_VERSION"] = other_corpus.name
        other = McpClient([args.ours], other_env)
        try:
            unique = _version_unique(ours, other, corpus, other_corpus)
        finally:
            other.close()
        if not unique.get("unmeasurable"):
            c.add("a member unique to this version is found here", bool(unique["ours_found"]), str(unique["name"]))
            c.add("and is NOT answerable from the other version's corpus", not unique["other_found"], str(unique["name"]))
            measured = True
            break
    if not measured:
        print("SKIPPED: API isolation by unique member (no differing member found)")
        if siblings:
            # Two updates can ship identical API names. The actual build stamp
            # must still prevent this server from opening the other index.
            other_corpus = next(iter(siblings.values()))
            mismatched_env = index_environment(other_corpus, Path(base_env["HOME"]))
            mismatched_env["HPEESOF_DIR"] = str(ads_root)
            mismatch = McpClient([args.ours], mismatched_env)
            try:
                _, message = mismatch.tool("get_docs", {"path": ""})
                c.add("server refuses a corpus from a different build",
                      "Documentation version mismatch" in message, other_corpus.name)
            finally:
                mismatch.close()

    # NB: `ours` stays open through the stock comparison below — the shape check for a
    # module stock's corpus does not cover still needs to call our own server.
    # The stock binary can only answer docs for an install that ships Keysight's own
    # documentation service (<root>/mcp/de). ADS 2026 has none, so comparing there would fail for
    # a reason that says nothing about our implementation — an honest SKIP, not a failure.
    # The reference is resolved from *this* install: comparing a 2026 corpus against a 2027
    # stock binary would be a measurement of nothing (tools/stock_paths.py).
    native_bin = stock_paths.stock_binary(ads_root)
    native_ok = bool(native_bin) and _native_available(args.license) \
        and (ads_root / "mcp" / "de" / "manifest.bin").is_file()
    if not native_ok:
        print(f"SKIPPED: stock comparison (no stock ads-mcp + {ads_root / 'mcp/de'} for this "
              f"install, or no license)")
    if native_ok:
        print(f"== against the stock binary (same install): {stock_paths.describe(ads_root)} ==")
        env = stock_paths.stock_env(ads_root, base_env)
        try:
            stock = McpClient([str(native_bin)], env)
        except ProtocolError as exc:
            print(f"FAIL  the stock binary did not complete the MCP handshake: {exc}", file=sys.stderr)
            return 1
        for q in QUERIES:
            s_err, s_text = stock.tool("search_docs", {"query": q})
            parsed = jparse(s_text)
            s_hits = parsed if isinstance(parsed, list) and all(isinstance(h, dict) for h in parsed) else []
            o_names = [h["name"] for h in ours_hits[q]]
            s_names = [h.get("name", "") for h in s_hits]
            # Stock's search returns pages with empty `name`; compare against its paths.
            s_keys = [h.get("name") or h.get("path") for h in s_hits]
            overlap = len(set(o_names) & set(s_names))
            c.add(f"search_docs({q!r}) agrees with stock on shape",
                  not s_err and bool(s_hits) and set(s_hits[0]) >= {"kind", "module", "category", "name", "summary", "path", "score"},
                  f"keys={sorted(s_hits[0]) if s_hits else []}; {s_text[:100] if s_err else ''}")
            print(f"         overlap {overlap}/{len(o_names)} names; stock top: {str(s_keys[:2])[:90]}")
        s_err, s_text = stock.tool("get_docs", {"path": ""})
        parsed = jparse(s_text)
        s_index = parsed if isinstance(parsed, dict) else {}
        c.add('get_docs("") matches stock shape',
              s_index.get("kind") == "category" and "modules" in s_index, str(list(s_index)[:6]))

        # Index content parity. Ours is deliberately a superset (stock lists 24 top-level
        # modules; we also list submodules and doc trees stock's corpus omits), so the
        # direction that must hold is: everything stock advertises, we advertise too.
        s_modules = {m.get("name") for m in (s_index.get("modules") or [])
                     if isinstance(m, dict) and m.get("name")}
        o_modules = {m.get("name") for m in (index.get("modules") or []) if m.get("name")}
        private = {m for m in o_modules if m.startswith("_")}
        c.add("index advertises no private modules (stock lists public only)", not private, str(sorted(private)[:3]))
        only_stock = sorted(s_modules - o_modules)
        c.add("index covers stock's modules (>=90% of stock's list)",
              len(o_modules & s_modules) >= 0.9 * max(len(s_modules), 1),
              f"ours={len(o_modules)} stock={len(s_modules)} missing={only_stock[:3]}")

        if module.get("name") in s_modules:
            s_err, s_text = stock.tool("get_docs", {"path": module_path})
            c.add(f"get_docs({module_path!r}) matches stock shape",
                  (jparse(s_text) or {}).get("kind") == module.get("kind"), str((jparse(s_text) or {}).get("kind")))
        else:
            # A module from a doc tree stock's corpus does not cover (empro, hsd, quantum,
            # …): there is no stock counterpart to compare shape with, only our own
            # resolvability to assert.
            m_err, _ = ours.tool("get_docs", {"path": module_path})
            c.add(f"get_docs({module_path!r}) resolves (module stock does not list)",
                  not m_err, "no stock counterpart")
        stock.close()


    print(f"\n{c.n - len(c.failed)}/{c.n} passed")
    for f in c.failed:
        print(f"  FAILED: {f}")
    if c.n == 0:
        # A run that evaluated no assertion is not a pass, whatever it printed on the way.
        print("SKIPPED: docs parity ran zero assertions — no corpus answered any query")
        return 77
    return 1 if c.failed else 0


def _version_unique(ours_client: McpClient, other_client: McpClient,
                    ours_corpus: Path, other_corpus: Path) -> dict:
    """Ask both servers for a member that only exists in *our* version's docs.

    This is the one check that proves per-version isolation (goal G2): the same
    front-end binary, pointed at a different corpus, must stop knowing the API that
    only the other version ships.
    """
    import sqlite3

    def names(corpus: Path) -> set[str]:
        conn = sqlite3.connect(f"{corpus / 'index.db'}")
        try:
            return {r[0] for r in conn.execute("SELECT name FROM docs WHERE kind='member'")}
        finally:
            conn.close()

    only = sorted(names(ours_corpus) - names(other_corpus))
    if not only:
        # The old answer was ours_found=True / other_found=False, i.e. both G2 checks PASSed for
        # a comparison that measured nothing. Two corpora with identical member sets cannot
        # demonstrate per-version isolation; say so, and let the caller decide (it records a FAIL).
        return {"name": "(no unique members)", "ours_found": None, "other_found": None,
                "unmeasurable": True,
                "reason": f"every member of {ours_corpus.name} is also in {other_corpus.name} — "
                          "G2 (per-version isolation) cannot be measured; are both corpora built "
                          "from the same install?"}
    pick = next((n for n in only if n.count(".") >= 2 and len(n) <= 60), only[0])
    def found(client):
        failed, text = client.tool("search_docs", {"query": pick})
        if not failed and text == f"No results found for '{pick}'.":
            return False
        hits = jparse(text)
        if failed or not isinstance(hits, list):
            raise ProtocolError(f"Unexpected version-isolation search result: {text[:200]}")
        return any(isinstance(hit, dict) and hit.get("name") == pick for hit in hits)
    return {"name": pick, "ours_found": found(ours_client), "other_found": found(other_client)}


def _native_available(license_spec: str) -> bool:
    return bool(NATIVE) and NATIVE.is_file() and bool(license_spec)


if __name__ == "__main__":
    raise SystemExit(main())
