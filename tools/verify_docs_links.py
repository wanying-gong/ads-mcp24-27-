#!/usr/bin/env python3
"""Check repository paths and links in Markdown documentation."""

from __future__ import annotations

import pathlib
import re
import sys
from urllib.parse import unquote, urlsplit

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOC_GLOBS = ["README.md", "CONTRIBUTING.md", "SECURITY.md", "THIRD_PARTY_NOTICES.md", "docs/*.md", "engineering/README.md"]
TOP = ("docs", "notes", "tools", "tests", "mcp", "compat", "corpus", "docs_corpus",
       "originals", "work", "dist")
FENCE = re.compile(r"^\s*(```|~~~)")
# `docs/foo.md`, `tools/x.py::bar`, `mcp/crates/.../lib.rs` — a repo-rooted path token.
PATH_RE = re.compile(
    r"(?<![\w./-])(" + "|".join(TOP) + r")/([\w.\-]+/)*[\w.\-]+/?")
EXTERNAL_RE = re.compile(r"(?<![\w./~])/(?:tmp|home|usr|var)/[\w./\-]*|~/[\w./\-]*")
PLACEHOLDER = ("<", "*", "{", "$", "..", "…")


def markdown_files() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for pattern in DOC_GLOBS:
        out.extend(sorted(ROOT.glob(pattern)))
    return out


def strip_fences(text: str) -> str:
    """Blank out fenced code blocks: they show command shapes, and `corpus/<stamp>` there is a
    template, not a claim that a path exists.

    Blank, never drop — a filter that removes lines shifts every reported line number away from
    the file, and a gate whose line numbers lie cannot be acted on.
    """
    out: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
            out.append("")
            continue
        out.append("" if in_fence else line)
    return "\n".join(out)


def looks_like_a_path(tok: str, root: pathlib.Path) -> bool:
    """Is this token a claim about a repo file, or just prose that happens to contain a slash?

    `tools/list` and `tools/list_changed` are MCP *methods*, and `<install>/mcp/de` is Keysight's
    corpus directory rather than our `mcp/` crate directory; treating either as a repo path would
    make the gate cry wolf, and a gate that cries wolf gets ignored. So a token only counts when
    it names something with a file extension, or an existing directory.
    """
    last = tok.rstrip("/").rsplit("/", 1)[-1]
    if "." in last:
        return True
    return (root / tok).is_dir()


def resolve(root: pathlib.Path, tok: str) -> pathlib.Path | None:
    """The file a token points at, tolerating two conventions docs actually use:

    * Rust tests are quoted as `tests/x.rs` when they live in a crate — the crate directory is
      searched rather than forcing every doc to spell the path out;
    * Python test ids are written `tests/test_foo.ClassName.method`, which is one file plus an
      address inside it.
    """
    direct = root / tok
    if direct.exists():
        return direct
    # `tests/test_x.Class.method` -> tests/test_x.py  (a test id is one file plus an address)
    if tok.startswith("tests/test_"):
        m = re.match(r"(tests/test_[\w\-]+)", tok)
        head = m.group(1) if m else tok.split(".py")[0]
        for cand in (root / f"{head}.py", root / head):
            if cand.exists():
                return cand
    if tok.startswith("tests/"):
        # Rust integration tests are quoted crate-relatively (`tests/cancellation.rs`,
        # `tests/common/mod.rs`) while they live under a crate. Match the whole tail, so a helper
        # module resolves too and not only a top-level test file.
        tail = tok[len("tests/"):]
        for crate in (root / "mcp" / "crates").glob(f"*/tests/{tail}"):
            if crate.exists():
                return crate
    return None


# A path that a document says is *planned* is not a broken reference; it is a promise about the
# future, and prose is where that promise belongs. The marker has to be on the same line, so a
# stale claim reads as a failure once the wording is edited away.
PLANNED_MARKERS = ("计划中", "未实现", "待实现", "新建", "planned", "will live", "not yet")
# Same idea for a path that belongs to Keysight's own package layout rather than this repo.
THEIRS_MARKERS = ("不是本仓库", "他们包里", "他们二进制", "vendor-side", "their own")


