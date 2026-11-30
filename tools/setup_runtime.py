#!/usr/bin/env python3
"""Prepare a selected ADS installation, user-local documentation and MCP configuration."""

from __future__ import annotations

import argparse
from contextlib import closing
from file_lock import exclusive_lock
from discover_ads import BUILD_STAMP, discover, find_python, installation_metadata, kernel_number, product_year
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sqlite3
import sys
import tempfile

import build_docs_corpus as corpus
from client_config import SNIPPET_EXTENSIONS, server_name
import install_addon

ROOT = Path(__file__).resolve().parents[1]
PROBE_PREFIX = "ADS_MCP_RUNTIME_PROBE="
PROBE = r'''
import importlib, importlib.metadata, json, sys, os
from pathlib import Path
_dll_directories = []
if os.name == "nt" and hasattr(os, "add_dll_directory"):
    for relative in ("bin", "lib/win32_64", "tools/python", "common/bin"):
        directory = Path(os.environ["HPEESOF_DIR"]) / relative
        if directory.is_dir():
            _dll_directories.append(os.add_dll_directory(str(directory.resolve())))
report = {"python": sys.executable, "python_version": sys.version.split()[0], "modules": {}}
for name in ("keysight.ads.de", "keysight.ads.de.db_uu", "keysight.ads.dataset",
             "keysight.edatoolbox.ads", "rpyc"):
    try:
        module = importlib.import_module(name)
        report["modules"][name] = {"available": True}
        if name == "keysight.ads.de":
            report["de_version"] = str(module.version())
            try:
                version = getattr(module, "product_version", None)
                if version is not None:
                    report["de_product_version"] = str(version() if callable(version) else version)
            except Exception as error:
                report["de_product_version_error"] = type(error).__name__
    except Exception as error:
        report["modules"][name] = {"available": False, "error": type(error).__name__ + ': ' + str(error)}
        if name == "keysight.ads.de":
            break
try:
    report["ads_package_version"] = importlib.metadata.version("keysight-ads-de")
except importlib.metadata.PackageNotFoundError:
    report["ads_package_version"] = None
print("ADS_MCP_RUNTIME_PROBE=" + json.dumps(report), flush=True)
'''


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def ads_environment(root: Path, home: Path) -> dict[str, str]:
    env = dict(os.environ)
    stamp, product = corpus.ads_version_of(root)
    # ADS 2024's Qt integration crashes with offscreen even when DISPLAY is valid.
    legacy_qt = product_year(product) == 2024 or kernel_number(stamp) == "602"
    platform = env.get("QT_QPA_PLATFORM") or ("xcb" if legacy_qt else "offscreen")
    env.update(HPEESOF_DIR=str(root), HOME=str(home))
    if os.name == "nt":
        env["USERPROFILE"] = str(home)
        env["PATH"] = os.pathsep.join([str(root / "bin"), str(root / "lib/win32_64"),
                                            str(root / "tools/python"), str(root / "common/bin"), env.get("PATH", "")])
        return env
    env["QT_QPA_PLATFORM"] = platform
    env["LD_LIBRARY_PATH"] = os.pathsep.join(
        [str(root / "lib/linux_x86_64"), str(root / "bin"), env.get("LD_LIBRARY_PATH", "")])
    env["PATH"] = os.pathsep.join([str(root / "bin"), env.get("PATH", "")])
    return env


def bundled_python(root: Path) -> Path:
    candidate = find_python(root)
    if candidate is not None:
        return candidate
    raise RuntimeError(f"No bundled ADS Python found under {root}; select a matching --python explicitly")


