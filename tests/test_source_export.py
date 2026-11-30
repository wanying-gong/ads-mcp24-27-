"""The source candidate must not absorb private material or follow filesystem links."""

import hashlib
import json
from pathlib import Path
import sys
import subprocess
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import export_source as source
from capture_tools_list import structural_contract
import verify_docs_links as links
from native_corpus_spec import coverage_contract


class SourceBoundary(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.entries = [
            str(source.MANIFEST),
            "LICENSE",
            "README.md",
            "docs/DISTRIBUTION.md",
        ]
        for name in self.entries:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Own project content\n")
        self.write_manifest()

    def write_manifest(self, *extra):
        (self.root / source.MANIFEST).write_text(
            "\n".join(self.entries + list(extra)) + "\n"
        )

    def test_archive_contains_only_manifest_and_checksums(self):
        (self.root / "unlisted-secret.txt").write_text("do not export")
        output = source.export(self.root, self.root / "dist/source.tar.gz")
        with tarfile.open(output) as tar:
            files = {item.name for item in tar.getmembers() if item.isfile()}
            expected = {f"adsmcp-source/{name}" for name in self.entries}
            self.assertEqual(files, expected | {"adsmcp-source/SOURCE_SHA256SUMS.txt"})
            for line in (
                tar.extractfile("adsmcp-source/SOURCE_SHA256SUMS.txt")
                .read()
                .decode()
                .splitlines()
            ):
                digest, name = line.split("  ", 1)
                self.assertEqual(
                    digest,
                    hashlib.sha256(
                        tar.extractfile(f"adsmcp-source/{name}").read()
                    ).hexdigest(),
                )

    def profile(self, **changes):
        policy = {
            "private_files": [str(source.PRIVATE_PROFILE)],
            "remove_lines": {},
            "replace_lines": {},
            "required_blocks": {},
        }
        policy.update(changes)
        path = self.root / source.PRIVATE_PROFILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(policy))

    def test_private_blocks_and_internal_policy_do_not_enter_archive(self):
        begin = "# " + "ADSMCP_PRIVATE_" + "BEGIN\n"
        end = "# " + "ADSMCP_PRIVATE_" + "END\n"
        (self.root / "README.md").write_text(
            "public before\n" + begin + "private-only-value\n" + end + "public after\n"
        )
        self.profile(required_blocks={"README.md": 1})
        output = source.export(self.root, self.root / "dist/source.tar.gz")
        with tarfile.open(output) as tar:
            body = tar.extractfile("adsmcp-source/README.md").read()
            self.assertEqual(body, b"public before\npublic after\n")
            self.assertNotIn(
                "adsmcp-source/" + str(source.PRIVATE_PROFILE), tar.getnames()
            )

    def test_lost_and_unbalanced_private_markers_fail_closed(self):
        self.profile(required_blocks={"README.md": 1})
        with self.assertRaisesRegex(ValueError, "marker count"):
            source.public_bytes(self.root, Path("README.md"))
        (self.root / "README.md").write_text(
            "# " + "ADSMCP_PRIVATE_" + "BEGIN\nprivate\n"
        )
        with self.assertRaisesRegex(ValueError, "Unclosed"):
            source.public_bytes(self.root, Path("README.md"))

    def test_private_implementation_cannot_be_added_to_public_manifest(self):
        path = self.root / "compat/ads_mcp_repl/workflows.py"
        path.parent.mkdir(parents=True)
        path.write_text("private implementation\n")
        self.write_manifest(str(path.relative_to(self.root)))
        with self.assertRaisesRegex(ValueError, "Private source"):
            source.source_files(self.root)

    def test_append_after_a_private_report_tail_requires_classification(self):
        begin = "# " + "ADSMCP_PRIVATE_" + "BEGIN\n"
        end = "# " + "ADSMCP_PRIVATE_" + "END\n"
        (self.root / "README.md").write_text(
            "public\n" + begin + "private report\n" + end + "new unclassified report\n"
        )
        self.profile(required_blocks={"README.md": 1}, private_tails=["README.md"])
        with self.assertRaisesRegex(ValueError, "private tail"):
            source.public_bytes(self.root, Path("README.md"))

    def test_private_policy_cannot_excuse_tracked_build_cache(self):
        self.profile(private_files=[str(source.PRIVATE_PROFILE), "work/cache.bin"])
        with self.assertRaisesRegex(ValueError, "Unsafe private"):
            source.private_profile(self.root)

    def test_private_parent_and_traversal_are_rejected(self):
        for name in (
            ".git/config",
            "notes/report.md",
            "docs/audit/report.json",
            "mcp/target/generated.rs",
            "../outside.py",
            "/tmp/outside.py",
            "tools/../secret.py",
            "tools/key.pem",
        ):
            with self.subTest(name=name):
                self.write_manifest(name)
                with self.assertRaises(ValueError):
                    source.source_files(self.root)

    def test_linked_file_and_linked_directory_are_rejected(self):
        target = self.root / "README.md"
        linked = self.root / "tools"
        linked.mkdir()
        (linked / "linked.py").symlink_to(target)
        self.write_manifest("tools/linked.py")
        with self.assertRaisesRegex(ValueError, "symlink"):
            source.source_files(self.root)
        (linked / "linked.py").unlink()
        linked.rmdir()
        linked.symlink_to(self.root / "docs", target_is_directory=True)
        self.write_manifest("tools/DISTRIBUTION.md")
        with self.assertRaisesRegex(ValueError, "symlink"):
            source.source_files(self.root)

    def test_missing_and_duplicate_entries_fail(self):
        for name in ("tools/missing.py", "README.md"):
            self.write_manifest(name)
            with self.assertRaises(ValueError):
                source.source_files(self.root)

    def test_force_added_build_outputs_fail_the_git_scope_check(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", *self.entries], check=True)
        files = source.source_files(self.root)
        source.check_git_scope(self.root, files)
        output = self.root / "work/large-build.bin"
        output.parent.mkdir()
        output.write_bytes(b"build output")
        (self.root / ".gitignore").write_text("/work/\n")
        subprocess.run(
            ["git", "-C", str(self.root), "add", "-f", "work/large-build.bin"],
            check=True,
        )
        with self.assertRaisesRegex(ValueError, "outside the source manifest"):
            source.check_git_scope(self.root, files)


    def test_markdown_links_are_relative_and_code_examples_are_ignored(self):
        doc = self.root / "docs/DISTRIBUTION.md"
        doc.write_text(
            "[license](../LICENSE)\n[bad](missing.md)\n```\n[example](not-real.md)\n```\n"
        )
        old_root = links.ROOT
        try:
            links.ROOT = self.root
            problems = []
            links.check_markdown_links([doc], problems)
        finally:
            links.ROOT = old_root
        self.assertEqual(1, len(problems))
        self.assertIn("missing.md", problems[0])

    def test_structural_reference_discards_nested_prose(self):
        raw = {
            "tools": [
                {
                    "name": "test",
                    "description": "upstream text",
                    "inputSchema": {
                        "properties": {
                            "code": {"type": "string", "description": "more text"}
                        }
                    },
                }
            ]
        }
        observed = structural_contract(raw)
        tool = observed["tools"][0]
        self.assertNotIn("description", tool)
        self.assertEqual({"type": "string"}, tool["inputSchema"]["properties"]["code"])
        spec = coverage_contract(
            {
                "ads_version": "test",
                "index": {"kind": "index", "title": "discard"},
                "pages": {
                    "api/example": {
                        "kind": "member",
                        "apis": ["unused"],
                        "content": "discard",
                    }
                },
            }
        )
        self.assertEqual({"kind": "member"}, spec["pages"]["api/example"])
        self.assertEqual({"kind": "index"}, spec["index"])


if __name__ == "__main__":
    unittest.main()