def marker_exempt(line: str) -> bool:
    return any(m in line for m in PLANNED_MARKERS + THEIRS_MARKERS)


def candidates_of(text: str) -> list[tuple[int, str, str]]:
    """(line number, path token, whole line) — the line travels with the token so a declared
    "this one is planned / theirs" can be honoured."""
    out: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for m in PATH_RE.finditer(line):
            tok = m.group(0).rstrip(".,;:)")
            if any(p in tok for p in PLACEHOLDER):
                continue
            if not looks_like_a_path(tok, ROOT):
                continue
            out.append((lineno, tok, line))
    return out


def candidates(text: str) -> list[tuple[int, str]]:
    return [(lineno, tok) for lineno, tok, _line in candidates_of(text)]


# --- claims about gate results -------------------------------------------------------------
#
# The README promises numbers ("51/51", "146 passed", "PASS=25"). Promises rot first. Rather than
# trusting them, the gate reads the last real matrix block in docs/VALIDATION.md and compares the
# primary count of each gate the README quotes. A number that no longer matches what the matrix
# actually printed is a documentation lie, and the fix is either the doc or the code — never the
# doc file alone.
COUNT_RE = re.compile(r"\b(\d+)/(\d+)\b")
PASS_RE = re.compile(r"\b(\d+) passed\b")
TESTS_RE = re.compile(r"\b(\d+) tests?\b")
ROW_RE = re.compile(r"^\|\s*([a-z0-9-]+)\s*\|\s*(\S+)\s*\|\s*(PASS|FAIL|SKIP)\s*\|\s*([^|]*)\|", re.M)


def primary_count(text: str) -> str | None:
    """The one number a gate line is about.

    The harnesses do not agree on a format — cargo prints ``146 passed``, unittest ``Ran 45 tests``,
    the MCP harnesses ``51/51 passed`` — so all three spellings count, in this order.
    """
    m = COUNT_RE.search(text)
    if m:
        return m.group(0)
    m = PASS_RE.search(text)
    if m:
        return f"{m.group(1)} passed"
    m = TESTS_RE.search(text)
    if m:
        return f"{m.group(1)} tests"
    return None


def matrix_gate_names() -> set[str]:
    """The gate names ``tools/matrix.sh`` actually runs — the only words the README may quote
    numbers for."""
    matrix = ROOT / "tools" / "matrix.sh"
    if not matrix.is_file():
        return set()
    return set(re.findall(r'run_gate\s+"([a-z0-9-]+)"', matrix.read_text(encoding="utf-8")))


def evidence_counts_by_gate() -> dict[str, set[str]]:
    """gate -> every count string the matrix has printed for it (newest blocks included)."""
    ev = ROOT / "docs" / "VALIDATION.md"
    out: dict[str, set[str]] = {}
    if not ev.is_file():
        return out
    for gate, _ver, _status, detail in ROW_RE.findall(ev.read_text(encoding="utf-8")):
        c = primary_count(detail)
        if c:
            out.setdefault(gate, set()).add(c)
    return out


# Paths that live outside the repository *by nature*: the ADS install is the subject of the
# study, the sandbox HOMEs and scratch dirs are per-run, and ~/.hpeesof/.eesoflic are the real
# on-disk locations our own docs are describing. Warning about these 43 times taught everyone to
# skim the warnings, which is worse than having no check.
EXTERNAL_OK = (
    "/usr/local/ADS", "/opt/ADS_license", "/usr/local/nexus",
    "~/hpeesof", "~/.eesoflic", "~/Workspace",
    "~/.config/ads-mcp/", "~/.copilot/", "~/.codex/", "~/.pi/",
    "~/.agents/skills/", "~/.claude/skills/",
    "/tmp/ads-mcp-scratch-home", "/tmp/ads_mcp_worker_cwd", "/tmp/ads-mcp-npm",
    "/tmp/ads-mcp-scratch", "/tmp/demo_wrk", "/tmp/ads_guide", "/tmp/mcp_gui_gate",
    "/tmp/g1_", "/tmp/ads_session", "/tmp/adsdocs",
)