def run_probe(command: list[str], env: dict[str, str], scratch: Path,
              timeout: float = 60) -> subprocess.CompletedProcess:
    """Bound native initialization; terminate only the probe's owned process group."""
    process = subprocess.Popen(command, env=env, cwd=scratch, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True,
                               start_new_session=os.name == "posix")
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            process.kill()
        process.communicate()
        raise RuntimeError(
            f"ADS initialization probe timed out after {timeout:g} seconds and was stopped. "
            "Check ADS license availability, inherited or explicit license environment, DISPLAY and the matching SDK; "
            "retry explicitly after fixing the cause."
        ) from error
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def probe_python(python: Path, root: Path, home: Path, scratch: Path,
                 dependencies: Path | None = None, display: str | None = None) -> dict:
    """Import the actual ADS API in the selected interpreter, never the setup interpreter."""
    env = ads_environment(root, home)
    if display:
        env["DISPLAY"] = display
    if dependencies:
        env["PYTHONPATH"] = os.pathsep.join([str(dependencies), env.get("PYTHONPATH", "")])
    result = run_probe([str(python), "-c", PROBE], env, scratch)
    rows = [line[len(PROBE_PREFIX):] for line in result.stdout.splitlines()
            if line.startswith(PROBE_PREFIX)]
    if result.returncode or not rows:
        raise RuntimeError(f"ADS runtime probe failed for {python}: "
                           f"{result.stderr[-4000:] or result.stdout[-4000:]}")
    report = json.loads(rows[-1])
    if not report["modules"]["keysight.ads.de"]["available"]:
        error = report["modules"]["keysight.ads.de"]["error"]
        hint = (" Run setup from a working ADS desktop environment, or use --display with a usable X server."
                if "DISPLAY" in error else "")
        raise RuntimeError("Required ADS API unavailable in the selected interpreter: " + error + hint +
                           " Check ADS license configuration and the inherited or explicit license environment; retry explicitly.")
    stamp, _ = installation_metadata(root)
    sdk_kernel = report["de_version"]
    kernel = kernel_number(stamp)
    if kernel_number(sdk_kernel) != kernel:
        raise RuntimeError(f"ADS runtime mismatch: package reports {sdk_kernel}, selected installation is {stamp}")

    # Some SDKs report only the kernel through version(); newer SDKs also
    # expose a full build token in product_version().
    tokens = report.get("de_product_version", "").split()
    sdk_stamps = {token for token in [sdk_kernel, *tokens]
                  if kernel_number(token) == kernel and token != kernel}
    if sdk_stamps and sdk_stamps != {stamp}:
        raise RuntimeError(f"ADS runtime mismatch: SDK reports {', '.join(sorted(sdk_stamps))}, "
                           f"selected installation is {stamp}")
    if not sdk_stamps and not python.resolve().is_relative_to(root.resolve()):
        raise RuntimeError(f"Cannot verify the full ADS build of external Python {python}. "
                           "Use the selected installation's bundled Python or an SDK reporting its full build.")
    report["build_verification"] = "full_stamp" if sdk_stamps else "bundled_python_and_kernel"
    return report


def source_fingerprint(root: Path, guides: Path) -> str:
    digest = hashlib.sha256(f"builder={corpus.BUILDER_VERSION}\n{root.resolve()}\n".encode())
    inputs = [root / "config/de_ver.cfg"]
    for _, directory in corpus.discover_html_roots(root):
        inputs.extend(path for path in directory.rglob("*") if path.is_file()
                      and path.suffix in {".html", ".js", ".inv"})
    inputs.extend(guides.rglob("*.md"))
    if (guides / "versions.json").is_file():
        inputs.append(guides / "versions.json")
    for path in sorted(inputs):
        # Installers can preserve timestamps and byte counts while updating a
        # manual. Cache identity must follow contents, including removed APIs.
        digest.update(f"{path}\n".encode())
        with path.open("rb") as source:
            while block := source.read(1024 * 1024):
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()


def prepare_docs(root: Path, cache: Path, backend: str) -> dict:
    stamp, _ = corpus.ads_version_of(root)
    native = (root / ("bin/ads-mcp.exe" if os.name == "nt" else "bin/ads-mcp")).is_file() and (root / "mcp/de/manifest.bin").is_file()
    if backend == "native":
        if not native:
            raise RuntimeError(f"No native ADS documentation service in {root}")
        return {"backend": "native", "ads_version": stamp, "ads_root": str(root)}
    destination = cache / "corpus" / stamp
    destination.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(destination / ".prepare.lock"):
        return _prepare_index(root, stamp, destination)


