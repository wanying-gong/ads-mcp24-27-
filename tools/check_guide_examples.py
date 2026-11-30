#!/usr/bin/env python3
"""Gate: every code block in an authored guide must actually run in ADS.

A guide that names an API which does not exist is worse than no guide, and a corpus-resolvable
name is not enough: a method can exist in the docs and still be misused in an example that
never ran. So this executes every fenced block against a **live ADS session** through our own
server (headless `start_local_session`), and fails on the first exception.

Two layers of checking, because they catch different lies:
  * name check — references must resolve in their own manual index; absent entries
    require a live object probe in the same full-build SDK and are labelled SDK-ONLY;
  * execution check — each ```python block is run verbatim in the worker.

Blocks may opt out with a `manual` marker (```python manual) — used only for things that
genuinely cannot run headless (GUI-only, or code that opens a workspace the test cannot own).
Every opt-out is printed, so silent opt-out is visible in the gate output.

Usage
-----
  python3 tools/check_guide_examples.py docs_corpus/guides/troubleshooting/workspace-errors.md
  python3 tools/check_guide_examples.py docs_corpus/guides/**/*.md
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import pathlib
import re
import shutil
import signal
import sys
import tempfile
import time
from build_docs_corpus import ads_version_of, indexed_guide_sources
from discover_ads import kernel_number

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from verify_docs_parity import McpClient  # noqa: E402

BIN = ROOT / "mcp/target/debug/ads-mcp-classic"
CORPORA = sorted(p for p in (ROOT / "corpus").glob("*")) if (ROOT / "corpus").is_dir() else []

FENCE_RE = re.compile(r"```(python[ \t]*manual|python[ \t]*failing|python|py)[ \t]*\n(.*?)```", re.S)
# A 'failing' block must be followed by the error the author actually observed.
MEASURED_RE = re.compile(r"\bmeasured\b", re.I)
# Stronger evidence when the block uses a name that really exists: an observed exception, not
# just the word "measured".
ERROR_QUOTE_RE = re.compile(r"\bmeasured\b[^\n]{0,80}\b\w*(?:Error|Exception)\b", re.I | re.S)
API_RE = re.compile(r"\bkeysight(?:\.[A-Za-z_][A-Za-z0-9_]*){1,8}\b")
SEEDED_ALIAS = r"de|db|tech|ael|subst|util|dataset"
ATTR_RE = re.compile(rf"\b(?:{SEEDED_ALIAS})\.[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?\b")
# `from <module> import <name>[, <name>]` — the imported names are the part that can be fake.
FROM_IMPORT_RE = re.compile(
    r"^[ \t]*from[ \t]+(keysight(?:\.[A-Za-z_][A-Za-z0-9_]*){1,7})[ \t]+import[ \t]+"
    r"([A-Za-z_*][A-Za-z0-9_]*(?:[ \t]*,[ \t]*[A-Za-z_][A-Za-z0-9_]*)*)",
    re.M,
)

WORKER = ROOT / "compat/ads_mcp_repl/worker.py"


def seeded_aliases() -> dict[str, str]:
    """alias → module root, read from the worker's own seed table.

    Not hard-coded, because the mapping is not obvious and drifts: `de` is
    `keysight.ads.de`, but `db` is `keysight.ads.de.**db_uu**` and `tech` is
    `keysight.ads.de.tech`. A checker with its own copy of these would silently pass guides
    whose aliases no longer exist (or fail ones that do).
    """
    import ast
    tree = ast.parse(WORKER.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        # The worker annotates it (`_SEED_IMPORTS: tuple[str, ...] = (...)`), which is an
        # AnnAssign, not an Assign — matching only Assign silently finds nothing.
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
                isinstance(t, (ast.Name, ast.Attribute)) and
                getattr(t, "id", getattr(t, "attr", "")) == "_SEED_IMPORTS"
                for t in ([node.target] if isinstance(node, ast.AnnAssign) else node.targets)):
            out: dict[str, str] = {}
            for elt in getattr(node.value, "elts", []):
                stmt = elt.value if isinstance(elt, ast.Constant) else None
                if not isinstance(stmt, str) or not stmt.startswith("import "):
                    continue
                m = re.match(r"import ([\w.]+) as (\w+)$", stmt)
                if m:
                    out[m.group(2)] = m.group(1)
            return out
    raise SystemExit(f"could not read _SEED_IMPORTS from {WORKER}")


def corpus_names(corpus: pathlib.Path) -> set[str]:
    import sqlite3
    db = sqlite3.connect(str(corpus / "index.db"))
    names = {r[0] for r in db.execute("select name from docs")}
    db.close()
    return names


def _normalise(ref: str, aliases: dict[str, str]) -> list[str]:
    """Candidate fully-qualified spellings of a reference as a guide wrote it."""
    out = [ref]
    head, _, rest = ref.partition(".")
    if head in aliases:                       # seeded alias → real module root
        full = f"{aliases[head]}.{rest}" if rest else aliases[head]
        out.append(full)
    if not ref.startswith("keysight."):
        out.append(f"keysight.ads.{ref}")
        if head in aliases:
            out.append(f"{aliases[head]}.{rest}" if rest else aliases[head])
    return out


def resolvable(ref: str, names: set[str], aliases: dict[str, str]) -> bool:
    """Is `ref` something this corpus really has?

    Accepts an exact row, **or** a row that extends it: `keysight.ads.de` and `de.db_uu` name
    modules/submodules that have no row of their own but do have members, and a guide naming a
    module is legitimate as long as that module exists. Attribute paths (`de.Workspace.open`)
    resolve through their own row or through the owning class's prefix.
    """
    for cand in _normalise(ref, aliases):
        if cand in names:
            return True
        pref = cand + "."
        for n in names:
            if n.startswith(pref):
                return True
    return False


#: Preamble that returns the session to a pristine state. It rides along in the **same**
#: execute_python call as the block that follows, because that is what a reader does when they
#: paste a snippet — a snippet that only works after some separate housekeeping call is not the
#: snippet we published. It also halves the round trips.
RESET_CODE = (
    # Delete every name, including the worker's seeded aliases. Keeping them (the first version
    # kept `de`, `dataset`, …) carried module objects bound before any workspace existed. It also
    # keeps every published example self-contained: an example that only works because the worker
    # pre-imported something is not reproducible for a reader either.
    "for _n in [k for k in list(globals()) if k != '__builtins__']:\n"
    "    del globals()[_n]\n"
    # `open_workspace` moves the worker's cwd *into* the workspace (measured), so the next block
    # would otherwise sit in the directory it is about to delete.
    "import os as _os, tempfile as _tf\n"
    "_os.chdir(_os.environ['ADS_MCP_GUIDE_ROOT'])\n"
    "import keysight.ads.de as de\n"
    # ADS allows one open workspace: without closing it, a page that opened one makes every later
    # page fail with "A workspace is already open" — an order-dependent gate is a flaky gate.
    # Cleanup, not behaviour, so the broad except is deliberate here; inside a guide example it
    # would hide a wrong API name and is rejected.
    "try:\n"
    "    if de.workspace_is_open():\n"
    "        de.close_workspace()\n"
    "except Exception:\n"
    "    pass\n"
)


def process_start_time(pid: int) -> str | None:
    try:
        return pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


class AdsSession:
    """One headless ADS session, reused across files.

    Starting a session means a worker spawn plus a license checkout, which costs tens of
    seconds; the first version started one *per file*, which is what made authoring agents time
    out after writing 2 of 6 pages. One session for a whole run, with an explicit namespace
    reset between files — without the reset, a block in page B would pass because page A had
    already created the object it references, which is a false green of the worst kind.
    """

    def __init__(self, ads_root: pathlib.Path):
        # Version mixing guard. The gate picks its interpreter from ADS_MCP_PYTHON and its
        # install from --ads-root, and nothing connected them: the matrix ran the 2026 interpreter
        # against the default 2027 HPEESOF_DIR, `keysight.ads.de` failed to import, and every guide
        # file failed at once — a wall of red that looked like 18 broken guides but was one wrong
        # flag. Fail here, in one line, naming both halves.
        chosen = os.environ.get("ADS_MCP_PYTHON")
        if chosen and not os.environ.get("ADS_MCP_GUIDE_ALLOW_ROOT_MISMATCH"):
            real = pathlib.Path(chosen).resolve()
            if not str(real).startswith(str(ads_root.resolve()) + os.sep):
                raise RuntimeError(
                    f"ADS_MCP_PYTHON={chosen!r} is not an interpreter of {ads_root} — the session "
                    "would start with a mismatched install/interpreter pair and every guide would "
                    "'fail' at once. Pass --ads-root for the interpreter's install, or set "
                    "ADS_MCP_GUIDE_ALLOW_ROOT_MISMATCH=1 if you really mean it.")
        self.stamp, _ = ads_version_of(ads_root)
        self.api_checks: dict[str, bool] = {}
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="ads-mcp-guide-home-"))
        scratch = self.home / "examples"
        scratch.mkdir()
        env = dict(os.environ)
        env.update({
            "HOME": str(self.home),
            "HPEESOF_DIR": str(ads_root),
            "ADS_MCP_ALLOW_LICENSE": "1",   # headless execution needs a license checkout
            "ADS_MCP_GUIDE_ROOT": str(scratch),
            "TMPDIR": str(scratch),
            "ADS_MCP_WORKER_CWD": str(scratch),
        })
        self.client = McpClient([str(BIN), "--diagnostics"], env)
        self.broken: str | None = None
        is_err, text = self.client.tool("start_local_session", {})
        if is_err:
            self.broken = f"start_local_session failed: {text[:300]}"
            self.worker_pid: int | None = None
            return
        # start_local_session reports a failed import *inside* the payload with success:false;
        # treating that as a started session would make every block fail with a confusing error
        # instead of one honest sentence here.
        try:
            payload = json.loads(text)
        except ValueError:
            payload = {}
        if isinstance(payload, dict) and (payload.get("success") is False or "error" in payload):
            self.broken = str(payload.get("error") or "start_local_session reported failure")
            self.worker_pid = None
            return
        pid = payload.get("pid") if isinstance(payload, dict) else None
        self.worker_pid = pid if isinstance(pid, int) else None
        self.worker_start = process_start_time(pid) if self.worker_pid else None

    def api_available(self, reference: str) -> bool:
        """Check an undocumented reference in this exact installation's interpreter."""
        if reference not in self.api_checks:
            program = (
                "import importlib as __guide_importlib\n"
                "import keysight.ads.de as __guide_de\n"
                f"assert str(__guide_de.version()) == {kernel_number(self.stamp)!r}\n"
                f"__guide_parts = {reference!r}.split('.')\n"
                "__guide_object = __guide_importlib.import_module(__guide_parts[0])\n"
                "for __guide_number, __guide_part in enumerate(__guide_parts[1:], 1):\n"
                "    try:\n"
                "        __guide_object = getattr(__guide_object, __guide_part)\n"
                "    except AttributeError:\n"
                "        __guide_object = __guide_importlib.import_module('.'.join(__guide_parts[:__guide_number+1]))\n"
                "assert __guide_object is not None\n"
            )
            self.api_checks[reference] = self.run(program) is None
        return self.api_checks[reference]

    def run(self, code: str) -> str | None:
        """Execute `code`; return an error string, or None on success."""
        if self.broken:
            return self.broken
        # Record the actual exception class inside the selected interpreter. The
        # public MCP contract carries str(exc), so a client cannot infer its type.
        observed_code = (
            "try:\n"
            f"    exec({code!r}, globals())\n"
            "except Exception as __guide_execution_error:\n"
            "    raise RuntimeError(type(__guide_execution_error).__name__ + ': ' + str(__guide_execution_error)) from None\n"
        )
        is_err, text = self.client.tool("execute_python", {"code": observed_code})
        # `isError` alone is not enough: our execute_python answers a failed run with
        # isError=false and the failure inside the payload ({"success": false,
        # "error": "RuntimeError: boom"}) — measured. A checker that trusted isError
        # reported "code blocks ran in ADS" for `raise RuntimeError(...)`.
        if is_err:
            return text[:600]
        try:
            payload = json.loads(text)
        except ValueError:
            return f"unparseable result: {text[:300]}"
        if payload.get("success") is False or payload.get("error"):
            return (f"{payload.get('error') or 'success:false'}"
                    f"  stderr={str(payload.get('stderr'))[:300]}")
        return None

    def reset(self) -> str | None:
        """Reset as a standalone call.

        Kept for callers that want it; the block executors fold RESET_CODE into the block's own
        call instead, which is what actually works (see RESET_CODE).
        """
        return self.run(RESET_CODE)

    def close(self):
        """Close the session and guarantee the worker does not outlive it.

        Four orphaned workers once accumulated over an afternoon (harness runs killed before
        `close()`) and every later `create_new_library` / `create_dataset` then failed in a way
        that looked exactly like a guide defect. A gate that leaks sessions teaches the wrong
        lessons.
        """
        try:
            self.client.close()
        finally:
            self._reap_worker()
            shutil.rmtree(self.home, ignore_errors=True)

    def _reap_worker(self) -> None:
        pid = self.worker_pid
        if not isinstance(pid, int):
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if self.worker_start is None or process_start_time(pid) != self.worker_start:
                return  # The worker exited; a reused numeric pid is not ours.
            try:
                os.kill(pid, 0)
            except OSError:
                return                                    # already gone — the normal case
            try:
                os.kill(pid, sig)
            except OSError:
                return
            for _ in range(50):
                time.sleep(0.1)
                if process_start_time(pid) != self.worker_start:
                    return
                try:
                    os.kill(pid, 0)
                except OSError:
                    return
        raise RuntimeError(f"worker pid {pid} survived SIGKILL — investigate before trusting a run")