# A number quoted with one of these is *as-at-measured*: a milestone or changelog value that is
# allowed to disagree with today's matrix on purpose. Without this exemption the stale-number
# check would demand that history be rewritten.
AS_AT_RE = re.compile(r"当时值|当时|历史|里程碑|as-at|变更日志|已删|可复现|临时件|\d{4}-\d{2}-\d{2}")


def latest_green_counts() -> dict[str, set[str]]:
    """gate -> counts printed by the newest **green** (FAIL=0) matrix run.

    ``evidence_counts_by_gate()`` collects from every historical block, which makes the stale-
    number check useless: a stale ``15/15`` still matches some old run and passes. Comparing
    against today's reality is the whole point of the check.
    """
    ev = ROOT / "docs" / "VALIDATION.md"
    if not ev.is_file():
        return {}
    blocks = re.split(r"^## Matrix run .*$", ev.read_text(encoding="utf-8"), flags=re.M)
    for block in reversed(blocks):
        if "FAIL=0" not in block:
            continue
        out: dict[str, set[str]] = {}
        for gate, _ver, _status, detail in ROW_RE.findall(block):
            c = primary_count(detail)
            if c:
                out.setdefault(gate, set()).add(c)
        if out:
            return out
    return {}


# Harness filename (as quoted in a command block) -> the gate whose row carries its truth.
HARNESS_GATE = {
    "verify_session.py": "gui-session",
    "verify_docs_parity.py": "docs-parity",
    # verify_rust_server.py answers for two gates depending on the scenario: the offline
    # 51-item run and the live-provider 76-item run. Mapping it to one alone produced a
    # false accusation when a doc legitimately quoted the live number.
    "verify_rust_server.py": "server-offline,server-live-provider",
    "verify_search_ranking.py": "search-ranking",
    "verify_local_session.py": "headless-local-session",
    "verify_feature_parity.py": "feature-parity",
    "verify_cancellation.py": "cancellation",
}
COUNT_RATIO_RE = re.compile(r"\b\d+/\d+\b")
COUNT_INT_RE = re.compile(r"(\d+)\s*(?:项|tests?|passed)")


def _rel(doc: pathlib.Path) -> str:
    """Report a doc path without ever crashing the gate.

    ``relative_to`` raises for any path outside ROOT; a docs gate must not die because one
    stray file was handed to it.
    """
    try:
        return str(doc.relative_to(ROOT))
    except ValueError:
        return str(doc)


def check_command_block_claims(problems: list[str], warnings: list[str]) -> None:
    """Command blocks and their 「期望 N 项全绿」 comments also state current facts.

    The gate used to check only the README table and PROGRESS' 当前状态 block, so the quick-reproduce
    block kept advertising 134 cargo tests, 35/35 docs parity and a 43-item end-to-end run long
    after reality moved on. A number that reads as 「now」 must be checked wherever it sits; a
    number marked as-at is left alone.
    """
    green = latest_green_counts()

    def want_ratios(gate: str) -> set[str]:
        return {c for c in green.get(gate, set()) if "/" in c}

    def want_ints(gate: str) -> set[int]:
        out = set()
        for c in green.get(gate, set()):
            m = re.match(r"(\d+)", c)
            if m:
                out.add(int(m.group(1)))
        return out

    for doc in markdown_files():
        text = doc.read_text(encoding="utf-8")
        rel = _rel(doc)
        for block in fenced_blocks(text):
            for line in block.splitlines():
                if AS_AT_RE.search(line):
                    continue
                ratios = set(COUNT_RATIO_RE.findall(line))
                ints = {int(x) for x in COUNT_INT_RE.findall(line)}
                if not ratios and not ints:
                    continue
                relevant = any(harness in line for harness in HARNESS_GATE) or any(
                    command in line for command in ("cargo test", "unittest discover"))
                if relevant and not green:
                    warnings.append(f"{rel}: command quotes test counts without a green matrix baseline")
                    continue
                for harness, gates_csv in HARNESS_GATE.items():
                    if harness not in line:
                        continue
                    want: set[str] = set()
                    for gate in gates_csv.split(","):
                        want |= want_ratios(gate)
                    if not want:
                        continue
                    bad = sorted(r for r in ratios if r not in want)
                    if bad:
                        problems.append(
                            f"{rel}: command block says {harness} yields {bad}, but the last "
                            f"green matrix run printed {sorted(want)} for {gates_csv}")
                if "cargo test" in line and ints and want_ints("rust-tests"):
                    if not ints & want_ints("rust-tests"):
                        problems.append(
                            f"{rel}: command block claims cargo test has {sorted(ints)} tests, but "
                            f"the last green run printed {sorted(want_ints('rust-tests'))}")
                if "unittest discover" in line and ints and want_ints("python-tests"):
                    if not ints & want_ints("python-tests"):
                        problems.append(
                            f"{rel}: command block claims the python suite has {sorted(ints)} "
                            f"tests, but the last green run printed "
                            f"{sorted(want_ints('python-tests'))}")