def _prepare_index(root: Path, stamp: str, destination: Path) -> dict:
    guides = ROOT / "docs_corpus/guides"
    fingerprint = source_fingerprint(root, guides)
    receipt = destination / "source.json"
    if receipt.is_file() and (destination / "index.db").is_file():
        try:
            previous = json.loads(receipt.read_text())
            with closing(sqlite3.connect((destination / "index.db").resolve().as_uri() + "?mode=ro", uri=True)) as index:
                version = index.execute("SELECT value FROM meta WHERE key='ads_version'").fetchone()
                healthy = index.execute("PRAGMA quick_check").fetchone() == ("ok",)
                healthy = healthy and all((destination / row[0]).is_file()
                                          for row in index.execute("SELECT DISTINCT page_file FROM docs"))
            info = (destination / "index.db").stat()
            identity = {"bytes": info.st_size, "modified_ns": info.st_mtime_ns}
            if (isinstance(previous, dict) and previous.get("fingerprint") == fingerprint
                    and previous.get("index_identity") == identity and version == (stamp,) and healthy):
                return {**previous, "reused": True}
        except (OSError, ValueError, sqlite3.Error):
            pass  # A damaged cache is rebuilt; an explicit ADS install is never substituted.
    meta = corpus.build(root, corpus.discover_html_roots(root), destination, guides_root=guides)
    info = (destination / "index.db").stat()
    report = {"backend": "index", "ads_version": stamp, "ads_root": str(root),
              "corpus": str(destination), "fingerprint": fingerprint,
              "index_identity": {"bytes": info.st_size, "modified_ns": info.st_mtime_ns},
              "members": meta["n_members"], "skipped": meta["n_skipped"],
              "authored_guides": meta["n_guides_authored"]}
    atomic_json(receipt, report)
    return {**report, "reused": False}


def read_object(path: Path) -> dict:
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}; existing configuration was not changed")
    return value


def merge_configuration(path: Path, key: str, server: dict, legacy_key: str | None = None) -> dict:
    configuration = read_object(path)
    servers = configuration.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"mcpServers must be an object in {path}")
    existing = {}
    for previous_key in dict.fromkeys(item for item in (legacy_key, key) if item):
        candidate = servers.get(previous_key, {})
        if not isinstance(candidate, dict) or not isinstance(candidate.get("env", {}), dict):
            raise ValueError(f"Invalid server configuration for {previous_key} in {path}")
        previous_root = candidate.get("env", {}).get("HPEESOF_DIR")
        if previous_root and previous_root != server["env"]["HPEESOF_DIR"]:
            raise ValueError(f"Server {previous_key} in {path} refers to another ADS installation")
        existing = {**existing, **candidate, "env": {**existing.get("env", {}), **candidate.get("env", {})}}
    servers[key] = {**existing, **server, "env": {**existing.get("env", {}), **server["env"]}}
    if legacy_key and legacy_key != key:
        servers.pop(legacy_key, None)
    return configuration


def remove_configuration(path: Path, key: str, root: Path) -> None:
    configuration = read_object(path)
    servers = configuration.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"mcpServers must be an object in {path}")
    entry = servers.get(key)
    if entry is None:
        return
    if (not isinstance(entry, dict) or not isinstance(entry.get("env"), dict)
            or entry["env"].get("HPEESOF_DIR") != str(root)):
        raise ValueError(f"Refusing to remove a server for another installation in {path}")
    del servers[key]
    if not servers and set(configuration) == {"mcpServers"}:
        path.unlink(missing_ok=True)
    else:
        atomic_json(path, configuration)


def retired_profiles(profiles: dict) -> list[str]:
    """Detect a missing installation or a different build at its recorded root."""
    retired = []
    for stamp, root in profiles.items():
        if not isinstance(root, str) or not Path(root).is_absolute():
            continue
        try:
            current, _ = installation_metadata(Path(root))
        except FileNotFoundError:
            retired.append(stamp)
            continue
        except (OSError, ValueError):
            continue  # Unreadable or ambiguous metadata is not evidence of removal.
        if current != stamp:
            retired.append(stamp)
    return retired