def run_blocks(code: list[str], session: AdsSession) -> list[tuple[int, str]]:
    """Execute each block in order in the shared session; returns (index, error) for failures.

    Blocks share one namespace within a file so a guide can build on its own earlier steps,
    exactly like a reader following the page top to bottom.
    """
    failures: list[tuple[int, str]] = []
    preamble = "import sys\n"
    for i, block in enumerate(code, 1):
        # The reset rides along in the first block's call: two calls would leave the DE session
        # half-initialised and break dataset creation (see RESET_CODE).
        lead = RESET_CODE if i == 1 else ""
        err = session.run(lead + preamble + block)
        if err:
            failures.append((i, err))
    return failures


def check_file(md: pathlib.Path, corpora: list[pathlib.Path], session: AdsSession | None) -> list[str]:
    guides_root = ROOT / "docs_corpus/guides"
    if md.resolve().is_relative_to(guides_root):
        corpora = [corpus for corpus in corpora if md.resolve() in {
            path.resolve() for path in indexed_guide_sources(guides_root, corpus).values()}]
        if not corpora:
            return []  # This source file is not selected for these kernels.
    problems: list[str] = []
    text = md.read_text(encoding="utf-8")
    aliases = seeded_aliases()

    def refs_in(s: str) -> set[str]:
        refs = set(API_RE.findall(s)) | set(ATTR_RE.findall(s))
        # `from keysight.ads.de.experimental import DesignBuilder` used to check only the module
        # (which exists everywhere) and never the imported name — so a 2027-only class could be
        # presented as portable. Bind imported names to their module and check those instead.
        for module, names_txt in FROM_IMPORT_RE.findall(s):
            for name in (n.strip() for n in names_txt.split(",")):
                name = name.split(" as ")[0].strip()
                if name and name != "*":
                    refs.add(f"{module}.{name}")
        return refs

    blocks = FENCE_RE.findall(text)
    # The page's explicit imports override the REPL's initial aliases. In ADS 2024
    # `db` is its own experimental user-unit API, not a newer installation's db_uu.
    for _, body in blocks:
        try:
            parsed_imports = ast.parse(body)
        except SyntaxError:
            continue
        for statement in ast.walk(parsed_imports):
            if isinstance(statement, ast.Import):
                for item in statement.names:
                    if item.asname and item.name.startswith("keysight."):
                        aliases[item.asname] = item.name
            elif isinstance(statement, ast.ImportFrom) and statement.module and statement.module.startswith("keysight."):
                for item in statement.names:
                    if item.name != "*":
                        aliases[item.asname or item.name] = f"{statement.module}.{item.name}"
    code = [(lang, body) for lang, body in blocks]
    manual = [i for i, (lang, _b) in enumerate(code, 1) if "manual" in lang]
    failing = [i for i, (lang, _b) in enumerate(code, 1) if "failing" in lang]
    runnable = [b for lang, b in code if "manual" not in lang and "failing" not in lang]

    # Two standards, deliberately asymmetric.
    #
    # * Anything a runnable block *calls* must have evidence in every applicable build:
    #   a manual entry or a labelled live SDK probe; an unchecked name cannot pass.
    # * A prose mention may name something that does not exist — but only to say so. Every
    #   line naming it must carry an explicit non-existence marker, which is what keeps the
    #   exemption from becoming a way to smuggle a made-up API into a guide.
    negation = re.compile(
        r"\b(?:does not exist|do not exist|no such (?:attribute|method|api|name|option)|"
        r"is not (?:documented|available|present|importable|supported)|not available|"
        r"not importable|does not import|absent from|removed in|no row|no page|"
        r"not in (?:the|any) (?:corpora|corpus)|nor in the official corpus|"
        r"raises `?AttributeError)\b", re.I)
    version_note = re.compile(r"\b(?:19|20)\d\d\b")

    code_refs: set[str] = set()
    # A `manual` block is exempt from *execution*, never from the name check: it is the one
    # place a fabricated API could hide behind a comment (measured: design-builder.md's shape
    # sketch was unchecked entirely). It gets one narrower allowance instead — a shape sketch
    # may show a version-scoped API, but only if the block itself carries the version marker
    # and the name resolves in at least one shipped corpus.
    manual_sketches: list[str] = [body for lang, body in code if "manual" in lang]
    names_by_corpus = [corpus_names(c) for c in corpora]
    for lang, body in code:
        # Even an error demonstration can delete a reader's data before reaching the
        # intended exception. Examples allocate their own root with mkdtemp instead.
        try:
            parsed = ast.parse(body)
        except SyntaxError:
            parsed = None  # Existing execution/name checks report invalid examples.
        if parsed is not None and any(
            isinstance(node, ast.Constant) and isinstance(node.value, str)
            and node.value.startswith("/tmp/") for node in ast.walk(parsed)
        ):
            problems.append("fixed /tmp path in example: allocate an owned root with tempfile.mkdtemp")
        if "manual" not in lang and "failing" not in lang:
            code_refs |= refs_in(body)

    for body in manual_sketches:
        for ref in sorted(refs_in(body)):
            hits = [resolvable(ref, n, aliases) for n in names_by_corpus]
            if not any(hits):
                problems.append(f"manual block calls an API that is not in any corpus: {ref}")
            elif not all(hits):
                # Present in some versions only: legitimate in a shape sketch, but the block
                # must say so, or a reader pastes it into a release that lacks it.
                if not version_note.search(body):
                    problems.append(
                        f"manual block calls a version-scoped API ({ref}) without a version "
                        f"marker in the block itself")

    prose = FENCE_RE.sub("", text)
    # The unit is a paragraph/list item, not a source line: markdown wraps at an arbitrary
    # column, so a per-line rule would test typography rather than meaning (a sentence whose
    # "does not exist" fell onto the next wrapped line would fail for no reason).
    blocks_text = [b for b in re.split(r"\n\s*\n", prose) if b.strip()]
    where: dict[str, list[str]] = {}
    for blk in blocks_text:
        for ref in refs_in(blk):
            where.setdefault(ref, []).append(blk)

    # A `failing` block demonstrates an error message — the one place a fake API is legitimately
    # shown — so it is policed as the mirror image of the normal rule: every name it uses must be
    # **absent** from every corpus (a fake cannot be smuggled in as real, and a real API cannot be
    # presented as broken); the block is executed and must actually raise, with no `try/except` to
    # fake it (a caught ImportError executes "successfully", which is how this pattern first
    # slipped past); and the page must quote the measured error right after the block.
    for i, (lang, body) in enumerate(code, 1):
        if "failing" not in lang:
            continue
        for corpus, names in zip(corpora, names_by_corpus):
            refs = refs_in(body)
            # Only leaf references: the import statement also yields the module itself, and the
            # module obviously exists — the claim under test is about the name being imported.
            leaves = {r for r in refs
                      if not any(o != r and o.startswith(r + ".") for o in refs)}
            for ref in sorted(leaves):
                if resolvable(ref, names, aliases):
                    # A real API may appear here, but only to demonstrate how it refuses: a
                    # working API presented as broken is the abuse this guards against, and the
                    # only evidence that distinguishes the two is the error that was observed.
                    if not ERROR_QUOTE_RE.search(text.split(body, 1)[-1][:400]):
                        problems.append(
                            f"{corpus.name}: 'failing' block calls an API that really exists "
                            f"({ref}) without quoting the measured error it produces")
        following = text.split(body, 1)[-1][:400] if body in text else ""
        if not (negation.search(following) or MEASURED_RE.search(following)):
            problems.append(
                f"block {i}: a 'failing' block must be followed by the measured error it shows")

    for corpus, names in zip(corpora, names_by_corpus):
        for ref in sorted(code_refs):
            if not resolvable(ref, names, aliases):
                live_match = (session is not None and getattr(session, "stamp", None) == corpus.name
                              and hasattr(session, "api_available") and any(
                                  session.api_available(candidate) for candidate in _normalise(ref, aliases)
                                  if candidate.startswith("keysight.")))
                if live_match:
                    print(f"    SDK-ONLY {corpus.name}: {ref}; verified in this SDK, absent from its manual index")
                else:
                    problems.append(f"{corpus.name}: code calls an API that is not in the corpus: {ref}")
        for ref in sorted(set(where) - code_refs):
            if resolvable(ref, names, aliases):
                continue
            lines = where[ref]
            if all(version_note.search(l) for l in lines):
                continue                      # version-scoped on purpose, and it says so
            if all(negation.search(l) or ERROR_QUOTE_RE.search(l) for l in lines):
                continue                      # named only to warn that it is not real, or the
                                              # paragraph quotes the error its absence produced
            problems.append(f"{corpus.name}: reference not in corpus: {ref}"
                            f"  (line: {lines[0].strip()[:70]})")

    if manual:
        print(f"    (manual blocks skipped: {manual})")
    if failing:
        print(f"    (failing blocks executed as failure demonstrations: {failing})")
    # A swallowed exception is invisible to both the reader and this gate: `open_library`
    # passed execution only because the example wrapped it in `except Exception`. Flag it
    # rather than silently bless it.
    for i, (lang, body) in enumerate(code, 1):
        if "manual" in lang:
            continue
        if re.search(r"except\s+(Exception|BaseException)\s*:", body):
            print(f"    ! block {i} catches Exception — a wrong API name would pass this "
                  "gate; name the exception you expect")
    if session and runnable:
        for i, err in run_blocks(runnable, session):
            problems.append(f"block {i} failed in live ADS: {err}")
    if session:
        # A `failing` block must fail for real, not merely be declared to.
        for i, (lang, body) in enumerate(code, 1):
            if "failing" not in lang:
                continue
            observed = session.run(RESET_CODE + body)
            if observed is None:
                problems.append(f"block {i}: marked 'failing' but it ran successfully")
            else:
                quoted = ERROR_QUOTE_RE.search(text.split(body, 1)[-1][:400])
                expected = re.search(r"\b(\w+(?:Error|Exception))\b", quoted.group()) if quoted else None
                if expected and not observed.startswith(expected.group(1) + ":"):
                    problems.append(f"block {i}: expected {expected.group(1)}, observed {observed[:200]}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", type=pathlib.Path)
    ap.add_argument("--ads-root", default="/usr/local/ADS2027")
    ap.add_argument("--no-exec", action="store_true", help="only check references, do not run")
    args = ap.parse_args(argv)

    stamp, _ = ads_version_of(pathlib.Path(args.ads_root))
    guide_root = ROOT / "docs_corpus/guides"
    corpora = [c for c in CORPORA if (c / "index.db").is_file()]
    target = next((corpus for corpus in corpora if corpus.name == stamp), None)
    if target is None:
        raise SystemExit(f"no corpus/{stamp}/index.db — build the selected ADS corpus first")
    selected = indexed_guide_sources(guide_root, target)
    allowed = {path.resolve() for path in selected.values()}
    if not args.no_exec and not BIN.is_file():
        raise SystemExit(f"build the server first: {BIN}")

    bad = 0
    applicable = 0
    session = None
    if not args.no_exec:
        session = AdsSession(pathlib.Path(args.ads_root))
    try:
        for f in args.files:
            if not f.is_file():
                print(f"FAIL {f}: no such file")
                bad += 1
                continue
            if f.resolve().is_relative_to(guide_root):
                canonical = f.resolve().relative_to(guide_root).with_suffix("").as_posix()
                if canonical in selected:
                    f = selected[canonical]
            if f.resolve().is_relative_to(guide_root) and f.resolve() not in allowed:
                print(f"NOT-APPLICABLE {f}: guide is not selected for {stamp}")
                continue
            print(f"  {f}")
            applicable += 1
            probs = check_file(f, corpora, session)
            for p in probs:
                print(f"    ✗ {p}")
            if probs:
                bad += 1
            else:
                execution = "code blocks ran in ADS" if session else "execution skipped (--no-exec)"
                print(f"    ✓ references resolve in every corpus; {execution}")
    finally:
        if session:
            session.close()
    if bad:
        print(f"\nFAIL: {bad} file(s) with problems")
        return 1
    if not applicable:
        print(f"SKIPPED: no supplied guide is verified for {stamp}")
        return 77
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