# The "当前状态" block in PROGRESS.md is the surface every new session reads first, so a stale
# number there is worse than a stale number in a changelog: it is mistaken for truth. Its counts
# are prose ("cargo 115 绿"), not table cells, so they get their own patterns.
#
# Scope matters: only the 「当前计数」 sub-block quotes matrix results. Other lines in the same
# block quote numbers that the matrix never produces (the official Inspector's 17/17, the TS SDK's
# 7/7, P1's real-GUI 17/17), and checking those against EVIDENCE would demand evidence that cannot
# exist. So the check is bounded to the sub-block that claims to be matrix-derived — a boundary the
# document itself declares with its 「当前计数」 and 「第三方客户端」 labels.
STATUS_LABEL = "当前计数"
COUNT_SUBBLOCK_RE = re.compile(r"当前计数(.*?)第三方客户端", re.S)
CARGO_CLAIM_RE = re.compile(r"cargo\s+(\d+)\s*绿")
PY_CLAIM_RE = re.compile(r"python\s+(\d+)\s*绿")
# A fence line may carry an info string (```bash, ```python); matching only bare fences made
# every ```bash command block invisible to the number checks — the check passed by reading
# nothing, which is the worst kind of green.
FENCE_SPLIT_RE = re.compile(r"^[ \t]*(?:```|~~~).*$", re.M)


def fenced_blocks(text: str) -> list[str]:
    """Contents of each fenced code block, in order."""
    parts = FENCE_SPLIT_RE.split(text)
    # split() alternates outside/inside/outside/… because every fence line is a separator
    return [p for i, p in enumerate(parts) if i % 2 == 1]



def check_result_claims(problems: list[str], warnings: list[str]) -> None:
    """README quotes gate expectations; EVIDENCE records what the matrix really printed.

    The README's own table is 3 columns (gate | what it runs | expected), which is *not* the
    matrix's 4-column row format — so it gets its own parser. Reusing the matrix regex here once
    silently matched nothing, which is the worst failure a checker can have: it reports PASS while
    reading nothing.
    """
    gates = matrix_gate_names()
    green = latest_green_counts()
    evidence = green or evidence_counts_by_gate()
    if not gates:
        warnings.append("tools/matrix.sh: no run_gate lines found — gate-name consistency "
                        "is unverified")
        return

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    development = ROOT / "docs" / "DEVELOPMENT.md"
    if development.is_file():
        readme += "\n" + development.read_text(encoding="utf-8")
    seen: set[str] = set()
    for line in readme.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        gate = cells[0].strip("`")
        if gate not in gates:
            continue
        seen.add(gate)
        want = primary_count(" ".join(cells[1:]))
        if want is None:
            continue                     # a row that quotes no count cannot disagree
        have = evidence.get(gate, set())
        if not have:
            warnings.append(f"README.md: gate '{gate}' claims {want}, but no matrix run in "
                            "docs/VALIDATION.md records it — run the matrix before quoting it")
        elif want not in have:
            problems.append(f"README.md: gate '{gate}' claims {want} but the matrix has only "
                            f"printed {sorted(have)} — the docs and the code disagree")
        elif not green:
            warnings.append(f"README.md: gate '{gate}' claims {want}, checked against historical runs only")

    for gate in sorted(gates - seen):
        problems.append(f"README.md: matrix runs gate '{gate}' but README/DEVELOPMENT never "
                        "mentions it — nobody will know to expect it")



