#!/usr/bin/env python3
"""Probe an ADS install and report what the MCP port needs from it.

Run against every release you intend to support (2024, 2025, 2026, 2027).
Read-only.  Emits JSON (one object per install) plus a human table.

    tools/version_probe.py /usr/local/ADS2026_Update2.1 /usr/local/ADS2027 ...
    tools/version_probe.py --markdown /usr/local/ADS2026_Update2.1 ...
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

from build_docs_corpus import discover_html_roots
from discover_ads import find_python

# Files whose presence/absence decides the porting strategy.
CHECK_PATHS = {
    "ads_mcp_binary": "bin/ads-mcp",
    "doc_corpus": "mcp/de",
    "remoting_pkg": "tools/python/packages/keysight/ads/_de/remoting",
    "de_app_init": "tools/python/packages/keysight/ads/de/app/__init__.py",
    "de_python_api": "tools/python/packages/keysight/ads/de",
    "ael_python": "tools/python/packages/keysight/ads/ael",
    "sphinx_api_docs": "doc/python/de/html",
    "product_docs": "doc/ads/Content",
    "addon_registry": "config/eesof_addons.xml",
    "python_addons": "addons/python",
    "libagsl": "lib/linux_x86_64",
}


def find_rpyc(py: Path | None, dependencies: str | None = None) -> dict:
    if py is None:
        return {"present": False}
    code = (
        "import json,sys\n"
        "d={'py':'%d.%d.%d'%sys.version_info[:3],\n"
        "   'tls_psk_server':(sys.version_info>=(3,13)\n"
        "     and hasattr(__import__('ssl').SSLContext,'set_psk_server_callback'))}\n"
        "try:\n"
        "    import rpyc; d['rpyc']=getattr(rpyc,'__version__','?')\n"
        "except Exception as e:\n"
        "    d['rpyc']=None; d['rpyc_error']=type(e).__name__\n"
        "print(json.dumps(d))"
    )
    try:
        environment = dict(os.environ)
        if dependencies:
            environment["PYTHONPATH"] = dependencies + os.pathsep + environment.get("PYTHONPATH", "")
        out = subprocess.run([str(py), "-c", code], capture_output=True, text=True, timeout=60, env=environment)
        line = [L for L in out.stdout.splitlines() if L.startswith("{")]
        return json.loads(line[-1]) if line else {"py": None, "rpyc": None, "error": out.stderr[-300:]}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def probe(root_str: str, dependencies: str | None = None) -> dict:
    root = Path(root_str).resolve()
    rec: dict = {"root": str(root), "exists": root.is_dir()}
    if not root.is_dir():
        return rec

    for key, rel in CHECK_PATHS.items():
        p = root / rel
        rec[key] = p.exists()
        if key == "doc_corpus" and p.is_dir():
            rec["doc_corpus_files"] = len(list(p.glob("*.bin")))
        if key == "sphinx_api_docs" and p.is_dir():
            rec["sphinx_html_files"] = len(list(p.rglob("*.html")))
        if key == "libagsl" and p.is_dir():
            rec["libagsl_versions"] = sorted(
                f.name for f in p.glob("libagsl.so*")
            )

    trees = discover_html_roots(root)
    rec["sphinx_api_docs"] = bool(trees)
    rec["python_doc_trees"] = [name for name, _ in trees]
    rec["sphinx_html_files"] = sum(1 for _, directory in trees for _ in directory.rglob("*.html"))

    py = find_python(root)
    rec["python"] = str(py) if py else None
    rec["python_info"] = find_rpyc(py, dependencies)

    # Which release does ADS itself think this is?
    ver = root / "config" / "de_ver.cfg"
    if ver.is_file():
        try:
            rec["de_ver"] = ver.read_text(errors="replace").strip()[:80]
        except OSError:
            pass
    installer = root / "installer_info.txt"
    if installer.is_file():
        try:
            for line in installer.read_text(errors="replace").splitlines():
                if line.lower().startswith(("product version", "version")):
                    rec["installer_version"] = line.strip()[:80]
                    break
        except OSError:
            pass

    # Python addon entry points already registered (proof the addon mechanism works)
    reg = root / "config" / "eesof_addons.xml"
    if reg.is_file():
        try:
            txt = reg.read_text(errors="replace")
            rec["python_addon_entries"] = txt.count(".py")
        except OSError:
            pass

    # The three facts that decide the strategy
    capability = rec.get("python_info", {}).get("tls_psk_server")
    rec["needs_transport_fallback"] = None if capability is None else not capability
    rec["has_rpyc"] = bool(rec.get("python_info", {}).get("rpyc"))
    return rec


def verdict(rec: dict) -> str:
    if not rec.get("exists"):
        return "MISSING"
    if not rec.get("de_python_api"):
        return "UNSUPPORTED: ADS Python API is absent"
    if rec.get("remoting_pkg") and rec.get("ads_mcp_binary"):
        return "NATIVE (2027-style)"
    capability = rec.get("python_info", {}).get("tls_psk_server")
    if capability is None:
        return "UNKNOWN: interpreter capabilities could not be verified"
    if rec.get("has_rpyc") and capability:
        return "TIER-A: project provider supports TLS-PSK"
    if rec.get("has_rpyc"):
        return "TIER-B: use the private AF_UNIX/token provider"
    if rec.get("de_python_api"):
        return "TIER-C: needs vendored rpyc + fallback transport"
    return "UNSUPPORTED"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--markdown", action="store_true")
    ap.add_argument("--dependencies", help="external pure-Python dependency directory for GUI interpreters")
    ap.add_argument("--worker-python", type=Path, help="also probe a proposed external worker interpreter")
    a = ap.parse_args()

    recs = [probe(r, a.dependencies) for r in a.roots]
    if a.worker_python:
        worker = find_rpyc(a.worker_python)
        for rec in recs:
            rec["external_worker"] = dict(path=str(a.worker_python), capabilities=worker)
    if a.markdown:
        cols = ["item"] + [r["root"].split("/")[-1] for r in recs]
        rows = [
            ("verdict", lambda r: verdict(r)),
            ("bundled python", lambda r: r.get("python_info", {}).get("py")),
            ("rpyc", lambda r: r.get("python_info", {}).get("rpyc")),
            ("TLS-PSK server", lambda r: r.get("python_info", {}).get("tls_psk_server", "unknown")),
            ("bin/ads-mcp", lambda r: r.get("ads_mcp_binary")),
            ("_de/remoting", lambda r: r.get("remoting_pkg")),
            ("mcp/de corpus", lambda r: f"{r.get('doc_corpus_files', 0)} files" if r.get("doc_corpus") else False),
            ("keysight.ads.de", lambda r: r.get("de_python_api")),
            ("sphinx api docs", lambda r: f"{r.get('sphinx_html_files', 0)} html" if r.get("sphinx_api_docs") else False),
            ("python addon registry", lambda r: r.get("addon_registry")),
            ("libagsl", lambda r: ",".join(r.get("libagsl_versions", [])) or False),
        ]
        print("| " + " | ".join(cols) + " |")
        print("|" + "---|" * len(cols))
        for label, fn in rows:
            print(f"| {label} | " + " | ".join(str(fn(r)) for r in recs) + " |")
    else:
        print(json.dumps(recs, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
