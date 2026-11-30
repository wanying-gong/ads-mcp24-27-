#!/usr/bin/env python3
"""Export an explicit source candidate without private research or Git history."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import tempfile

from archive_utils import write_tar

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("distribution/source-files.txt")
FORBIDDEN_PARTS = {
    ".git",
    ".local",
    ".vscode",
    "originals",
    "notes",
    "work",
    "dist",
    "corpus",
    "target",
    "__pycache__",
    "node_modules",
    ".venv",
    "audit",
}
SOURCE_ROOTS = {
    "compat",
    "docs",
    "docs_corpus",
    "engineering",
    "mcp",
    "tests",
    "tools",
    "distribution",
}
ROOT_FILES = {
    ".github/workflows/windows.yml",
    ".gitignore",
    "AGENTS.md",
    "LICENSE",
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES.md",
}
FORBIDDEN_SUFFIXES = {
    ".bin",
    ".db",
    ".sqlite",
    ".so",
    ".pyd",
    ".dll",
    ".exe",
    ".key",
    ".pem",
    ".p12",
    ".pyc",
    ".log",
    ".png",
    ".pdf",
    ".html",
    ".tgz",
    ".gz",
}


PRIVATE_PROFILE = Path("distribution/private-profile.json")
_BLOCK_MARKER = re.compile(
    r"^\s*(?://|#|<!--)\s*ADSMCP_PRIVATE_(BEGIN|END)(?:\s*-->)?\s*$"
)


def private_profile(root: Path) -> dict:
    """Internal policy is deliberately absent from an exported public source tree."""
    path = root / PRIVATE_PROFILE
    if not path.exists():
        return {}
    if path.is_symlink():
        raise ValueError("Private publication policy must not be a symlink")
    value = json.loads(path.read_text(encoding="utf-8"))
    required = {"private_files", "remove_lines", "replace_lines", "required_blocks"}
    if (
        not isinstance(value, dict)
        or not required <= set(value)
        or set(value) - required - {"private_tails"}
    ):
        raise ValueError("Invalid private publication policy")
    names = value["private_files"]
    if not isinstance(names, list) or len(set(names)) != len(names):
        raise ValueError("Invalid private file list")
    for name in names:
        relative = PurePosixPath(name)
        if (
            relative.is_absolute()
            or str(relative) != name
            or ".." in relative.parts
            or any(part in FORBIDDEN_PARTS for part in relative.parts)
            or relative.suffix.lower() in FORBIDDEN_SUFFIXES
            or (relative.parts[0] not in SOURCE_ROOTS and name not in ROOT_FILES)
        ):
            raise ValueError(f"Unsafe private source path: {name}")
        if any(path.is_symlink() for path in (root / name, *(root / name).parents)):
            raise ValueError(f"Private source symlink is not allowed: {name}")
        if not (root / name).is_file():
            raise ValueError(f"Missing private source file: {name}")
    if PRIVATE_PROFILE.as_posix() not in names:
        raise ValueError("The private publication policy must exclude itself")
    return value


def private_path(relative: Path) -> bool:
    """Reject known private entry points even if accidentally added to the public list."""
    return (
        relative.parts[0] == "engineering"
        or relative.parts[:2] == ("docs", "skills")
        or relative.as_posix() == PRIVATE_PROFILE.as_posix()
        or relative.name
        in {
            "workflows.py",
            "workflow_catalog.json",
            "rfpro_worker.py",
            "workflows.rs",
            "rfpro.rs",
            "WORKFLOWS.md",
            "check_workflows.py",
            "check_rfpro.py",
            "check_parameters.py",
            "test_workflows.py",
            "test_rfpro_worker.py",
        }
    )


def public_bytes(root: Path, relative: Path) -> bytes:
    """Drop marked private blocks; mismatched markers and stale policy fail closed."""
    policy = private_profile(root)
    if private_path(relative) or relative.as_posix() in policy.get("private_files", []):
        raise ValueError(f"Private source cannot be exported: {relative}")
    text = (root / relative).read_text(encoding="utf-8")
    visible, inside, blocks = [], False, 0
    tail_closed = False
    private_tail = relative.as_posix() in policy.get("private_tails", [])
    for line in text.splitlines(keepends=True):
        marker = _BLOCK_MARKER.fullmatch(line.rstrip("\r\n"))
        if marker:
            if marker[1] == "BEGIN":
                if inside:
                    raise ValueError(f"Nested private block in {relative}")
                inside = True
                blocks += 1
            else:
                if not inside:
                    raise ValueError(f"Unmatched private end in {relative}")
                inside = False
                tail_closed = True
        elif not inside:
            if private_tail and tail_closed and line.strip():
                raise ValueError(
                    f"Content after the private tail in {relative}; classify it before exporting"
                )
            visible.append(line)
    if inside:
        raise ValueError(f"Unclosed private block in {relative}")
    expected = policy.get("required_blocks", {}).get(relative.as_posix())
    if expected is not None and blocks != expected:
        raise ValueError(
            f"Private marker count changed in {relative}: {blocks} != {expected}"
        )
    text = "".join(visible)
    for line in policy.get("remove_lines", {}).get(relative.as_posix(), []):
        lines = text.splitlines(keepends=True)
        matches = [
            i for i, candidate in enumerate(lines) if candidate.rstrip("\r\n") == line
        ]
        if len(matches) != 1:
            raise ValueError(f"Public line policy is stale in {relative}")
        del lines[matches[0]]
        text = "".join(lines)
    for before, after in policy.get("replace_lines", {}).get(relative.as_posix(), []):
        if text.count(before) != 1:
            raise ValueError(f"Public replacement policy is stale in {relative}")
        text = text.replace(before, after, 1)
    return text.encode("utf-8")


def stage_source(root: Path, stage: Path) -> list[Path]:
    """Materialize the public profile before compilation, hashing or packaging."""
    files = source_files(root)
    stage.mkdir(parents=True, exist_ok=True)
    for relative in files:
        destination = stage / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(public_bytes(root, relative))
        shutil.copymode(root / relative, destination)
    if private_profile(root) and (stage / "mcp/Cargo.toml").is_file():
        subprocess.run(
            ["cargo", "fmt", "--all", "--manifest-path", str(stage / "mcp/Cargo.toml")],
            check=True,
        )
    checksums = [
        f"{hashlib.sha256((stage / relative).read_bytes()).hexdigest()}  {relative.as_posix()}"
        for relative in files
    ]
    (stage / "SOURCE_SHA256SUMS.txt").write_text(
        "\n".join(checksums) + "\n", encoding="utf-8"
    )
    return files


def source_files(root: Path, manifest: Path = MANIFEST) -> list[Path]:
    """Validate each selected file; ignore rules alone are not a release boundary."""
    entries = []
    seen = set()
    for number, line in enumerate((root / manifest).read_text().splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        relative = PurePosixPath(line)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or str(relative) != line
            or "\\" in line
            or any(part in FORBIDDEN_PARTS for part in relative.parts)
        ):
            raise ValueError(f"Invalid source path on line {number}: {line}")
        if line not in ROOT_FILES and relative.parts[0] not in SOURCE_ROOTS:
            raise ValueError(f"Unapproved source root: {line}")
        if relative.suffix.lower() in FORBIDDEN_SUFFIXES or ".so." in relative.name:
            raise ValueError(
                f"Generated, binary or credential file is not source: {line}"
            )
        if line in seen:
            raise ValueError(f"Duplicate source entry: {line}")
        seen.add(line)
        path = root / relative
        if any(parent.is_symlink() for parent in (path, *path.parents)):
            raise ValueError(f"Source symlink is not allowed: {line}")
        if not path.is_file():
            raise ValueError(f"Missing source file: {line}")
        raw = public_bytes(root, Path(line))
        if b"\x00" in raw:
            raise ValueError(f"Non-text source entry: {line}")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Source must be UTF-8: {line}") from exc
        entries.append(Path(line))
    if not entries:
        raise ValueError("Empty source manifest")
    for required in (
        MANIFEST,
        Path("LICENSE"),
        Path("README.md"),
        Path("docs/DISTRIBUTION.md"),
    ):
        if required not in entries:
            raise ValueError(f"Source manifest must include {required}")
    return entries


def export(root: Path, output: Path) -> Path:
    files = source_files(root)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="source-export-", dir=output.parent
    ) as temporary:
        stage = Path(temporary) / "adsmcp-source"
        stage_source(root, stage)
        archive = Path(temporary) / "candidate.tar.gz"
        write_tar(stage, archive, stage.name)
        # Inspect the actual archive, not just the input list.
        with tarfile.open(archive) as tar:
            members = {member.name for member in tar.getmembers() if member.isfile()}
            expected = {f"adsmcp-source/{path.as_posix()}" for path in files}
            expected.add("adsmcp-source/SOURCE_SHA256SUMS.txt")
            if members != expected or any(
                member.issym() or member.islnk() for member in tar.getmembers()
            ):
                raise ValueError(
                    "Source archive members differ from the explicit manifest"
                )
        archive.replace(output)
    return output


def check_git_scope(root: Path, files: list[Path]) -> None:
    """Ignore rules do not excuse generated files that were force-added to Git."""
    if not (root / ".git").exists():
        return  # A standalone source archive has no Git metadata of its own.
    tracked = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"])
    names = {name.decode("utf-8") for name in tracked.split(b"\x00") if name}
    unexpected = sorted(
        names
        - {path.as_posix() for path in files}
        - set(private_profile(root).get("private_files", []))
    )
    if unexpected:
        raise ValueError(
            "Git tracks files outside the source manifest: " + ", ".join(unexpected)
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="validate the explicit file list without exporting",
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / "dist/adsmcp-source-candidate.tar.gz"
    )
    args = parser.parse_args()
    try:
        files = source_files(ROOT)
        check_git_scope(ROOT, files)
        if args.check_only:
            print(
                f"PASS: {len(files)} source files match distribution rules and Git scope"
            )
        else:
            output = export(ROOT, args.output.resolve())
            print(f"Source candidate: {output}")
            print(f"SHA256: {hashlib.sha256(output.read_bytes()).hexdigest()}")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Source export failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
