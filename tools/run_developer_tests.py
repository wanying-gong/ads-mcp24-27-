#!/usr/bin/env python3
"""Run developer tests in this interpreter with optional process-local backports.

This does not replace ADS's installed modules or change the SDK/solver environment.
"""

from __future__ import annotations
import argparse
import importlib
import json
from pathlib import Path
import sys


class MissingFeature(RuntimeError):
    pass


def has_fts5(module):
    connection = module.connect(":memory:")
    try:
        connection.execute("CREATE VIRTUAL TABLE probe USING fts5(value)")
        return True
    except module.OperationalError:
        return False
    finally:
        connection.close()


def optional_module(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        if error.name != name:
            raise  # A present but broken package is a failure, not an absent feature.
        raise MissingFeature(f"Missing optional developer package: {name}") from error


def prepare():
    sqlite = importlib.import_module("sqlite3")
    if not has_fts5(sqlite):
        sqlite = optional_module("pysqlite3")
        if not has_fts5(sqlite):
            raise MissingFeature("The optional SQLite build also lacks FTS5")
    try:
        toml = importlib.import_module("tomllib")
    except ModuleNotFoundError as error:
        if error.name != "tomllib":
            raise
        toml = optional_module("tomli")
    # Publish aliases only after both capabilities are proven. These names live
    # in this developer-test process, never in site-packages or a worker profile.
    sys.modules["sqlite3"] = sqlite
    sys.modules["sqlite3.dbapi2"] = getattr(sqlite, "dbapi2", sqlite)
    sys.modules["tomllib"] = toml
    return {
        "python": sys.executable,
        "sqlite": sqlite.__file__,
        "sqlite_version": sqlite.sqlite_version,
        "toml": toml.__file__,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dependencies",
        type=Path,
        help="external packages installed by this interpreter",
    )
    parser.add_argument(
        "--probe", action="store_true", help="check capabilities without running tests"
    )
    parser.add_argument(
        "tests", nargs=argparse.REMAINDER, help="unittest arguments after --"
    )
    args = parser.parse_args(argv)
    if args.dependencies and args.dependencies.is_dir():
        sys.path.insert(0, str(args.dependencies.resolve()))
    try:
        report = prepare()
    except MissingFeature as error:
        print(
            f"SKIPPED: {error}. Use this ADS DE Python with pip --target <build-specific directory> -r tools/developer-dependencies.txt, then pass --dependencies. SDK/transport gates remain separate."
        )
        return 77
    print("Developer runtime: " + json.dumps(report), flush=True)
    if args.probe:
        return 0
    import unittest

    tests = args.tests
    if tests[:1] == ["--"]:
        tests = tests[1:]
    program = unittest.main(
        module=None,
        argv=[sys.argv[0], *(tests or ["discover", "-s", "tests"])],
        exit=False,
    )
    if program.result.testsRun == 0:
        print("FAIL: no developer test ran")
        return 1
    return 0 if program.result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
