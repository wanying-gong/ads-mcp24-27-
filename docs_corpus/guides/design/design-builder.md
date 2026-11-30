# DesignBuilder

`keysight.ads.de.experimental.DesignBuilder` (new in 2027; ADS 2026 does not have it — check
with `search_docs` before relying on it) builds a design from explicit connectivity.
Use it when the connections define the design and the builder can choose placement coordinates. For hand-placed geometry, place instances yourself with
`db.Instance.create(design, master, origin)` instead — that route exists in every supported
version (verified in both the 2026 and 2027 corpora).

Module page: `docs:api/keysight.ads.de.experimental`.

## The shape of the API

```python manual
from keysight.ads.de.experimental import DesignBuilder   # 2027+
from keysight.ads.de import db_uu as db

design = db.create_schematic("my_lib:my_amp:ads_schematic")  # lib:cell:view, see below
builder = DesignBuilder(design)                 # __init__(design: Design)
builder.place_instance(master, origin)          # master: ItemInfo | CellviewRefLike
builder.make_connection(pin1, pin2)             # pins: InstPin | InstTerm | (Instance, TermId)
builder.save_design()
```

This block is a **shape sketch**, not a runnable script — `master`, `pin1` and `pin2` are
placeholders for objects you obtain from your own design, which is why the gate marks it
`manual`. The verified, actually-executed version is the smoke test at the end.

`create_schematic` takes a `CellviewRefLike`, and the spelling matters — measured against a
live ADS 2027 session:

| call | result |
|---|---|
| `create_schematic("lib:cell:ads_schematic")` | works |
| `create_schematic(("lib", "cell", "ads_schematic"))` | works |
| `create_schematic("lib.cell.ads_schematic")` | `TypeError: The "view" argument must be specified.` |
| `create_schematic("cell")` | same `TypeError` — the view is never inferred |

The methods you will use most, all verified members of the class:

| member | signature (abridged) |
|---|---|
| `__init__` | `(design: Design) → None` |
| `place_instance` | `(master: ItemInfo \| CellviewRefLike, origin: PointF \| tuple[float, float])` |
| `place_instance_snapped` | `(master, dest_pin: InstPin \| str \| tuple[Instance, TermIdLike])` |
| `make_connection` | `(pin1, pin2)` — connects two pins, routing the wire |
| `place_dot_pin` / `place_dot_pin_snapped` | put a global-port/dot pin, optionally snapped to another pin |
| `add_label` | label a pin/instance (`pin_id: InstPin \| InstTerm \| tuple \| str \| Pin`) |
| `find_inst_pin` / `find_pin` | resolve a pin reference you already have |
| `allow_wires`, `distance` | properties controlling wiring and spacing |
| `set_distance_from_preferences` | take spacing from the design preferences |
| `save_design` | write it out |
| `build_schematic` / `build_layout` | **static**: `build_*(design_id, *, overwrite=False)` |

## Before you build anything

A workspace has to be open, and `create_workspace` does not open one — see
`docs:getting-started/execution-modes`. Then decide the units module deliberately: `db` is
pre-imported as `db_uu` (user units); `db_dbu` (database units) is a different module and is
not interchangeable at the type level.

## Practical notes

* **Build, then read back.** After `save_design()`, re-read the design (`find_instance`, or
  iterate `db_uu.InstanceIter` over the `Design`) instead of trusting that the calls
  succeeded — a silently skipped instance is much cheaper to catch here than downstream.
* **`overwrite` is keyword-only** on the static `build_schematic` / `build_layout`. Passing it
  positionally is a `TypeError`, not an overwrite.
* **`experimental` means exactly that.** These APIs can change shape between releases — and
  they do appear and disappear: `DesignBuilder` itself is 2027 and up, absent from 2026. When
  the task can be done with the stable `db_uu` surface (`create_schematic`, `Instance.create`),
  prefer that and keep `DesignBuilder` for the connectivity-driven parts.
* **Attached sessions block the UI** while the build runs, and the build cannot be
  interrupted — batch the work into one call.

Related: `docs:pydocs/concepts/workspace_elements.html`, `docs:getting-started/execution-modes`.

## A smoke test that really runs

This is the part that was executed against a live ADS session (tools/check_guide_examples.py
gates every block in this page), so it is safe to paste:

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import os
import shutil
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

WRK = f"{SCRATCH}/design_builder_smoke_wrk"           # workspace paths end in _wrk
LIB_DIR = f"{SCRATCH}/design_builder_probe_lib"
shutil.rmtree(WRK, ignore_errors=True)          # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIB_DIR, ignore_errors=True)

de.create_workspace(WRK)                        # must not exist yet
ws = de.open_workspace(WRK)                     # ...and still has to be opened
de.create_new_library("probe_lib", LIB_DIR)     # (name, path); writable by default
if not de.library_is_open("probe_lib"):
    ws.open_library("probe_lib")

design = db.create_schematic("probe_lib:smoke_sch:ads_schematic")
print(type(design).__name__, design)            # Design <Design "probe_lib:smoke_sch:...">
```

Note what is *not* here:

* **No `try/except Exception` around the calls.** `de.open_workspace` on a missing workspace
  raises `RuntimeError`, not `FileNotFoundError`, and `open_library` is a method on the
  workspace object — a bare `except Exception` makes a wrong name disappear silently, for the
  reader and for the gate alike.
* **No `LibraryMode.READ_WRITE`.** That constant does not exist: `LibraryMode` has
  `READ_ONLY`, `SHARED`, `NON_SHARED`, `UNKNOWN` only, in the docs and at runtime alike. (Two
  official pages name `de.LibraryMode.READ_WRITE`; measured against a live session it raises
  `AttributeError`, so we do not repeat it.) `create_new_library` gives you a writable library
  without any mode argument.
* The two `rmtree` calls make the block re-runnable; they delete only the scratch paths above.

Read it back rather than trusting the call: `find_instance` and `db_uu.InstanceIter` are the
stable way to confirm what the design actually contains.
