"""Negative controls for format evidence; fixtures contain no vendor documentation."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from verify_search_formats import check_hits, has_format, queries


class FormatEvidenceTests(unittest.TestCase):
    def test_token_boundaries_and_camel_case(self):
        self.assertFalse(has_format("prefixcsvsuffix csvish", "csv"))
        self.assertTrue(has_format("readCSVFile", "csv"))
        self.assertTrue(has_format("HDF5 file", "hdf5"))

    def test_missing_format_requires_empty_results(self):
        self.assertEqual(check_hits([], {("x", "api/x"): "unrelated"}, "csv"), 0)
        with self.assertRaises(AssertionError):
            check_hits(
                [{"name": "x", "path": "docs:api/x"}],
                {("x", "api/x"): "unrelated"},
                "csv",
            )

    def test_available_format_must_be_found(self):
        with self.assertRaises(AssertionError):
            check_hits([], {("x", "api/x"): "reads CSV"}, "csv")

    def test_every_hit_needs_matching_identity_and_evidence(self):
        docs = {("x", "api/x"): "reads CSV", ("y", "api/y"): "unrelated"}
        for hit in (
            {"name": "x", "path": "docs:api/wrong"},
            {"name": "y", "path": "docs:api/y"},
        ):
            with self.subTest(hit=hit), self.assertRaises(AssertionError):
                check_hits([hit], docs, "csv")
        self.assertEqual(
            check_hits([{"name": "x", "path": "docs:api/x"}], docs, "csv"), 1
        )

    def test_fixture_cannot_be_empty_or_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "queries.json"
            for rows in ([], [{"query": "csv", "format": "csv"}] * 2):
                path.write_text(json.dumps({"queries": rows}))
                with self.assertRaises(ValueError):
                    queries(path)
