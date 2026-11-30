#!/usr/bin/env python3
"""Build a standalone MCP bundle without installed ADS materials or research files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from archive_utils import write_tar, write_zip
from export_source import PRIVATE_PROFILE, private_path, stage_source

ROOT = Path(__file__).resolve().parents[1]


def copy_tree(source: Path, destination: Path) -> None:
    shutil.copytree(
        source, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )


def license_inputs(package: dict, root: Path) -> list[Path]:
    """Find crate notices case-insensitively, or use an explicitly reviewed override."""
    source = Path(package["manifest_path"]).parent
    prefixes = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "UNLICENSE")
    files = {
        path
        for path in source.iterdir()
        if path.is_file() and path.name.upper().startswith(prefixes)
    }
    if package.get("license_file"):
        declared = source / package["license_file"]
        if not declared.is_file():
            raise RuntimeError(f"Declared licence file does not exist: {declared}")
        files.add(declared)
    name = f"{package['name']}-{package['version']}"
    if not any(
        path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "UNLICENSE"))
        for path in files
    ):
        overrides = json.loads(
            (root / "distribution/license-overrides.json").read_text(encoding="utf-8")
        )
        record = overrides.get(name)
        if not record or record["license"] != package.get("license"):
            raise RuntimeError(
                f"No reviewed licence text for {name}; package creation stopped"
            )
        path = root / record["file"]
        if (
            not path.resolve().is_relative_to(
                (root / "distribution/licenses").resolve()
            )
            or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]
        ):
            raise RuntimeError(f"Licence override integrity check failed for {name}")
        files.add(path)
    return sorted(files)


def dependency_notices(stage: Path) -> None:
    metadata = subprocess.check_output(
        ["cargo", "metadata", "--offline", "--format-version", "1"], cwd=ROOT / "mcp"
    )
    entries = []
    for package in json.loads(metadata)["packages"]:
        if package["source"] is None:
            continue
        name = f"{package['name']}-{package['version']}"
        if not package.get("license"):
            raise RuntimeError(f"No licence expression declared for {name}")
        entries.append(f"{name}: {package['license']}")
        for path in license_inputs(package, ROOT):
            destination = stage / "licenses" / name / path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
    (stage / "THIRD_PARTY_NOTICES.txt").write_text(
        "Cargo dependency inventory (includes target-specific dependencies). "
        "Full licence texts and available notices are under licenses/.\n\n"
        + "\n".join(sorted(entries))
        + "\n",
        encoding="utf-8",
    )


def python_dependencies(source: Path, stage: Path) -> None:
    """Copy only the two pinned public packages, never an ADS site-packages tree."""
    packages = (("rpyc", "6.0.2"), ("plumbum", "1.9.0"))
    for name, version in packages:
        metadata = source / f"{name}-{version}.dist-info"
        if (
            not (source / name / "__init__.py").is_file()
            or not (metadata / "licenses/LICENSE").is_file()
        ):
            raise RuntimeError(
                f"Missing public dependency {name} {version} and licence in {source}. "
                "Prepare tools/dependencies.txt into work/runtime-dependencies first."
            )
        copy_tree(source / name, stage / "dependencies" / name)
        copy_tree(metadata, stage / "dependencies" / metadata.name)
    with (stage / "THIRD_PARTY_NOTICES.txt").open("a") as notices:
        notices.write(
            "\nPure-Python transport dependencies (original licences included in dependencies/):\n"
            "rpyc 6.0.2; plumbum 1.9.0\n"
        )


def verify(root: Path, *, execute: bool = True) -> None:
    executable = (
        "ads-mcp-classic.exe"
        if (root / "bin/ads-mcp-classic.exe").is_file()
        else "ads-mcp-classic"
    )
    required = [
        "LICENSE",
        f"bin/{executable}",
        "compat/ads_mcp_repl/worker.py",
        "compat/ads_mcp_repl/secure_files.py",
        "compat/addon/ads_mcp_bridge/__init__.py",
        "compat/ads_mcp_repl/runtime_info.py",
        "tools/install_addon.py",
        "tools/build_docs_corpus.py",
        "tools/setup_runtime.py",
        "tools/client_config.py",
        "docs/CLIENTS.md",
        "docs/OFFICIAL_COMPARISON.md",
        "docs/SEARCH.md",
        "docs/DISTRIBUTION.md",
        "INSTALL.txt",
        "dependencies/rpyc/__init__.py",
        "dependencies/plumbum/__init__.py",
        "SHA256SUMS.txt",
        "THIRD_PARTY_NOTICES.txt",
    ]
    for relative in required:
        if not (root / relative).is_file():
            raise RuntimeError(f"Missing package member: {relative}")
    for path in root.rglob("*"):
        if path.is_symlink() or any(
            part
            in {
                ".git",
                ".local",
                "originals",
                "notes",
                "internal-notes",
                "corpus",
                "__pycache__",
            }
            for part in path.relative_to(root).parts
        ):
            raise RuntimeError(f"Forbidden package member: {path.relative_to(root)}")
        if private_path(path.relative_to(root)):
            raise RuntimeError(
                f"Private engineering member in public package: {path.relative_to(root)}"
            )
        if path.is_file() and (path.name.endswith(".so") or ".so." in path.name):
            raise RuntimeError(f"ADS/shared libraries must not be bundled: {path.name}")
    for line in (root / "SHA256SUMS.txt").read_text().splitlines():
        digest, relative = line.split("  ", 1)
        if hashlib.sha256((root / relative).read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"Package checksum mismatch: {relative}")
    inventory = (root / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    for line in inventory.splitlines():
        if ": " not in line or line.startswith("Pure-Python"):
            continue
        dependency = line.split(": ", 1)[0]
        if not any(
            path.is_file() for path in (root / "licenses" / dependency).glob("*")
        ):
            raise RuntimeError(f"Missing packaged licence text for {dependency}")
    binary_bytes = (root / "bin" / executable).read_bytes()
    if (
        b"list_workflows" in binary_bytes
        or b"__ADSMCP_WORKFLOW_RESULT__" in binary_bytes
    ):
        raise RuntimeError(
            "Public package binary contains private engineering entry points"
        )
    # Exercise the extracted layout rather than only checking that files exist.
    if execute:
        help_text = subprocess.check_output([str(root / "bin" / executable), "--help"])
        if b"--workflows" in help_text:
            raise RuntimeError("Public package advertises a private extension")
    elif (root / "bin" / executable).read_bytes()[:2] != b"MZ":
        raise RuntimeError("Cross-built Windows executable has no PE header")
    code = (
        "import importlib.util,sys,pathlib; p=pathlib.Path(sys.argv[1]); "
        "s=importlib.util.spec_from_file_location('boot',p/'compat/addon/ads_mcp_bridge/_bootstrap.py'); "
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
        "assert pathlib.Path(m._COMPAT_DIR)==p/'compat/ads_mcp_repl'"
    )
    subprocess.run([sys.executable, "-c", code, str(root)], check=True, cwd=root)


def build(binary: Path, args) -> Path:
    windows = binary.suffix == ".exe"
    name = "ads_mcp_bridge-windows-x86_64" if windows else "ads_mcp_bridge-standalone"
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="package-", dir=output) as temporary:
        stage = Path(temporary) / name
        (stage / "bin").mkdir(parents=True)
        shutil.copy2(binary, stage / "bin" / binary.name)
        copy_tree(ROOT / "compat/ads_mcp_repl", stage / "compat/ads_mcp_repl")
        copy_tree(
            ROOT / "compat/addon/ads_mcp_bridge", stage / "compat/addon/ads_mcp_bridge"
        )
        copy_tree(ROOT / "docs_corpus/guides", stage / "docs_corpus/guides")
        (stage / "tools").mkdir()
        for script in (
            "install_addon.py",
            "build_docs_corpus.py",
            "setup_runtime.py",
            "client_config.py",
            "file_lock.py",
            "discover_ads.py",
        ):
            shutil.copy2(ROOT / "tools" / script, stage / "tools" / script)
        (stage / "docs").mkdir()
        for document in (
            "LICENSE",
            "docs/INSTALLATION.md",
            "docs/CLIENTS.md",
            "docs/RUNTIME_COMPATIBILITY.md",
            "docs/COMPATIBILITY_CONTRACT.md",
            "docs/OFFICIAL_COMPARISON.md",
            "docs/SEARCH.md",
            "docs/DISTRIBUTION.md",
            "docs/VALIDATION.md",
            "docs/WINDOWS.md",
            "SECURITY.md",
            "THIRD_PARTY_NOTICES.md",
        ):
            source = ROOT / document
            if source.is_file():
                shutil.copy2(source, stage / document)
        (stage / "README.md").write_text(
            "# ADSmcp standalone\n\n"
            "Start with [installation](docs/INSTALLATION.md) and "
            "[agent configuration](docs/CLIENTS.md).\n\n"
            "The worker uses the selected ADS installation's own Python. "
            "Run setup with a Python that enables SQLite FTS5. "
            "ADS documentation is prepared locally and is not bundled.\n\n"
            "See [source and license scope](docs/DISTRIBUTION.md), "
            "[security](SECURITY.md) and [dependency notices](THIRD_PARTY_NOTICES.md).\n"
        )
        dependency_notices(stage)
        python_dependencies(args.dependencies, stage)
        (stage / "INSTALL.txt").write_text(
            "ADSmcp standalone bundle\n\n"
            "Run from the extracted directory. An ADS installation remains required for ADS operations.\n"
            "Prepare ADS Python, local documentation, addon registration and a separate MCP config:\n"
            "  python3 tools/setup_runtime.py --ads-root <ADS-install> --home <selected-home>\n"
            "The worker defaults to the selected ADS's own Python. No user virtual environment is required.\n"
            "Setup needs SQLite FTS5; ADS 2024/2025 users should run setup with system Python.\n"
            "Client configurations for VS Code, Codex, Claude Code, Pi and DeepSeek Harness:\n"
            "  see docs/CLIENTS.md; tools/client_config.py renders client-specific snippets.\n"
            "The default builds this ADS version's HTML index under the selected HOME.\n"
            "Native forwarding is explicit. Reruns reuse an unchanged index.\n\n"
            "Run with a matching local-mode interpreter or an external remote-mode interpreter:\n"
            "  HPEESOF_DIR=<ADS-install> ADS_MCP_PYTHON=<python> ./bin/ads-mcp-classic --home <selected-home>\n"
            "An external Python needs RPyC. The GUI bridge can load external pure-Python dependencies\n"
            "via ADS_MCP_BRIDGE_DEPENDENCIES. See docs/RUNTIME_COMPATIBILITY.md for ABI limits.\n\n"
            "ADS binaries, private modules, encrypted documentation and Git history are excluded.\n"
            "Installed-documentation text and research reports are never included.\n"
            "Dependency notices are in THIRD_PARTY_NOTICES.txt and licenses/.\n"
            "Source and contract review requirements are described in docs/DISTRIBUTION.md.\n"
            "Checksums detect accidental corruption; they are not a signature or a licence grant.\n",
            encoding="utf-8",
        )
        checksums = []
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                checksums.append(
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(stage)}"
                )
        (stage / "SHA256SUMS.txt").write_text("\n".join(checksums) + "\n")
        unpacked = Path(temporary) / "unpacked"
        if windows:
            archive = Path(temporary) / f"{name}.zip"
            write_zip(stage, archive, name)
            with zipfile.ZipFile(archive) as package:
                package.extractall(unpacked)
        else:
            archive = Path(temporary) / f"{name}.tar.gz"
            write_tar(stage, archive, name)
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")
        verify(unpacked / name, execute=not windows or os.name == "nt")
        destination = output / archive.name
        archive.replace(destination)
    return destination


def build_public_profile(args) -> Path:
    """Internal checkouts build release candidates from sanitized source, never their private binary."""
    if args.binary:
        raise RuntimeError(
            "Package --binary from the reviewed public source checkout; an internal binary may contain private code"
        )
    directory = ROOT / "work/public-packages"
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-", dir=directory) as temporary:
        source = Path(temporary) / "source"
        stage_source(ROOT, source)
        command = [
            sys.executable,
            str(source / "tools/package_release.py"),
            "--dependencies",
            str(args.dependencies.resolve()),
        ]
        if args.use_debug:
            command.append("--use-debug")
        if args.target:
            command.extend(["--target", args.target])
        environment = dict(os.environ)
        environment["CARGO_TARGET_DIR"] = str(ROOT / "work/public-cargo-target")
        subprocess.run(command, cwd=source, env=environment, check=True)
        packages = list((source / "dist").glob("*.tar.gz")) + list(
            (source / "dist").glob("*.zip")
        )
        if len(packages) != 1:
            raise RuntimeError("Public builder did not produce one verified package")
        output = ROOT / "dist"
        output.mkdir(exist_ok=True)
        # Copy to a temporary file on the destination filesystem, then publish atomically.
        with tempfile.NamedTemporaryFile(
            prefix="public-package-", dir=output, delete=False
        ) as pending:
            pending_path = Path(pending.name)
        try:
            shutil.copy2(packages[0], pending_path)
            destination = output / packages[0].name
            pending_path.replace(destination)
        finally:
            pending_path.unlink(missing_ok=True)
        return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--use-debug", action="store_true")
    parser.add_argument("--target", help="optional Rust target triple")
    parser.add_argument(
        "--binary", type=Path, help="package an already compiled binary"
    )
    parser.add_argument(
        "--dependencies",
        type=Path,
        default=ROOT / "work/runtime-dependencies",
        help="prepared public packages from tools/dependencies.txt",
    )
    args = parser.parse_args()
    if (ROOT / PRIVATE_PROFILE).is_file():
        print(f"Verified public package: {build_public_profile(args)}")
        return
    profile = "debug" if args.use_debug else "release"
    if args.binary:
        binary = args.binary.resolve()
    else:
        command = ["cargo", "build", "--locked", "--offline"]
        if not args.use_debug:
            command.append("--release")
        if args.target:
            command.extend(["--target", args.target])
        subprocess.run(command, cwd=ROOT / "mcp", check=True)
        target = Path(os.environ.get("CARGO_TARGET_DIR", str(ROOT / "mcp/target")))
        if args.target:
            target /= args.target
        windows = "windows" in args.target if args.target else os.name == "nt"
        binary = (
            target / profile / ("ads-mcp-classic.exe" if windows else "ads-mcp-classic")
        )
    print(f"Verified package: {build(binary, args)}")


if __name__ == "__main__":
    main()
