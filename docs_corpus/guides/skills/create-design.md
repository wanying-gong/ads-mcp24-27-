# Create a Design

`db.create_schematic(name)` and `db.create_layout(name)` create the two views you draw in — a
schematic and a layout — and return the `Design` object each one was created as. Both take the same
`lib:cell:view` triple, both need the library to be open and writable, and both are the right call
when you want a fresh cell to work in. Use `db.open_design(name)` instead when the view already
exists and you only want to edit it.

**When you need it:** after `de.create_new_library`, to give a new cell its schematic and (for
layout work) its layout view; to add a second view to a cell you already have. The workspace has to
be open first — see `docs:skills/open-workspace`.

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil

import keysight.ads.de as de
from keysight.ads.de import db_uu as db

WRK = f"{SCRATCH}/skill_create_design_wrk"
LIB = f"{SCRATCH}/skill_create_design_lib"              # paths are inside the newly allocated SCRATCH directory
for p in (WRK, LIB):
    shutil.rmtree(p, ignore_errors=True)

de.create_workspace(WRK)
ws = de.open_workspace(WRK, force=True)            # force: an earlier scratch workspace may be open
de.create_new_library("skill_lib", LIB)            # (name, path) — writable, no mode argument
if not de.library_is_open("skill_lib"):
    ws.open_library("skill_lib")                   # opening a known library is a Workspace method

schematic = db.create_schematic("skill_lib:pa:ads_schematic")   # lib:cell:view
layout = db.create_layout("skill_lib:pa:ads_layout")            # same cell, second view
schematic.save_design()
layout.save_design()

print("created:", schematic, "|", layout)
cell = de.get_open_library("skill_lib").cell("pa")
print("views  :", [v.view_name for v in cell.views], [v.view_type_name for v in cell.views])
```

**What you get back:** two `Design` objects — measured `<Design "skill_lib:pa:ads_schematic">` and
`<Design "skill_lib:pa:ads_layout">`. They are the same object shape `db.open_design` hands you, so
everything downstream (`add_instance`, `add_wire`, `generate_netlist`, `save_design`) works on them
directly. Reading the cell back is the cheap confirmation that the views really exist:
`de.get_open_library(lib).cell(cell).views` gives the view names (`ads_schematic`, `ads_layout`)
with their view types (`schematic`, `maskLayout`).

The name argument is a `CellviewRefLike`, and the spelling is the part that fails. Measured against
a live session:

| call | result |
|---|---|
| `db.create_schematic("skill_lib:pa:ads_schematic")` | works |
| `db.create_layout(("skill_lib", "pa", "ads_layout"))` | works — the tuple form is accepted too |
| `db.create_schematic("skill_lib.pa.ads_schematic")` | `TypeError: The "view" argument must be specified.` |
| `db.create_schematic("pa")` | the same `TypeError` — the view is never inferred |
| `db.create_schematic("no_such_lib:cell:ads_schematic")` | `RuntimeError: Error creating empty design: "no_such_lib:cell:ads_schematic": Failed to get data for library "no_such_lib".  The library is not open.` |
| `db.create_schematic` into a read-only library | `RuntimeError: Error creating empty design: "…": Library is not writable.` — measured in `docs:troubleshooting/workspace-errors` |

Notes that cost less to read than to discover:

* **Re-creating a view is not an error.** Calling `db.create_schematic` again on the cell above
  returned the existing `Design` rather than raising, which is what makes a build script re-runnable;
  it does mean a typo in a cell name silently creates a *new* cell next to the one you meant, so
  print the object you got back.
* **A new layout has no technology.** `db.create_layout` gives you a drawable `ads_layout` view, but
  layer/width rules come from the library's technology: copy one in with
  `de.Library.create_layout_tech_std_ads(unit_name, dbu_per_uu)`,
  `de.Library.create_layout_tech_from_library` or `de.Library.create_layout_tech_from_pdk` before
  drawing real geometry (`docs:api/keysight.ads.de.Library`).
* **`ads_schematic` is for designs you draw.** A component's schematic-side view is `symbol`, which
  is why masters are named `("ads_rflib", "R")` and resolve to `ads_rflib:R:symbol` — see
  `docs:troubleshooting/component-discovery`.
* **Unit module:** `db` is pre-imported as `db_uu` (user units). `keysight.ads.de.db_dbu` is a
  different module and its coordinates are not interchangeable at the type level.
* **Placing content** is the next step: `docs:design/design-builder` for connectivity-driven builds,
  `docs:skills/simulate-and-plot` for a design that has to simulate.

Related: `docs:skills/open-workspace`, `docs:troubleshooting/component-discovery`,
`docs:api/keysight.ads.de.db_uu`.