def remove_profile_files(config_dir: Path, stamp: str, root: Path, profiles: dict) -> None:
    if not BUILD_STAMP.fullmatch(stamp):
        raise ValueError(f"Unsafe build stamp in installation profiles: {stamp}")
    for key in {f"ads-{stamp}", server_name(f"ads-{stamp}")}:
        remove_configuration(config_dir / f"mcp-{stamp}.json", key, root)
    (config_dir / f"setup-{stamp}.json").unlink(missing_ok=True)
    for client, extension in SNIPPET_EXTENSIONS.items():
        prefix = f"{client}-{stamp}-"
        # A longer build stamp can start with this stamp and a hyphen.
        other_prefixes = tuple(f"{client}-{other}-" for other in profiles
                               if other.startswith(stamp + "-"))
        for path in config_dir.glob(f"{prefix}*.{extension}"):
            name = path.stem.removeprefix(prefix)
            if (not path.name.startswith(other_prefixes)
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name)
                    and (path.is_file() or path.is_symlink())):
                path.unlink()


def remove_profiles(config_dir: Path, profiles: dict, bridge: dict, removed: list[str]) -> None:
    for stamp in removed:
        root = profiles[stamp]
        remove_profile_files(config_dir, stamp, Path(root), profiles)
        del profiles[stamp]
        if root not in profiles.values():
            bridge.pop(root, None)


def remove_installations(home: Path, root: Path | None = None) -> dict:
    """Remove a selected installation or stale profiles while retaining caches."""
    config_dir = home / ".config/ads-mcp"
    if not config_dir.is_dir():
        return {"removed": [], "cache": "retained"}
    with exclusive_lock(config_dir / ".install.lock"):
        profiles_path = config_dir / "installations.json"
        bridge_path = config_dir / "bridge.json"
        profiles = read_object(profiles_path)
        bridge = read_object(bridge_path)
        removed = (retired_profiles(profiles) if root is None else
                   [stamp for stamp, path in profiles.items() if path == str(root)])
        remove_profiles(config_dir, profiles, bridge, removed)
        if removed and not profiles:
            if install_addon.main(["uninstall", "--home", str(home)]):
                raise RuntimeError("Could not unregister the last ADS bridge entry")
        atomic_json(bridge_path, bridge)
        atomic_json(profiles_path, profiles)
    return {"removed": removed, "cache": "retained", "remaining_installations": profiles}