MATRIX_SUMMARY_RE = re.compile(r"PASS=(\d+) FAIL=(\d+) SKIP=(\d+)")


def last_matrix_summary(path: pathlib.Path) -> str | None:
    """The run the README's promise is measured against: the newest **green** one.

    The README says "expect PASS=N FAIL=0 SKIP=M", i.e. it describes a green run, so it is compared
    against the newest green run in the log. Falling back to the newest run at all only matters when
    no green run exists — then a red world must mismatch the green promise and stop the build.

    Measured pitfall: comparing against the *literally last* run creates a self-reference cycle,
    because this very gate is part of the matrix. A red ``docs-links`` row makes the next run look
    stale no matter what, so the promise can never be repaired. Nothing grades itself.
    """
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    blocks = re.split(r"^## Matrix run .*$", text, flags=re.M)[1:] or [text]
    latest: str | None = None
    for block in reversed(blocks):
        found = MATRIX_SUMMARY_RE.findall(block)
        if not found:
            continue
        p, f, s = found[-1]
        summary = f"PASS={p} FAIL={f} SKIP={s}"
        latest = latest or summary
        if f == "0":
            return summary
    return latest


def check_matrix_summary_claim(problems: list[str], warnings: list[str]) -> None:
    """The README's 'on this machine expect PASS=… FAIL=0 SKIP=…' is the promise a newcomer runs
    the matrix against. If it disagrees with the last real run, either the code regressed or the
    README is fiction — both are worth stopping for."""
    have = last_matrix_summary(ROOT / "docs" / "VALIDATION.md")
    if have is None:
        return
    readme = ROOT / "README.md"
    if not readme.is_file():
        return
    for claimed in MATRIX_SUMMARY_RE.findall(readme.read_text(encoding="utf-8")):
        p, f, s = claimed
        if f != "0":
            problems.append(f"README.md: expects FAIL={f} — the documented expectation for the "
                            "matrix must be a green run")
            continue
        want = f"PASS={p} FAIL={f} SKIP={s}"
        if want != have:
            problems.append(f"README.md: promises {want} but the last matrix run printed {have} "
                            "— either a gate changed or the README is fiction")


def check_references(docs: list[pathlib.Path], problems: list[str], warnings: list[str]) -> None:
    """Flag doc lines that point at files which are not in the repository.

    Extracted from main() so the verdict itself is testable: an earlier test only checked that the
    transient marker regex matched some string, which stayed green even when the checker still
    called a declared-transient citation a problem.
    """
    for doc in docs:
        text = strip_fences(doc.read_text(encoding="utf-8"))
        for lineno, tok, line in candidates_of(text):
            if resolve(ROOT, tok) is not None:
                continue
            if tok.startswith("originals/"):
                warnings.append(f"{doc.relative_to(ROOT)}:{lineno}: local reference: {tok}")
                continue
            if marker_exempt(line):
                warnings.append(f"{doc.relative_to(ROOT)}:{lineno}: declared planned/foreign "
                                f"path: {tok}")
                continue
            if tok.startswith("work/") and AS_AT_RE.search(line):
                # Same verdict as the evidence check below: work/ holds pid files and logs that a
                # run creates and deletes, so citing one *as history* is legitimate. Without this
                # the two checks disagree about the same token, and an honest as-at sentence about
                # a file this very fix deleted becomes a "problem".
                warnings.append(f"{doc.relative_to(ROOT)}:{lineno}: cites a transient work/ "
                                f"artifact as history: {tok}")
                continue
            problems.append(f"{doc.relative_to(ROOT)}:{lineno}: referenced but missing: {tok}")


