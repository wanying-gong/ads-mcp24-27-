# First script: verify a saved design in ADS 2025

Use a disposable project to check three separate facts: the selected SDK can create a workspace,
a schematic parameter reaches disk, and reopening returns that parameter. This example is
project-authored for that check; it does not reproduce the vendor's AC tutorial.
Run it in a new local MCP session. It refuses to replace an already open workspace.

```python
import json
from pathlib import Path
from tempfile import mkdtemp

import keysight.ads.de as de
from keysight.ads.de import db_uu as db

if de.workspace_is_open():
    raise RuntimeError("Choose an unused local session for this example")

scratch = Path(mkdtemp(prefix="adsmcp-save-check-"))
project_path = scratch / "save_check_wrk"
workspace = de.create_workspace(str(project_path))
workspace.open()
try:
    library_path = project_path / "save_check_lib"
    de.create_new_library("save_check_lib", library_path)
    workspace.add_library("save_check_lib", library_path, de.LibraryMode.SHARED)
    library = workspace.open_library("save_check_lib", library_path, de.LibraryMode.SHARED)
    library.setup_schematic_tech()

    design_name = "save_check_lib:inventory:schematic"
    schematic = db.create_schematic(design_name)
    component = schematic.add_instance("ads_rflib:R:symbol", (4, 3), name="CHECK_R")
    component.parameters["R"].value = "100 Ohm"
    schematic.save_design()
finally:
    de.close_workspace()

reopened = de.open_workspace(str(project_path))
try:
    inspected = reopened.design(design_name)
    resistance = inspected.instances["CHECK_R"].parameters["R"].value
    assert resistance == "100 Ohm", resistance
    report = {"workspace": str(project_path), "design": design_name,
              "saved_resistance": resistance, "ads_kernel": str(de.version())}
    print(json.dumps(report, indent=2))
finally:
    de.close_workspace()
```

The success condition is the assertion after reopening. A successful save call alone does not
establish what a later session will read. The scratch directory remains available for inspection;
remove that specific directory only after finishing with it. The example never deletes an
existing project or force-opens a different workspace.

This recipe uses the ADS 2025 user-unit API. Other kernels select their own source at this guide path. This version uses the library-mode enum required by ADS 2025. Workspace persistence does not
verify connectivity or simulation. For a numeric circuit check, use
`docs:skills/simulate-and-plot`; for dataset operations see `docs:simulation/results`.
