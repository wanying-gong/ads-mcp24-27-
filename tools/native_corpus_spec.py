#!/usr/bin/env python3
"""Collect a structural coverage reference from a permitted local ADS MCP.

Retains paths, kinds, API identifiers, import names and code-block counts. Drops
page prose, descriptions and example bodies; does not decrypt any container.
This minimises retained material but is not a source-rights or contract opinion.
Keep raw reference replies local. See docs/DISTRIBUTION.md before publishing data.

Usage:
  python3 tools/native_corpus_spec.py --ads-root /path/to/ADS --show
  python3 tools/native_corpus_spec.py --ads-root /path/to/ADS --out tests/fixtures/docs/native_corpus_spec.json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from verify_docs_parity import McpClient  # noqa: E402  (shared stdio client)
import stock_paths  # noqa: E402  (locates the stock binary in the install tree)

API_RE = re.compile(r"\bkeysight(?:\.[A-Za-z_][A-Za-z0-9_]*){1,8}\b")
# The worker seeds these module aliases, so pages legitimately reach the API through them.
ATTR_RE = re.compile(
    r"\b(?:de|db|tech|ael|subst|util|dataset|keysight)\.[A-Za-z_][A-Za-z0-9_]*"
    r"(?:\.[A-Za-z_][A-Za-z0-9_]*)?\b")
FENCE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\n(.*?)```", re.S)
IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+([a-zA-Z_][\w.]*)", re.M)

# Categories we must cover to match the official surface. Listed explicitly so adding one is a
# decision, and so the coverage gate can fail the build when one of them has no page of ours.
FOCUS = ("troubleshooting", "simulation", "technology", "skills", "system",
         "getting-started", "design", "api", "examples", "index")

# First path segment of a plausible docs page, used to keep the backtick channel from picking up
# every backticked file name or dotted identifier that happens to contain a slash.
ROOT_WORDS = frozenset(FOCUS)

# The category roots. Measured, not guessed: the top-level index has **no** `categories` key
# (only modules/guides/examples) and category `content` contains no markdown links, so these
# roots are not discoverable by crawling. See docs/DISTRIBUTION.md.
# Keysight-authored prose in the index header. Everything else that survives is a token (kind,
# project, version) or a count.
PROSE_KEYS = frozenset({"title", "description", "summary", "content", "label", "instructions"})

CATEGORY_ROOTS = ("index", "api", "examples", "design", "getting-started", "technology",
                  "simulation", "troubleshooting", "skills/create-design",
                  "skills/open-workspace", "skills/simulate-and-plot", "system/instructions")


def _is_missing(payload) -> bool:
    """True when stock answered with its not-found text.

    Measured: stock returns `Page '<path>' not found. Use get_docs("") for the top-level index.`
    as an ordinary string result with **isError=false**, so `is_err` alone does not detect it
    (our server returns isError for this case).
    """
    return isinstance(payload, str) and payload.startswith("Page ") and "not found" in payload


def _child_paths(payload, own_path: str) -> list[str]:
    """Every child page path a page advertises.

    Learned by inspecting the official responses rather than assuming MCP conventions: member
    pages hang off `categories[].members[].detail_path`, guides/examples off `path`, and module
    entries only carry `name` (in which case the path is `api/<name>`).
    """
    found: list[str] = []
    if not isinstance(payload, dict):
        return found

    def items(key):
        v = payload.get(key)
        return v if isinstance(v, list) else []

    for key in ("guides", "examples", "pages"):
        for it in items(key):
            if isinstance(it, dict) and isinstance(it.get("path"), str):
                found.append(it["path"])
            elif isinstance(it, str):
                found.append(it)
    for it in items("modules"):
        if isinstance(it, dict):
            if isinstance(it.get("path"), str):
                found.append(it["path"])
            elif isinstance(it.get("name"), str):
                found.append(f"api/{it['name']}")
    for cat in items("categories"):
        if not isinstance(cat, dict):
            continue
        for mem in (cat.get("members") or []):
            if not isinstance(mem, dict):
                continue
            for key in ("detail_path", "path"):
                if isinstance(mem.get(key), str):
                    found.append(mem[key])
            # A member names a page at `api/<module>/<name>` as well as at whatever `detail_path`
            # says (measured: `api/keysight.ads.de.app/dds.exec_python`, 135 B, served even though
            # the member entry carries a detail_path elsewhere). Propose both spellings: the crawl
            # asks stock for every candidate and drops misses into `unreachable`, so a wrong guess
            # can never inflate the reference — it can only be tested against it.
            name = mem.get("name")
            if isinstance(name, str) and own_path.startswith("api/"):
                found.append(f"{own_path}/{name}")
    # Reference mining. The target is a path (a fact); the surrounding prose is never emitted.
    #
    # Two channels, both measured on this corpus:
    #   * markdown links `](path)` — rare here;
    #   * backticked refs `` `docs:api/<module>/<Section>` `` — this is how every section page
    #     ("Classes", "Addons", "Teardrops") is hung off its module, and how member pages hang off
    #     the section pages.
    # Section pages are served as **plain markdown strings**, not JSON, so scanning only
    # `payload.values()` mines nothing from them — which once silently dropped 75 reference paths.
    # Read both response shapes when collecting links.
    bodies: list[str] = []
    if isinstance(payload, str):
        bodies.append(payload)
    elif isinstance(payload, dict):
        bodies += [v for v in payload.values() if isinstance(v, str)]
    for v in bodies:
        found += [m for m in re.findall(r"\]\(([^)\s]+)\)", v) if "/" in m]
        found += [m for m in re.findall(r"`docs?:([^`]+)`", v) if "/" in m]
        found += [m for m in re.findall(r"`([a-z][\w./ \-]*)`", v)
                  if "/" in m and m.split("/")[0] in ROOT_WORDS]
    if own_path.startswith("api/") and payload.get("kind") == "module":
        found.append(own_path)
    return [p for p in found if p and not p.startswith(("http://", "https://", "#"))]


def stock_get_docs(binary: pathlib.Path, ads_root: pathlib.Path, docs_dir: pathlib.Path,
                   paths: list[str]) -> dict[str, object]:
    """Ask the official server for `paths`; returns path -> parsed payload (or None).

    One process serves the whole batch: spawning per page would pay the `uv run -m` startup on
    all 800+ pages.
    """
    import os
    home = pathlib.Path(tempfile.mkdtemp(prefix="ads-mcp-spec-home-"))
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["HPEESOF_DIR"] = str(ads_root)
    env["ADS_MCP_DISABLE_UI_WATCHER"] = "1"
    env = stock_paths.stock_env(ads_root, env)
    out: dict[str, object] = {}
    try:
        client = McpClient([str(binary), "--docs-dir", str(docs_dir)], env)
        for path in paths:
            try:
                is_err, text = client.tool("get_docs", {"path": path})
            except Exception:
                out[path] = None
                continue
            if is_err:
                out[path] = None
                continue
            try:
                out[path] = json.loads(text)
            except ValueError:
                out[path] = text
        client.close()
    finally:
        shutil.rmtree(home, ignore_errors=True)
    return out


def harvest(binary: pathlib.Path, ads_root: pathlib.Path, docs_dir: pathlib.Path,
            extra_paths: list[str] | None = None,
            index_db: pathlib.Path | None = None) -> dict:
    """Walk the official surface breadth-first and reduce each page to identifiers."""
    pages: dict[str, dict] = {}
    unreachable: list[str] = []

    def text_of(payload) -> str:
        if isinstance(payload, str):
            return payload
        if isinstance(payload, dict):
            # Scan string values for identifiers; the values themselves are never emitted.
            return "\n".join(v for v in payload.values() if isinstance(v, str))
        return json.dumps(payload) if payload is not None else ""

    def record(path: str, payload) -> None:
        body = text_of(payload)
        apis = sorted(set(API_RE.findall(body)) | set(ATTR_RE.findall(body)))
        blocks = FENCE_RE.findall(body)
        imports = sorted({m for _lang, code in blocks for m in IMPORT_RE.findall(code)})
        pages[path] = {
            "kind": payload.get("kind") if isinstance(payload, dict) else None,
            "apis": apis,
            "code_blocks": len(blocks),
            "code_langs": sorted({lang for lang, _c in blocks if lang}),
            "imports": imports,
        }

    top = stock_get_docs(binary, ads_root, docs_dir, [""])[""]
    if not isinstance(top, dict):
        raise SystemExit("stock get_docs('') returned no index; is --docs-dir correct?")

    queue: list[str] = list(CATEGORY_ROOTS) + list(extra_paths or [])
    seen: set[str] = set()

    def drain(seed: list[str]) -> None:
        """Breadth-first fetch of `seed` and everything it references."""
        q: list[str] = list(seed)
        while q:
            batch, q = q[:80], q[80:]
            fresh = [p for p in batch if p not in seen]
            seen.update(fresh)
            if not fresh:
                continue
            for path, payload in stock_get_docs(binary, ads_root, docs_dir, fresh).items():
                if payload is None or _is_missing(payload):
                    unreachable.append(path)
                    continue
                record(path, payload)
                for child in _child_paths(payload, path):
                    if child not in seen:
                        q.append(child)

    drain(queue)
    # Second pass, seeded from our own corpus. Five official member pages are served by stock but
    # referenced by nothing crawlable, so a pure crawl loses them and the coverage gate silently
    # stops asking. The module boundary comes from the pages this crawl actually saw (kind
    # `module`), never from a guessed dot-count; candidates are then verified against stock exactly
    # like crawled paths, so a wrong split lands in `unreachable` and cannot inflate the reference.
    seeded = 0
    if index_db is not None and index_db.is_file():
        modules = {p[len("api/"):] for p, d in pages.items()
                   if p.startswith("api/") and d.get("kind") == "module"}
        cands = [p for p in member_candidates(index_db, modules) if p not in seen]
        seeded = len(cands)
        drain(cands)
    return {"ads_root": str(ads_root),
            "ads_version": next((ln.split("=", 1)[1].strip()
                                 for ln in (ads_root / "config/de_ver.cfg").read_text(
                                     errors="replace").splitlines()
                                 if ln.startswith("VERSION=")), "unknown"),
            # Structural facts only. The header's title/description are Keysight's own sentences;
            # this file's charter (see the module docstring) is “no prose”, and until now it broke
            # that promise on exactly those two fields — an artifact that contradicts its own
            # contract is worse than one with no contract, because nobody re-reads the contract.
            "index": {k: (len(v) if isinstance(v, list) else v)
                      for k, v in top.items()
                      if k not in PROSE_KEYS
                      and (not isinstance(v, str) or len(v) <= 24)},
            "n_pages": len(pages),
            "n_corpus_seeded_candidates": seeded,
            "unreachable": sorted(set(unreachable)),
            "pages": pages}


def member_candidates(index_db: pathlib.Path, modules: set[str]) -> list[str]:
    """Candidate official member-page paths, from our own corpus's member names.

    Our corpus got its member names from `objects.inv`, so it knows about members the crawl can
    never reach by following references — no decryption and no Keysight artifact involved. The
    split between `api/<module>/` and `<leaf>` is taken from module pages the crawl actually
    fetched, so it is measured rather than guessed from dot counts.
    """
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{index_db}?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    out: list[str] = []
    try:
        rows = con.execute("SELECT name FROM docs WHERE kind = 'member'")
    except sqlite3.Error:
        con.close()
        return []
    # Longest module wins: `keysight.ads.de.app` before `keysight.ads`.
    by_len = sorted(modules, key=len, reverse=True)
    for (name,) in rows:
        for m in by_len:
            if name.startswith(m + "."):
                out.append(f"api/{m}/{name[len(m) + 1:]}")
                break
    con.close()
    return sorted(set(out))


def spec_stamp_for(ads_root: pathlib.Path) -> str | None:
    """Which of our corpora was built from this install — by asking the corpora themselves."""
    for meta in sorted((ROOT / "corpus").glob("*/meta.json")):
        try:
            if json.loads(meta.read_text(encoding="utf-8")).get("ads_root") == str(ads_root):
                return meta.parent.name
        except (OSError, ValueError):
            continue
    return None


def coverage_contract(spec: dict) -> dict:
    """Keep only the fields consumed by the public coverage regression gate."""
    pages = {path: {"kind": data.get("kind")} for path, data in sorted(spec["pages"].items())}
    return {"ads_version": spec["ads_version"], "index": {"kind": spec["index"].get("kind")},
            "n_pages": len(pages), "pages": pages}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ads-root", required=True)
    ap.add_argument("--stock-binary", help="default: <root>/mcp/ads-mcp")
    ap.add_argument("--docs-dir", help="default: <root>/mcp/de")
    ap.add_argument("--out", help="write the spec JSON here")
    ap.add_argument("--paths-file", help="JSON list (or {path: …} map) of extra page paths to "
                        "try. Needed for completeness: category pages do not link their own "
                        "children, so pages under troubleshooting/, simulation/, skills/ and "
                        "system/ are only reachable by known path (see docs/DISTRIBUTION.md).")
    ap.add_argument("--show", action="store_true", help="print the coverage table")
    ap.add_argument("--seed-from-corpus", type=pathlib.Path,
                    help="corpus index.db whose member names seed extra candidate paths "
                         "(default: our corpus matching --ads_root's stamp)")
    args = ap.parse_args(argv)

    root = pathlib.Path(args.ads_root)
    # Read the reference executable and documentation from the same installation.
    binary = (pathlib.Path(args.stock_binary) if args.stock_binary
              else stock_paths.stock_binary(root))
    docs_dir = pathlib.Path(args.docs_dir) if args.docs_dir else root / "mcp/de"
    if binary is None:
        raise SystemExit(f"no stock ads-mcp for {root} — the reference has to come from the same "
                         "install we are auditing (see tools/stock_paths.py)")
    if not binary.is_file():
        raise SystemExit(f"no stock binary at {binary}")
    if not docs_dir.is_dir():
        raise SystemExit(f"no official docs corpus at {docs_dir}")
    if shutil.which("uv") is None:
        raise SystemExit("stock binary needs `uv` on PATH")

    extra: list[str] = []
    if args.paths_file:
        blob = json.loads(pathlib.Path(args.paths_file).read_text(encoding="utf-8"))
        extra = list(blob) if isinstance(blob, dict) else list(blob)
    # Seed from our own corpus by default: without it five real official pages are unreachable by
    # crawling, and the coverage gate would stop asking about them (see member_candidates).
    stamp = spec_stamp_for(root)
    seed = args.seed_from_corpus or (ROOT / "corpus" / stamp / "index.db" if stamp else None)
    if seed and pathlib.Path(seed).is_file():
        print(f"seeding member candidates from {seed}")

    spec = harvest(binary, root, docs_dir, extra, index_db=pathlib.Path(seed) if seed else None)
    print(f"official surface: {spec['n_pages']} pages under {root} "
          f"(ADS {spec['ads_version']}); identifiers only, no prose kept")

    # A contract nobody checks is a comment. If a future change starts emitting prose again, this
    # fails here at the producer instead of in a leak audit months later.
    leaked = sorted(PROSE_KEYS & set(spec["index"]))
    if leaked:
        raise SystemExit(f"spec would emit Keysight prose under index keys {leaked}; this file's "
                         "contract is structural facts and identifiers only")

    if args.out:
        pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.out).write_text(json.dumps(coverage_contract(spec), indent=2, ensure_ascii=False),
                                          encoding="utf-8")
        print(f"wrote {args.out}")

    if args.show:
        by_cat: dict[str, list[str]] = {}
        for p in spec["pages"]:
            by_cat.setdefault(p.split("/")[0], []).append(p)
        for cat in sorted(by_cat):
            mark = "  ← focus" if cat in FOCUS else ""
            print(f"  {cat:16s} {len(by_cat[cat]):4d}{mark}")
        for cat in FOCUS:
            paths = sorted(p for p in spec["pages"] if p.split("/")[0] == cat)
            if not paths:
                continue
            print(f"\n== {cat} ==")
            for p in paths:
                d = spec["pages"][p]
                print(f"  {p:52s} kind={d['kind'] or '-':9s} "
                      f"code={d['code_blocks']} apis={len(d['apis'])}")
                if d["apis"]:
                    print(f"      apis: {', '.join(d['apis'][:12])}"
                          f"{' …' if len(d['apis']) > 12 else ''}")
                if d["imports"]:
                    print(f"      imports: {', '.join(d['imports'][:8])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
