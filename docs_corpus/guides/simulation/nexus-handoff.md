# Handing designs and results to other tools

"Handoff" covers two directions: getting a design *out* of the design environment as something
another process can consume, and getting results *into* a Python data tool. Both have a documented
route that works headless, and one that needs a GUI.

## Design → netlist → simulator → dataset

The chain in full, with the two steps that need a real design marked as such:

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import gc
import pathlib
import shutil
import tempfile
import pandas
import keysight.ads.de as de
from keysight.ads.de import db_uu as db
from keysight.edatoolbox.ads import CircuitSimulator
import keysight.ads.dataset as dataset

WRK = f"{SCRATCH}/handoff_wrk"                            # workspace paths end in _wrk
LIB = f"{SCRATCH}/handoff_lib"
shutil.rmtree(WRK, ignore_errors=True)              # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIB, ignore_errors=True)
DS = pathlib.Path(tempfile.mkdtemp(prefix="ads_mcp_handoff_")) / "results.ds_dir"

de.create_workspace(WRK)
ws = de.open_workspace(WRK)
de.create_new_library("handoff_lib", LIB)           # → Library
if not de.library_is_open("handoff_lib"):
    ws.open_library("handoff_lib")

design = db.create_schematic("handoff_lib:pa_core:ads_schematic")   # lib:cell:view
hierarchy = design.get_hierarchy_for_netlist()                       # → DesignHierarchy
sim = CircuitSimulator()                                             # the handoff worker

ds = dataset.create_dataset(DS)                                      # where results will land
ds.create_varblock_from_dataframe(                                   # a result to read back
    "sweep", pandas.DataFrame({"freq": [1.0e9, 2.0e9], "S21": [0.9, 0.8]}))
print("handoff ready:", type(hierarchy).__name__, type(sim).__name__, ds.path)
del ds
gc.collect()                                        # ADS holds the file until the object dies
reopened = dataset.open(DS)                                          # open(path, mode='r')
print("read back, varblocks:", list(reopened.varblocks))
```

The middle of the chain — turning a design into a netlist and running it — is documented in
`docs:simulation/setup` and `docs:simulation/run`, and it is not executed here because it only works
for a design holding real components: `design.generate_netlist()` on a hand-built cell raises
`RuntimeError: ... has no item definition but has no schematic, layout, or custom view from the
current Hierarchy Policy` (measured). What the gate does execute is everything around it.

Every name above is documented in both corpora we ship: `keysight.ads.de`, `keysight.ads.de.db_uu`,
`keysight.edatoolbox.ads.CircuitSimulator` and `keysight.ads.dataset`.

## The GUI half

Opening something for the user to look at is a different API family, and it needs a window. In a
headed session attached to a running ADS:

```python manual
import keysight.ads.de as de
import keysight.ads.de.app as app
import keysight.ads.ael as ael

win = app.current_window()                          # current_window() → Window | None
open_view = getattr(ael.call, "de_open_custom_view")             # needs a GUI
open_view(design, "report")
```

`keysight.ads.de.app.current_window` and `keysight.ads.ael.call` are documented in both corpora; the two
lines above are a shape sketch and are deliberately not executed by the gate, because with no design
window there is no context to act on. The AEL function itself is fetched by name because AEL function
names are **not rows** in either corpus we ship — they are documented separately from the Python API.
See `docs:getting-started/execution-modes` for which APIs need a session, and
`docs:getting-started/ael-bridge` for `ael.call`.

## What is *not* a handoff route here

`keysight.nexus` appears in other ADS documentation as the way to move results into analysis tools.
In the installation these pages were built against it does not import at all, and no `api/...nexus`
page exists in any corpus we ship:

```python failing
import keysight.nexus
```

Measured: `ModuleNotFoundError: No module named 'keysight.nexus'`. Use `keysight.ads.dataset` and a
DataFrame (see `docs:simulation/results`) unless you have verified Nexus in your own installation.

Related: `docs:simulation/run`, `docs:simulation/results`, `docs:troubleshooting/import-errors`.