def uninstall(root: Path, home: Path) -> dict:
    return remove_installations(home, root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "status", "uninstall", "discover", "prune"], nargs="?", default="install")
    parser.add_argument("--ads-root", type=Path)
    parser.add_argument("--python", type=Path, help="ADS Python or an environment with matching ADS packages")
    parser.add_argument("--dependencies", type=Path, help="external pure-Python RPyC/dependency directory")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--binary", type=Path, help="MCP binary; source builds default to target/debug")
    parser.add_argument("--docs", choices=["auto", "native", "index"], default="auto")
    parser.add_argument("--display", help="usable X display for ADS Python; defaults to the setup environment")
    parser.add_argument("--require-remote", action="store_true", help="fail if the worker lacks RPyC")
    parser.add_argument("--check-only", action="store_true", help="probe without registration or configuration writes")
    args = parser.parse_args(argv)
    install_addon._sanitise_ld_library_path()
    home = args.home.expanduser().resolve()
    if args.action == "discover":
        print(json.dumps(discover(homes=home), ensure_ascii=False, indent=2))
        return 0
    if args.action == "status":
        print(json.dumps(read_object(home / ".config/ads-mcp/installations.json"), indent=2))
        return 0
    if args.action == "prune":
        print(json.dumps(remove_installations(home), indent=2))
        return 0
    if args.ads_root is None:
        if args.action == "uninstall":
            parser.error("--ads-root is required for uninstall")
        candidates = discover(homes=home)
        if len(candidates) != 1:
            parser.error("Select --ads-root explicitly; discovered installations: " + json.dumps(candidates))
        args.ads_root = Path(candidates[0]["root"])
    root = args.ads_root.expanduser().resolve()
    if args.action == "uninstall":
        print(json.dumps(uninstall(root, home), indent=2))
        return 0
    stamp, _ = installation_metadata(root)
    python = args.python.expanduser().absolute() if args.python else bundled_python(root)
    if not python.is_file():
        raise RuntimeError(f"Selected Python does not exist: {python}")
    binary = args.binary or next((path for path in
        (ROOT / ("bin/ads-mcp-classic.exe" if os.name == "nt" else "bin/ads-mcp-classic"),
         ROOT / ("mcp/target/debug/ads-mcp-classic.exe" if os.name == "nt" else "mcp/target/debug/ads-mcp-classic")) if path.is_file()), None)
    if binary is None or not binary.is_file():
        raise RuntimeError("Build the MCP binary first, or select --binary")
    home.mkdir(parents=True, exist_ok=True)
    cache = args.cache.expanduser().resolve() if args.cache else home / ".cache/ads-mcp"
    cache.mkdir(parents=True, exist_ok=True)
    dependencies = args.dependencies.expanduser().resolve() if args.dependencies else None
    if dependencies is None and (ROOT / "dependencies").is_dir():
        dependencies = ROOT / "dependencies"
    if dependencies and not dependencies.is_dir():
        raise RuntimeError(f"Dependency directory does not exist: {dependencies}")
    with tempfile.TemporaryDirectory(prefix="probe-", dir=cache) as temporary:
        runtime = probe_python(python, root, home, Path(temporary), dependencies, args.display)
    remote_ready = runtime["modules"]["rpyc"]["available"]
    if args.require_remote and not remote_ready:
        raise RuntimeError("The selected worker has no RPyC. Use ADS Python or install RPyC into that environment.")
    if args.check_only:
        print(json.dumps({"runtime": runtime, "remote_ready": remote_ready}, indent=2))
        return 0
    docs = prepare_docs(root, cache, args.docs)
    config_dir = home / ".config/ads-mcp"
    # Persist a per-install configuration; do not overwrite a client's unrelated servers.
    environment = {"HPEESOF_DIR": str(root), "ADS_MCP_PYTHON": str(python),
                   "ADS_MCP_CACHE": str(cache), "ADS_MCP_DOCS_BACKEND": "auto"}
    display = args.display or os.environ.get("DISPLAY")
    if display:
        environment["DISPLAY"] = display
    if args.docs != "auto":
        environment["ADS_MCP_DOCS_BACKEND"] = args.docs
    if dependencies:
        environment["PYTHONPATH"] = str(dependencies)
    report = {"runtime": runtime, "remote_ready": remote_ready, "documentation": docs,
              "configuration": str(config_dir / f"mcp-{stamp}.json"),
              "note": "Restart the selected ADS GUI to load the addon. This does not modify client settings."}
    launch_args = ["--home", str(home)]
    config_dir.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(config_dir / ".install.lock"):
        if installation_metadata(root)[0] != stamp:
            raise RuntimeError("ADS changed during setup. Run configuration again.")
        profiles_path = config_dir / "installations.json"
        profiles = read_object(profiles_path)
        configuration_path = config_dir / f"mcp-{stamp}.json"
        configuration = merge_configuration(configuration_path, server_name(f"ads-{stamp}"), {
            "command": str(binary.resolve()), "args": launch_args, "env": environment},
            legacy_key=f"ads-{stamp}")
        bridge_file = config_dir / "bridge.json"
        bridge = read_object(bridge_file)
        if dependencies:
            bridge[str(root)] = {"dependencies": str(dependencies)}
        result = install_addon.main(["install", "--home", str(home)])
        if result:
            return result
        profiles[stamp] = str(root)
        atomic_json(profiles_path, profiles)
        atomic_json(bridge_file, bridge)
        atomic_json(configuration_path, configuration)
        retired = [old for old in retired_profiles(profiles) if old != stamp]
        if retired:
            remove_profiles(config_dir, profiles, bridge, retired)
            atomic_json(bridge_file, bridge)
            atomic_json(profiles_path, profiles)
        report["retired_builds"] = retired
        atomic_json(config_dir / f"setup-{stamp}.json", report)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
