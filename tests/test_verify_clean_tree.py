"""Test detection of generated files outside allowed directories."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import verify_clean_tree as vct  # noqa: E402


def _unlock(root: pathlib.Path) -> None:
    for dirpath, dirnames, _ in os.walk(root):
        for d in dirnames:
            try:
                os.chmod(pathlib.Path(dirpath) / d, 0o755)
            except OSError:
                pass


def tree(files=(), dirs=()) -> pathlib.Path:
    """Materialise a throwaway repository-shaped tree; returns its root."""
    root = pathlib.Path(tempfile.mkdtemp(prefix="ads-cleantree-"))
    (root / ".git").mkdir()
    for f in files:
        p = root / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("dropping\n", encoding="utf-8")
    for d in dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text("clean project\n", encoding="utf-8")
    return root


def fails_for(**kwargs) -> list[str]:
    root = tree(**kwargs)
    try:
        fails, _warns, _allowed = vct.check(root)
        return fails
    finally:
        _unlock(root)


def exit_code_for(argv_extra=(), **kwargs) -> tuple[int, str]:
    root = tree(**kwargs)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = vct.main(["--root", str(root), *argv_extra])
    finally:
        _unlock(root)
    return rc, buf.getvalue()


class SubdirectoriesAreNotBlind(unittest.TestCase):
    """Every case here was GREEN before the fix, because only the repository root was scanned."""

    def test_cds_lib_in_a_subdirectory(self):
        self.assertTrue(any("cds.lib" in f for f in fails_for(files=["docs/sim/cds.lib"])),
                        "a cds.lib in a subdirectory must be fatal")

    def test_ads_cfg_two_levels_down(self):
        self.assertTrue(any("ads.cfg" in f for f in fails_for(files=["compat/addon/ads.cfg"])),
                        "ads.cfg below the root must be fatal")

    def test_workspace_directory_below_the_root(self):
        self.assertTrue(any("*_wrk" in f for f in fails_for(dirs=["mcp/crates/sweep_wrk"])),
                        "an ADS workspace below the root must be fatal")

    def test_dataset_directory_under_the_scratch_tree(self):
        # `work/` used to be in SKIP_DIRS, which made every `*.ds_dir` under it invisible.
        self.assertTrue(any("*.ds_dir" in f for f in fails_for(dirs=["work/run1/foo.ds_dir"])),
                        "a dataset directory under work/ must be fatal — that is exactly where "
                        "runs are started from")

    def test_aedb_under_a_dot_directory(self):
        self.assertTrue(any("*.aedb" in f for f in fails_for(dirs=[".cache/proj.aedb"])),
                        "dot-directories are no longer exempt from the ADS-residue rules")

    def test_hpeesofsim_cfg_in_a_subdirectory(self):
        self.assertTrue(any("hpeesofsim.cfg" in f
                            for f in fails_for(files=["tools/x/hpeesofsim.cfg"])))

    def test_originals_and_corpus_are_no_longer_exempt(self):
        # Both used to be pruned wholesale; neither is a place a run should leave droppings.
        self.assertTrue(any("de_sim.cfg" in f for f in fails_for(files=["corpus/650.shp/de_sim.cfg"])))
        self.assertTrue(any("*_wrk" in f for f in fails_for(dirs=["originals/sweep_wrk"])))

    def test_root_droppings_are_still_caught(self):
        self.assertTrue(any("de_sim.cfg" in f for f in fails_for(files=["de_sim.cfg"])),
                        "the original root check must not have regressed")


class PruningIsLimitedToBuildArtifacts(unittest.TestCase):
    def test_scratch_and_source_trees_are_not_pruned(self):
        # The bug was SKIP_DIRS containing scratch trees. If one creeps back in, the subdirectory
        # tests above would silently stop covering anything.
        for name in ("work", "corpus", "originals", "dist", "docs", "compat", "notes", "mcp"):
            self.assertNotIn(name, vct.BUILD_PRUNE, f"{name}/ must be scanned, not pruned")

    def test_only_build_and_vcs_trees_are_pruned(self):
        for name in ("__pycache__", "target", "node_modules", ".git"):
            self.assertIn(name, vct.BUILD_PRUNE, f"{name} should stay pruned for speed")

    def test_pruning_one_tree_does_not_blind_its_siblings(self):
        fails = fails_for(dirs=["mcp/target", "mcp/crates/sweep_wrk"])
        self.assertTrue(any("sweep_wrk" in f for f in fails),
                        f"a pruned neighbour must not hide a workspace: {fails}")


class CleanTreesPass(unittest.TestCase):
    def test_clean_tree_is_green(self):
        rc, out = exit_code_for(files=["docs/guide.md", "tools/thing.py"], dirs=["notes/evidence"])
        self.assertEqual(0, rc, out)
        self.assertIn("PASS", out)

    def test_byte_compiled_leftovers_are_warnings_only(self):
        root = tree(files=["tools/x.pyc"])
        (root / "tools" / "__pycache__").mkdir(exist_ok=True)
        try:
            fails, warns, _ = vct.check(root)
        finally:
            _unlock(root)
        self.assertEqual([], fails, "pycache/pyc must never fail the matrix")
        self.assertTrue(warns, "but they should still be reported as warnings")


class BlindnessIsAFailure(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, "chmod 000 does not restrict root")
    def test_unreadable_directory_fails_the_run(self):
        root = tree(dirs=["evidence/locked"])
        victim = root / "evidence" / "locked"
        victim.chmod(0)
        try:
            fails, _, _ = vct.check(root)
        finally:
            victim.chmod(0o755)
        self.assertTrue(any("could not be read" in f for f in fails),
                        f"not being able to look is not the same as looking: {fails}")

    def test_main_exits_nonzero_on_nested_droppings(self):
        rc, out = exit_code_for(files=["deep/nested/cds.lib"])
        self.assertEqual(1, rc, out)
        self.assertIn("FAIL", out)

    def test_non_repository_root_is_a_hard_error(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="ads-not-a-repo-"))
        with contextlib.redirect_stderr(io.StringIO()):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = vct.main(["--root", str(root)])
        self.assertEqual(2, rc, "a missing .git is a usage error, distinct from contamination")


class ExemptionsAreLoud(unittest.TestCase):
    def test_allow_dirty_is_printed_and_counted(self):
        root = tree(dirs=["work/x.ds_dir"])
        try:
            fails, _warns, allowed = vct.check(root, allow_dirty=("work/*",))
        finally:
            _unlock(root)
        self.assertEqual([], fails, f"the explicit exemption should apply: {fails}")
        self.assertEqual(1, len(allowed), allowed)
        self.assertIn("--allow-dirty", allowed[0])

    def test_no_exemption_means_no_exemption(self):
        fails, _warns, allowed = vct.check(tree(files=["docs/cds.lib"]))
        self.assertTrue(fails, "an unexempted dropping must be fatal")
        self.assertEqual([], allowed)

    def test_main_prints_the_exemption_rather_than_hiding_it(self):
        rc, out = exit_code_for(["--allow-dirty", "work/*"], dirs=["work/x.ds_dir"])
        self.assertEqual(0, rc, out)
        self.assertIn("ALLOWED-DIRTY", out)

    def test_console_limit_keeps_full_failure_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = pathlib.Path(temporary) / "report.json"
            rc, out = exit_code_for(["--max-details", "1", "--report", str(report)], files=[f"case{n}/cds.lib" for n in range(5)])
            self.assertEqual(rc, 1)
            self.assertIn("4 details omitted", out)
            self.assertEqual(len(json.loads(report.read_text())["failures"]), 5)

    def test_fixture_exemption_does_not_hide_source_contamination(self):
        rc, out = exit_code_for(["--allow-dirty", "work/parameters/run-*"], files=["work/parameters/run-1/cds.lib", "compat/cds.lib"])
        self.assertEqual(rc, 1)
        self.assertIn("compat/cds.lib", out)


if __name__ == "__main__":
    unittest.main()