def check_markdown_links(docs: list[pathlib.Path], problems: list[str]) -> None:
    """Resolve actual local Markdown links relative to the document containing them."""
    for doc in docs:
        text = strip_fences(doc.read_text(encoding="utf-8"))
        for match in re.finditer(r"\[[^\]\n]*\]\((<[^>]+>|[^\s)]+)(?:\s+\"[^\"]*\")?\)", text):
            target = match.group(1).strip("<>")
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or not parsed.path:
                continue
            path = doc.parent / unquote(parsed.path)
            if not path.exists():
                line = text.count("\n", 0, match.start()) + 1
                problems.append(f"{doc.relative_to(ROOT)}:{line}: broken Markdown link: {target}")


def main() -> int:
    problems: list[str] = []
    warnings: list[str] = []

    docs = markdown_files()
    if not docs:
        print("FAIL: no markdown found — the gate would prove nothing")
        return 1

    check_references(docs, problems, warnings)
    check_markdown_links(docs, problems)

    # Every script we ship should be documented somewhere. Match the bare filename anywhere in
    # any doc — the README's tools listing writes `verify_rust_server.py` under a `tools/` header
    # without repeating the prefix, and a command line inside a fenced block counts as documentation
    # too (that is literally how a gate is run).
    corpus_text = "\n".join(d.read_text(encoding="utf-8") for d in docs)
    for script in sorted((ROOT / "tools").glob("*.py")):
        if script.name not in corpus_text:
            problems.append(f"tools/{script.name}: missing from the documentation")
    # Tests are documentation too: a test module nobody names is a test nobody looks for when the
    # behaviour it protects changes.
    for test in sorted(ROOT.glob("tests/test_*.py")):
        if test.name not in corpus_text:
            problems.append(f"tests/{test.name}: no document mentions it — say what it protects, "
                            "or delete it")

    # The doc index must match the docs directory.
    index = ROOT / "docs" / "README.md"
    if index.is_file():
        index_text = index.read_text(encoding="utf-8")
        for md in sorted((ROOT / "docs").glob("*.md")):
            if md.name == "README.md":
                continue
            if md.name not in index_text:
                problems.append(f"docs/README.md: missing link to {md.name}")
    else:
        problems.append("docs/README.md: missing doc index")

    # Evidence kept outside the repo.
    for doc in docs:
        text = strip_fences(doc.read_text(encoding="utf-8"))
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in EXTERNAL_RE.finditer(line):
                tok = m.group(0)
                if tok.startswith(EXTERNAL_OK):
                    continue            # located outside the repo by nature, not lost evidence
                if tok.startswith("work/"):
                    # work/ is where our own runs drop logs and pid files: gitignored, so it is
                    # invisible in git status but real on this machine. Citing one is fine while
                    # it exists and is declared transient; citing a *dead* one is a claim nobody
                    # can check, and citing it as evidence is how docs quietly rot.
                    if (ROOT / tok).exists():
                        continue
                    if AS_AT_RE.search(line):
                        continue
                    problems.append(
                        f"{doc.relative_to(ROOT)}:{lineno}: cites {tok}, which no longer exists — "
                        "summarize the decisive facts in docs/VALIDATION.md or state the command "
                        "that regenerates it")
                    continue
                warnings.append(f"{doc.relative_to(ROOT)}:{lineno}: evidence lives outside the "
                                f"repo and will be lost: {tok}")

    # Gates the matrix runs must be discoverable from the README, and the numbers the README
    # quotes must be numbers the matrix has actually printed.
    check_result_claims(problems, warnings)
    check_command_block_claims(problems, warnings)
    check_matrix_summary_claim(problems, warnings)

    for w in warnings:
        print(f"WARN  {w}")
    for p in problems:
        print(f"FAIL  {p}")
    print(f"\n{len(markdown_files())} docs checked, {len(problems)} problems, {len(warnings)} warnings")
    if problems:
        return 1
    print("PASS: the docs agree with the repository")
    return 0


if __name__ == "__main__":
    sys.exit(main())
