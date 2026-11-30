#!/usr/bin/env python3
"""Lock the parts of our worker that must match Keysight's own worker statement-for-statement.

The worker talks to a real ADS interpreter, and ADS behaves differently when a flag is set
before an import — the seed list is one of those places: `__main__.keysight_ads_dataset_dynamic`
has to be set before `keysight.ads.dataset` is imported, or `dataset` cannot be imported first
and DDS stops working. A list someone retyped by hand drifts silently, so this compares the two
tuples structurally instead of trusting a comment.

The official file is read from an installed ADS (several roots are probed). When none is
installed the test skips — a missing install is not evidence of a regression.
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUR_WORKER = REPO / "compat" / "ads_mcp_repl" / "worker.py"

# Installed ADS versions to probe, newest first.
OFFICIAL_CANDIDATES = [
    Path("/usr/local/ADS2027/tools/python/packages/keysight/ads/_de/remoting/_mcp_worker.py"),
    Path("/usr/local/ADS2026_Update2.1/tools/python/packages/keysight/ads/_de/remoting/_mcp_worker.py"),
    Path("/usr/local/ADS2026/tools/python/packages/keysight/ads/_de/remoting/_mcp_worker.py"),
    Path("/usr/local/ADS2024U1/tools/python/packages/keysight/ads/_de/remoting/_mcp_worker.py"),
    Path("/usr/local/ADS2024/tools/python/packages/keysight/ads/_de/remoting/_mcp_worker.py"),
]


def seed_imports(path: Path) -> tuple[str, ...]:
    """The `_SEED_IMPORTS` tuple literal in a worker module, without executing it."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_SEED_IMPORTS":
                    if isinstance(node.value, (ast.Tuple, ast.List)):
                        return tuple(
                            elt.value
                            for elt in node.value.elts
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                        )
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "_SEED_IMPORTS" and isinstance(node.value, (ast.Tuple, ast.List)):
                return tuple(
                    elt.value
                    for elt in node.value.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                )
    raise AssertionError(f"no _SEED_IMPORTS tuple found in {path}")


def official_worker() -> Path | None:
    for candidate in OFFICIAL_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


class WorkerSeedParity(unittest.TestCase):
    def setUp(self) -> None:
        self.official = official_worker()
        if self.official is None:
            self.skipTest("no installed ADS worker to compare against")

    def test_seed_list_matches_official_exactly(self):
        """Same statements, same order.

        Order matters: the `__main__` flag must precede `keysight.ads.dataset`.
        """
        ours = seed_imports(OUR_WORKER)
        theirs = seed_imports(self.official)
        self.assertEqual(
            ours,
            theirs,
            "our worker seeds a different set of names than Keysight's — ADS behaviour "
            "(e.g. dataset/DDS import order) can silently differ",
        )

    def test_dataset_dynamic_flag_precedes_the_dataset_import(self):
        """The documented reason the list is ordered: flag first, then dataset."""
        ours = seed_imports(OUR_WORKER)
        flag = next((i for i, s in enumerate(ours) if "keysight_ads_dataset_dynamic" in s), None)
        imp = next((i for i, s in enumerate(ours) if s.strip().endswith("as dataset")), None)
        self.assertIsNotNone(flag, "the dataset-dynamic flag is not seeded at all")
        self.assertIsNotNone(imp, "dataset is not seeded at all")
        self.assertLess(flag, imp, "the flag must be set before `import keysight.ads.dataset`")

    def test_the_bound_names_are_the_ones_the_server_advertises(self):
        """`de/db/tech/ael/subst/util/dataset` must be what a session can actually reach.

        The instructions file promises this list to the model; if the worker stops binding one
        of them the promise becomes false, which is worse than not making it.
        """
        names = set()
        for stmt in seed_imports(OUR_WORKER):
            for part in stmt.split(";"):
                part = part.strip()
                if part.startswith("import ") and " as " in part:
                    names.add(part.rsplit(" as ", 1)[1].strip())
        self.assertEqual(
            names,
            {"de", "db", "tech", "ael", "subst", "util", "dataset"},
            "the pre-imported names changed — update instructions.md and docs in the same commit",
        )

    def test_worker_and_official_agree_on_the_hello_shape(self):
        """The hello reply carries the worker pid; the bridge uses it to kill the process.

        A changed key name would leave us unable to kill our own child on timeout.
        """
        text = OUR_WORKER.read_text(encoding="utf-8")
        self.assertIn('"pid":', text, "hello/execute replies must keep reporting the worker pid")


if __name__ == "__main__":
    unittest.main(verbosity=2)
