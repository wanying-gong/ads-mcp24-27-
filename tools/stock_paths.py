#!/usr/bin/env python3
"""Resolve the reference MCP executable and libraries from an installed ADS.

An explicit override takes priority. A selected installation confines the
search to that build. Without a selection, use the active installation or
search the standard installation directory.
"""

from __future__ import annotations

import os
import pathlib
import re
import sys

__all__ = ["stock_binary", "stock_libs", "stock_corpus", "stock_env", "describe"]

INSTALL_ROOTS = pathlib.Path("/usr/local")


def _env(name: str) -> pathlib.Path | None:
    raw = os.environ.get(name, "").strip()
    return pathlib.Path(raw) if raw else None


def _candidate_roots(ads_root: str | os.PathLike | None) -> list[pathlib.Path]:
    """Where to look, in priority order, deduplicated.

    Naming an ``ads_root`` is a *version* statement, so it narrows the search instead of
    preferring one candidate: a 2026 corpus compared against a 2027 stock binary measures nothing,
    and it would look like a passing comparison. Without ``ads_root`` the caller has no version
    opinion and scanning the installs is the right thing.
    """
    roots: list[pathlib.Path] = []
    override = _env("ADS_MCP_STOCK_BIN")
    if override:
        # The override names the binary; its root is whatever contains bin/ads-mcp.
        roots.append(override.parent.parent)
    if ads_root:
        roots.append(pathlib.Path(ads_root))
    else:
        env_root = _env("HPEESOF_DIR")
        if env_root:
            roots.append(env_root)
        if INSTALL_ROOTS.is_dir():
            # Newest version string first: when several installs exist, the one a bare "the stock
            # binary" refers to is the most recent, and sorting by name gets that right for
            # ADS2024 … ADS2027 while ADS2026_Update2.1 stays next to ADS2026.
            def version_key(p: pathlib.Path) -> tuple[int, str]:
                m = re.search(r"(\d{4})", p.name)
                return (int(m.group(1)) if m else 0, p.name)

            installs = [p for p in INSTALL_ROOTS.glob("ADS*") if p.is_dir()]
            roots.extend(sorted(installs, key=version_key, reverse=True))

    seen: list[pathlib.Path] = []
    for r in roots:
        if r not in seen:
            seen.append(r)
    return seen


def _find(rel: str, ads_root: str | os.PathLike | None, executable: bool = False) -> pathlib.Path | None:
    for root in _candidate_roots(ads_root):
        p = root / rel
        if p.is_file() and (not executable or os.access(p, os.X_OK)):
            return p
    return None


def stock_binary(ads_root: str | os.PathLike | None = None) -> pathlib.Path | None:
    """Keysight's ``ads-mcp`` front-end, or ``None`` when nothing ships one."""
    override = _env("ADS_MCP_STOCK_BIN")
    if override and override.is_file():
        return override
    return _find("bin/ads-mcp", ads_root, executable=True)


def stock_libs(ads_root: str | os.PathLike | None = None) -> pathlib.Path | None:
    """Directory holding the stock binary's private ``libagsl`` etc."""
    override = _env("ADS_MCP_STOCK_LIB")
    if override and override.is_dir():
        return override
    binary = stock_binary(ads_root)
    if binary is not None:
        # `<root>/bin/ads-mcp` → `<root>/lib/linux_x86_64`. Deriving it from the binary we
        # actually picked keeps the two halves from a mix-and-match version pair.
        candidate = binary.parent.parent / "lib" / "linux_x86_64"
        if candidate.is_dir():
            return candidate
    return _find("lib/linux_x86_64", ads_root)


def stock_corpus(ads_root: str | os.PathLike | None = None) -> pathlib.Path | None:
    """Locate the manifest required by the installed reference MCP server."""
    return _find("mcp/de/manifest.bin", ads_root)


def stock_env(ads_root: str | os.PathLike | None = None, base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment the stock binary needs: its own libraries ahead of everything else."""
    env = dict(base if base is not None else os.environ)
    libs = stock_libs(ads_root)
    if libs is None:
        return env
    existing = env.get("LD_LIBRARY_PATH", "")
    parts = [str(libs)] + ([existing] if existing else [])
    env["LD_LIBRARY_PATH"] = ":".join(parts)
    return env


def describe(ads_root: str | os.PathLike | None = None) -> str:
    """One-line provenance for gate output — 'which stock did we compare against' must be
    answerable from the report, not from the operator's memory."""
    b, l, c = stock_binary(ads_root), stock_libs(ads_root), stock_corpus(ads_root)
    parts = [f"binary={b}" if b else "binary=MISSING",
             f"libs={l}" if l else "libs=MISSING",
             f"corpus={'present' if c else 'absent'}"]
    return " ".join(parts)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="report where the stock ads-mcp would come from")
    ap.add_argument("--ads-root", default=None, help="install to prefer, e.g. /usr/local/ADS2027")
    ap.add_argument("--key", choices=("binary", "lib", "corpus"), default=None,
                    help="print just this one value (for shell substitution) instead of the "
                         "full provenance line; exit 2 when that thing is not there")
    args = ap.parse_args()

    if args.key is None:
        print(describe(args.ads_root))
        raise SystemExit(0)

    picked = {"binary": stock_binary, "lib": stock_libs, "corpus": stock_corpus}[args.key](args.ads_root)
    if picked is None:
        print(f"stock_paths: no {args.key} for {args.ads_root or 'any candidate root'}", file=sys.stderr)
        raise SystemExit(2)
    print(picked)
