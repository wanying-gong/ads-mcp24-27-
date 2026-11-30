"""The workspace_summary wire representation, independent of ADS internals."""

from __future__ import annotations

import json
from typing import Any


def _library(library: Any, writable: bool) -> dict:
    result = {"name": library.name, "writable": writable}
    if writable:
        result["cells"] = [
            {"name": cell.name, "views": [
                {"name": view.name, "type": view.view_type_name} for view in cell.views
            ]}
            for cell in library.cells
        ]
        result["cell_count"] = len(result["cells"])
    return result


def to_json(workspace: Any) -> str:
    writable = set(workspace.writable_library_names)
    return json.dumps({
        "workspace_path": str(workspace.path),
        "workspace_name": workspace.path.name,
        "libraries": [_library(lib, lib.name in writable) for lib in workspace.libraries],
    })
