#!/usr/bin/env python3
"""Install an extracted standalone bundle in a test HOME and drive its own MCP binary."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET

from mcp_test_client import invoke
from client_config import server_name
from package_release import verify
from setup_runtime import ROOT, atomic_json, corpus, bundled_python
from verify_protocol_matrix import Pipe


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT / "dist/ads_mcp_bridge-standalone.tar.gz")
    parser.add_argument("--ads-root", type=Path, required=True)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    ads = args.ads_root.expanduser().resolve()
    stamp, _ = corpus.ads_version_of(ads)
    artifacts = ROOT / "work/engineering"
    artifacts.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="package-", dir=artifacts))
    home = directory / "home"
    home.mkdir()
    report = {"ads_root": str(ads), "ads_version": stamp, "test_directory": str(directory),
              "archive_sha256": hashlib.sha256(args.archive.read_bytes()).hexdigest()}
    pipe = None
    status = 1
    try:
        with tarfile.open(args.archive) as archive:
            archive.extractall(directory / "unpacked", filter="data")
        packages = list((directory / "unpacked").iterdir())
        if len(packages) != 1:
            raise RuntimeError("The archive must contain exactly one package root")
        package = packages[0]
        verify(package)
        if (package / "corpus").exists() or (package / "internal-notes").exists():
            raise RuntimeError("This check requires a standalone package without official documentation")
        registry = home / "hpeesof/config/eesof_addons.xml"
        registry.parent.mkdir(parents=True)
        registry.write_text('<EESof_Addons><!-- keep this comment -->'
                            '<Addon Name="unrelated" FilePath="keep.py" Enabled="0" Vendor="keep"/>'
                            '</EESof_Addons>')
        env = dict(os.environ)
        for key in tuple(env):
            if key.startswith("ADS_MCP_") or key == "_ADS_MCP_WORKER_SCRIPT":
                env.pop(key, None)
        setup = [sys.executable, str(package / "tools/setup_runtime.py"),
                 "--home", str(home), "--ads-root", str(ads)]
        for attempt in (1, 2):
            with (directory / f"install-{attempt}.log").open("w") as log:
                subprocess.run([*setup, "--require-remote"], env=env, cwd=package,
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)
        configuration_path = home / f".config/ads-mcp/mcp-{stamp}.json"
        configuration = json.loads(configuration_path.read_text())
        server = configuration["mcpServers"][server_name(f"ads-{stamp}")]
        expected_python = str(bundled_python(ads))
        if server["env"]["ADS_MCP_PYTHON"] != expected_python:
            raise AssertionError("The installed configuration does not use this ADS's bundled Python")
        receipt = json.loads((home / f".config/ads-mcp/setup-{stamp}.json").read_text())
        report["documentation"] = receipt["documentation"]
        if receipt["documentation"]["backend"] == "index" and not receipt["documentation"]["reused"]:
            raise AssertionError("Reinstall rebuilt an unchanged documentation index")
        worker_cwd = directory / "worker"
        worker_cwd.mkdir()
        env.update(server["env"])
        env["ADS_MCP_WORKER_CWD"] = str(worker_cwd)
        pipe = Pipe([server["command"], *server["args"]], env, "extracted-package")
        pipe.initialize()
        report["initialization"] = invoke(pipe, "start_local_session")
        execution = invoke(pipe, "execute_python", {"code":
            "import json, rpyc; print(json.dumps({'kernel': str(de.version()), 'rpyc': rpyc.__file__}))"})
        if not execution.get("success"):
            raise RuntimeError(execution.get("error", str(execution)))
        loaded = json.loads(execution["stdout"].splitlines()[-1])
        if loaded["kernel"] != stamp.split(".", 1)[0]:
            raise AssertionError("The packaged worker loaded a different ADS build")
        if not Path(loaded["rpyc"]).is_relative_to(package / "dependencies"):
            raise AssertionError("The package did not use its bundled public transport dependency")
        report["runtime"] = loaded
        if not invoke(pipe, "get_docs", {"path": ""}):
            raise AssertionError("The installed documentation index is empty")
        if not invoke(pipe, "search_docs", {"query": "workspace"}):
            raise AssertionError("The installed documentation search returned nothing")
        pipe.close()
        pipe = None
        configuration["mcpServers"]["unrelated"] = {"command": "preserve-this-server"}
        atomic_json(configuration_path, configuration)
        with (directory / "uninstall.log").open("w") as log:
            subprocess.run([sys.executable, str(package / "tools/setup_runtime.py"), "uninstall",
                            "--ads-root", str(ads), "--home", str(home)], env=env, cwd=package,
                           stdout=log, stderr=subprocess.STDOUT, timeout=30, check=True)
        remaining = json.loads(configuration_path.read_text())
        if remaining != {"mcpServers": {"unrelated": {"command": "preserve-this-server"}}}:
            raise AssertionError("Uninstall did not preserve an unrelated MCP server")
        addons = ET.parse(registry).getroot().findall("Addon")
        if len(addons) != 1 or addons[0].get("Name") != "unrelated" or addons[0].get("Vendor") != "keep":
            raise AssertionError("Uninstall did not preserve the pre-existing addon")
        report.update(status="PASS", python=expected_python, uninstall="unrelated settings preserved")
        status = 0
    except Exception as error:
        report.update(status="FAIL", error=f"{type(error).__name__}: {error}")
    finally:
        if pipe:
            pipe.close()
        atomic_json(artifacts / f"package-{stamp}.json", report)
        print(json.dumps(report, indent=2))
        if status == 0 and not args.keep:
            shutil.rmtree(directory)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
