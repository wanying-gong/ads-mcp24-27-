"""Describe the API objects actually loaded in an ADS interpreter.

Presence is diagnostic evidence, not proof that every operation or simulator
works. The engineering checks provide separate workflow evidence.
"""

from __future__ import annotations

import sys
import os
from pathlib import Path


def _callable(owner, name: str) -> bool:
    return callable(getattr(owner, name, None))


def describe(namespace: dict) -> dict:
    de = namespace.get("de")
    db = namespace.get("db")
    experimental = getattr(de, "experimental", None)
    report = {
        "python_version": sys.version.split()[0],
        "ads_kernel": None,
        "api_present": {
            "workspace": all(_callable(de, name) for name in ("create_workspace", "open_workspace", "active_workspace")),
            "schematic": _callable(db, "create_schematic"),
            "transactions": _callable(db, "Transaction"),
            "design_builder": _callable(experimental, "DesignBuilder"),
            "dataset": _callable(namespace.get("dataset"), "open"),
            "ael_bridge": getattr(namespace.get("ael"), "call", None) is not None,
        },
        "scope": "API presence only; workflow support requires release-specific verification",
    }
    try:
        report["ads_kernel"] = str(de.version())
    except Exception as error:
        report["version_error"] = f"{type(error).__name__}: {error}"
    return report


def prepare_dll_search() -> list:
    """Retain Windows DLL-directory handles for the selected ADS interpreter."""
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return []
    root = os.environ.get("HPEESOF_DIR")
    if not root:
        return []
    handles = []
    try:
        for relative in ("bin", "lib/win32_64", "tools/python", "common/bin"):
            directory = Path(root) / relative
            if directory.is_dir():
                handles.append(os.add_dll_directory(str(directory.resolve())))
        return handles
    except BaseException:
        for handle in handles:
            handle.close()
        raise
