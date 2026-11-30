#!/usr/bin/env python3
"""Fail when ADS (or a test run) has left runtime droppings inside the repository.

Why this gate exists
--------------------
ADS writes `de_sim.cfg` and `hpeesofsim.cfg` into the *current working directory* of
whichever process touches the design environment.  Our worker inherits the MCP
server's cwd (stock `ads-mcp` behaves the same way — `_mcp_worker.py` never touches
the working directory), so a verification run started from the repository root drops
those files **into the repository**.

That is bad twice over:

1. The repository gets littered with files nobody authored, and `git status` is not a
   reliable tripwire because they are gitignored — ignored means invisible, not clean.
2. Worse than litter: the next ADS run from that same directory *reads* them back.  A
   gate can then pass or fail depending on what a previous gate left behind, which is
   the exact shape of bug that looks like a server defect and is really cross-run
   contamination.

The fix is `ADS_MCP_WORKER_CWD` (see `Env::worker_cwd`): the harness parks the worker
in a scratch directory.  This gate is the tripwire that says whether that is working.

What it checks
--------------
* FAIL  — ADS workspace/simulation droppings **anywhere in the working tree**:
  `de_sim.cfg`, `hpeesofsim.cfg`, `cds.lib`, `ads.cfg`, `hfss.cfg`, `*_wrk`, `*.ds_dir`,
  `*.aedb`.  These are only ever produced by running ADS, so their presence means some
  run leaked into the repo.  (They used to be checked in the repository *root* only, and
  the walk pruned `work/`, `corpus/`, `originals/`, `dist/` and every dot-directory — so
  a `*.ds_dir` or `cds.lib` under any of those was permanently invisible to the gate.
  Scratch trees are precisely where runs are started from, which is why they are scanned
  now.)
* WARN  — `__pycache__` / `*.pyc` / `*.egg-info`.  Normal byproducts of running the
  test suite; noisy, not contamination, so they must not be able to fail the matrix.

Only pure build/VCS artifact trees are ever pruned (`__pycache__`, `target`, `node_modules`,
`.git`, virtualenvs).  A pruned directory's *own name* is still matched against the ADS
patterns before it is pruned, so pruning cannot hide a workspace called `run_wrk`.

Negative control: `tests/test_verify_clean_tree.py` builds throwaway trees that must be
rejected (a `cds.lib` in a subdirectory, a `foo.ds_dir` under `work/`, a `bar_wrk` two
levels down) and one that must be accepted.  By hand: `touch <dir>/de_sim.cfg` makes this
exit 1; deleting it makes it exit 0 again.  A gate that can only say PASS is not a gate.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# File names that only ever appear when ADS ran somewhere it should not have.
ADS_EXACT = {
    "de_sim.cfg",
    "hpeesofsim.cfg",
    "cds.lib",
    "ads.cfg",
    "hfss.cfg",
}
# Directory/file name globs with the same property (an ADS workspace, dataset dir, AEDT project).
ADS_GLOBS = [
    "*_wrk",          # an ADS workspace created in place
    "*.ds_dir",       # dataset directory
    "*.aedb",         # AEDT project directory
]
# Reported but never fatal.
WARN_GLOBS = [
    "**/__pycache__",
    "**/*.pyc",
    "**/*.egg-info",
]
# Pure build / VCS / dependency artifacts. These are the *only* pruned trees, and unlike the old
# SKIP_DIRS they contain nothing a run could read back: no `work/`, no `corpus/`, no `originals/`,
# no `dist/`, no dot-directories (`.venv` excepted, being a dependency tree rather than a scratch
# one).
BUILD_PRUNE = {
    "__pycache__", "target", "node_modules", ".git", ".hg", ".svn",
    ".venv", "venv", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}


def _age(path: Path) -> str:
    try:
        days = (time.time() - path.stat().st_mtime) / 86400.0
    except OSError:
        return "?"
    return f"{days:.1f}d old"


def _walk(root: Path) -> tuple[list[Path], set[str], list[str]]:
    """Yield every path below root; prune only pure build artifacts.

    Returns (paths, pruned_dir_names, unreadable_dirs). A directory we cannot list is a hole in
    the scan, so it is returned for the caller to fail on rather than swallowed.
    """
    seen: list[Path] = []
    pruned: set[str] = set()
    unreadable: list[str] = []
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir())
        except OSError as exc:
            unreadable.append(f"{d.relative_to(root)}: {exc.__class__.__name__}: {exc}")
            continue
        for child in entries:
            # Name is matched *before* any pruning decision, so a pruned tree cannot shelter a
            # workspace directory named e.g. `sweep_wrk`.
            seen.append(child)
            if child.is_dir():
                if child.name in BUILD_PRUNE:
                    pruned.add(child.name)
                    continue
                stack.append(child)
    return seen, pruned, unreadable


def check(root: Path, allow_dirty: tuple[str, ...] = ()) -> tuple[list[str], list[str], list[str]]:
    """(failures, warnings, allowed).

    `allow_dirty` is an *explicit* caller-supplied exemption list (fnmatch on the repository-relative
    path). It is empty by default and every use is counted/reported, so an exemption is a decision somebody
    made out loud rather than a rule baked into the gate.
    """
    fails: list[str] = []
    warns: list[str] = []
    allowed: list[str] = []

    paths, pruned, unreadable = _walk(root)
    for p in paths:
        rel = p.relative_to(root)
        where = "(repository root)" if len(rel.parts) == 1 else "(inside the tree)"
        hits: list[str] = []
        if p.name in ADS_EXACT:
            hits.append(f"{p.name} — ADS/runtime droppings ({_age(p)}). Run verification with "
                        "ADS_MCP_WORKER_CWD=<scratch dir> and delete the leftover.")
        for pattern in ADS_GLOBS:
            if fnmatch.fnmatch(p.name, pattern):
                hits.append(f"matched {pattern} ({_age(p)}) — something ran ADS here instead of "
                            "in a scratch directory.")
        for finding in hits:
            line = f"{rel}: {finding} {where}"
            match = next((pat for pat in allow_dirty if fnmatch.fnmatch(str(rel), pat)), None)
            if match:
                allowed.append(f"{rel}: {finding} — exempted by --allow-dirty {match!r}")
            else:
                fails.append(line)
    for d in unreadable:
        # "Could not look" is never "looked and found nothing". An unreadable directory cannot be
        # exempted either: you cannot grant a pardon for a room nobody entered.
        fails.append(f"{d}: directory could not be read; the clean-tree scan is incomplete")

    for pattern in WARN_GLOBS:
        for p in sorted(root.glob(pattern)):
            if any(part in BUILD_PRUNE for part in p.relative_to(root).parts):
                continue
            warns.append(f"{p.relative_to(root)}: byte-compiled leftovers, harmless")
    return fails, warns, allowed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(REPO), help="repository root (default: this repo)")
    ap.add_argument("--strict-warnings", action="store_true",
                    help="treat warnings as failures (not used by the matrix)")
    ap.add_argument("--allow-dirty", default="",
                    help="comma-separated fnmatch patterns (repository-relative) whose ADS "
                         "droppings are exempted; ALLOWED-DIRTY counts and examples disclose use. "
                         "Empty by default — a scratch tree is exempted out loud or not at all.")
    ap.add_argument("--report", type=Path, help="save every finding, including omitted console details")
    ap.add_argument("--max-details", type=int, default=3, help="examples per category; 0 prints all")
    args = ap.parse_args(argv)
    if args.max_details < 0:
        ap.error("--max-details must be nonnegative")

    root = Path(args.root).resolve()
    if not (root / ".git").exists():
        print(f"ERROR: {root} is not a repository root", file=sys.stderr)
        return 2

    fails, warns, allowed = check(root, tuple(a for a in args.allow_dirty.split(",") if a))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({
            "root": str(root), "allow_dirty": args.allow_dirty.split(","),
            "failures": fails, "warnings": warns, "allowed": allowed,
        }, indent=2) + "\n", encoding="utf-8")
    for label, findings in (("FAIL", fails), ("ALLOWED-DIRTY", allowed), ("WARN", warns)):
        shown = min(args.max_details, len(findings)) if args.max_details else len(findings)
        if shown < len(findings):
            print(f"{label}: {len(findings)} total; {len(findings)-shown} details omitted" +
                  (f"; full report: {args.report}" if args.report else "; use --report or --max-details 0"))
        for line in findings[:args.max_details or None]:
            print(f"{label}: {line}")

    if fails:
        print(f"\n{len(fails)} contaminating file(s) in the working tree")
        return 1
    if warns and args.strict_warnings:
        print(f"\n{len(warns)} warning(s), promoted to failures by --strict-warnings")
        return 1
    print("PASS: the repository contains no runtime droppings of its own")
    return 0


if __name__ == "__main__":
    sys.exit(main())
