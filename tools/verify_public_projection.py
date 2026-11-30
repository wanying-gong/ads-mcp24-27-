#!/usr/bin/env python3
"""Compile, test and check documentation in an isolated public source projection."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from export_source import ROOT, stage_source


def check_step(command, directory: Path, environment: dict, log: Path):
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(
            command,
            cwd=directory,
            env=environment,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
    if result.returncode:
        raise RuntimeError(f"{log.stem} failed ({result.returncode}); inspect {log}")
    return log.read_text(encoding="utf-8")


def verify(root: Path, report: Path, target: Path) -> dict:
    report.parent.mkdir(parents=True, exist_ok=True)
    logs = report.parent / (report.stem + "-logs")
    logs.mkdir(exist_ok=True)
    environment = dict(os.environ)
    # A public checkout must not accidentally import the private repository or its
    # prepared dependencies. The optional transport test discloses a missing RPyC.
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["CARGO_TARGET_DIR"] = str(target.resolve())
    with tempfile.TemporaryDirectory(prefix="adsmcp-public-projection-") as temporary:
        public = Path(temporary) / "source"
        files = stage_source(root, public)
        check_step(
            ["cargo", "check", "--offline", "--locked", "--workspace", "--all-targets"],
            public / "mcp",
            environment,
            logs / "cargo-check.log",
        )
        rust = check_step(
            ["cargo", "test", "--offline", "--locked", "--workspace"],
            public / "mcp",
            environment,
            logs / "cargo-test.log",
        )
        python = check_step(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
            public,
            environment,
            logs / "python.log",
        )
        check_step(
            [sys.executable, "tools/verify_docs_links.py"],
            public,
            environment,
            logs / "docs.log",
        )
        tests = re.search(r"Ran (\d+) tests?", python)
        rust_count = sum(map(int, re.findall(r"test result: ok\. (\d+) passed", rust)))
        if not tests or int(tests[1]) == 0 or rust_count == 0:
            raise RuntimeError("Projection checks executed no measurable tests")
        result = {
            "status": "PASS",
            "public_files": len(files),
            "rust_tests": rust_count,
            "python_tests": int(tests[1]),
            "python_summary": next(
                (line for line in python.splitlines() if line.startswith("OK")), ""
            ),
            "logs": str(logs.resolve()),
        }
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--report", type=Path, default=ROOT / "work/validation/public-projection.json"
    )
    parser.add_argument(
        "--target-dir", type=Path, default=ROOT / "work/public-cargo-target"
    )
    args = parser.parse_args(argv)
    try:
        result = verify(args.root.resolve(), args.report.resolve(), args.target_dir)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        result = {"status": "FAIL", "error": str(error)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
