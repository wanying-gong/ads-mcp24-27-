#!/usr/bin/env python3
"""Preview or remove build caches and expired successful test scratch directories."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
import os
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
BUILD_CACHES = (".fingerprint", "build", "deps", "examples", "incremental")
SOURCE_DIRS = ("compat", "engineering", "tests", "tools")


def cache_paths(root: Path) -> list[Path]:
    """Only known Cargo caches and source bytecode; never traverse research trees."""
    paths = [
        root / "mcp/target" / profile / name
        for profile in ("debug", "release")
        for name in BUILD_CACHES
    ]
    for name in SOURCE_DIRS:
        for directory, children, _ in os.walk(root / name, followlinks=False):
            children[:] = [
                child
                for child in children
                if child not in {".git", ".venv", "node_modules"}
            ]
            if "__pycache__" in children:
                paths.append(Path(directory) / "__pycache__")
                children.remove("__pycache__")
    selected = []
    for path in paths:
        if not path.exists() and not path.is_symlink():
            continue
        # Validate the whole plan before removing anything. In particular a
        # linked target/debug must not make the tool touch another checkout.
        if any(parent.is_symlink() for parent in (path, *path.parents)):
            raise ValueError(f"Refusing a linked cache path: {path}")
        if not path.is_dir() or not path.resolve().is_relative_to(root):
            raise ValueError(f"Invalid cache directory: {path}")
        selected.append(path)
    return selected


def directory_bytes(path: Path) -> int:
    total = 0
    for directory, _, files in os.walk(path, followlinks=False):
        total += sum((Path(directory) / name).lstat().st_size for name in files)
    return total


SCRATCH_REPORTS = ("result.json", "acceptance.json")
SCRATCH_PREFIXES = (
    "gui-",
    "run-",
    "clients-",
    "boundaries-",
    "remote-deadline-",
    "registered-gui-",
)


def checked_path(root: Path, path: Path) -> None:
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError(f"Refusing a linked cleanup path: {path}")
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"Cleanup path escaped the source tree: {path}")


def reported_pids(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"pid", "worker_pid"} and type(child) is int and child > 0:
                yield child
            else:
                yield from reported_pids(child)
    elif isinstance(value, list):
        for child in value:
            yield from reported_pids(child)


def in_use(path: Path, reports: list[dict]) -> bool:
    for report in reports:
        for pid in reported_pids(report):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            except PermissionError:
                pass
            return True  # Reused/inaccessible PIDs conservatively retain evidence.
    proc = Path("/proc")
    if proc.is_dir():
        for process in proc.iterdir():
            if not process.name.isdigit():
                continue
            try:
                cwd = (process / "cwd").resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if cwd.is_relative_to(path):
                return True
    return False


def scratch_paths(root: Path, days: float, now: float | None = None):
    """Only completed successful runs qualify; failures, pinned and unknown runs stay."""
    base = root / "work/engineering"
    checked_path(root, base)
    if not base.exists():
        return [], []
    cutoff = (time.time() if now is None else now) - days * 86400
    selected, retained = [], []
    for path in sorted(base.iterdir()):
        if not path.name.startswith(SCRATCH_PREFIXES) or not path.is_dir():
            continue
        if path.is_symlink() or (path / ".keep").exists():
            retained.append((path, "linked or pinned"))
            continue
        receipts = [path / name for name in SCRATCH_REPORTS if (path / name).is_file()]
        try:
            reports = []
            for receipt in receipts:
                checked_path(root, receipt)
                if receipt.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError("oversized receipt")
                reports.append(json.loads(receipt.read_text(encoding="utf-8")))
            if not reports or any(
                not isinstance(r, dict) or r.get("status") != "PASS" for r in reports
            ):
                retained.append((path, "failure, incomplete or unknown result"))
                continue
            newest = path.stat().st_mtime

            def unreadable(error):
                raise error

            for directory, children, files in os.walk(
                path, followlinks=False, onerror=unreadable
            ):
                for name in children + files:
                    newest = max(newest, (Path(directory) / name).lstat().st_mtime)
            if newest > cutoff:
                retained.append((path, "recent activity"))
            elif in_use(path, reports):
                retained.append((path, "live process"))
            else:
                selected.append(path)
        except (OSError, ValueError, RuntimeError) as error:
            retained.append((path, f"unreadable/invalid receipt: {error}"))
    return selected, retained


def preserve_receipts(root: Path, paths: list[Path]) -> None:
    """Keep successful measurements outside the workspace before removing bulky fixtures."""
    archive = root / "work/cleanup-receipts"
    checked_path(root, archive)
    # Validate the complete archive plan before writing or deleting anything.
    plan = []
    for path in paths:
        checked_path(root, path)
        identity = hashlib.sha256(str(path.relative_to(root)).encode()).hexdigest()[:12]
        for name in SCRATCH_REPORTS:
            receipt = path / name
            if not receipt.is_file():
                continue
            checked_path(root, receipt)
            raw = receipt.read_bytes()
            destination = (
                archive
                / f"{path.name}-{identity}"
                / f"{receipt.stem}-{hashlib.sha256(raw).hexdigest()}.json"
            )
            checked_path(root, destination)
            if destination.exists() and destination.read_bytes() != raw:
                raise ValueError(f"Receipt archive differs: {destination}")
            plan.append((destination, raw))
    for destination, raw in plan:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            with destination.open("xb") as stream:
                stream.write(raw)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--apply", action="store_true", help="remove the previewed cache categories"
    )
    parser.add_argument(
        "--scratch-older-than-days",
        type=float,
        help="also select successful work/engineering runs with no newer activity",
    )
    parser.add_argument(
        "--scratch-only",
        action="store_true",
        help="leave build caches alone; requires --scratch-older-than-days",
    )
    args = parser.parse_args(argv)
    if args.scratch_older_than_days is not None and (
        not math.isfinite(args.scratch_older_than_days)
        or args.scratch_older_than_days < 0
    ):
        parser.error("--scratch-older-than-days must be finite and nonnegative")
    if args.scratch_only and args.scratch_older_than_days is None:
        parser.error("--scratch-only requires --scratch-older-than-days")
    root = args.root.resolve()
    if (
        not (root / "mcp/Cargo.toml").is_file()
        or not (root / "distribution/source-files.txt").is_file()
    ):
        parser.error("--root must be an ADSmcp source tree")
    try:
        paths = [] if args.scratch_only else cache_paths(root)
        scratch, retained = (
            scratch_paths(root, args.scratch_older_than_days)
            if args.scratch_older_than_days is not None
            else ([], [])
        )
        paths += scratch
        total = sum(directory_bytes(path) for path in paths)
        for path in paths:
            print(f"{'REMOVE' if args.apply else 'PREVIEW'} {path.relative_to(root)}")
        for path, reason in retained[:5]:
            print(f"KEEP {path.relative_to(root)}: {reason}")
        if retained:
            print(
                f"{len(retained)} scratch directories retained; {len(scratch)} expired successful runs selected"
            )
        if args.apply:
            if scratch:
                preserve_receipts(root, scratch)
            for path in paths:
                checked_path(root, path)
                shutil.rmtree(path)
        print(
            f"{len(paths)} selected directories; {total:,} bytes {'removed' if args.apply else 'reclaimable'}"
        )
        print(
            "Executables, documentation caches, dependencies, failed/unknown runs and research archives are retained."
        )
        if scratch:
            print(
                "Successful run receipts are preserved under work/cleanup-receipts before removal."
            )
    except (OSError, ValueError) as error:
        parser.exit(1, f"Cleanup failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
