# Simulation Errors

This server does not run the simulator — what it gives you is the **design and the netlist the
simulator will be fed**, plus the dataset files it writes back. That is still where most simulation
failures can be caught cheaply: an empty design, a missing simulation controller, pins that were
never wired together, a config view that does not exist, a dataset path that is not a dataset. Every
string below is measured against a live headless session.

## Set-up the rest of the page builds on

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil

import keysight.ads.de as de
from keysight.ads.de import db_uu as db

WRK = f"{SCRATCH}/ads_guide_sim_wrk"                    # paths are inside the newly allocated SCRATCH directory
LIB = f"{SCRATCH}/ads_guide_sim_lib"
shutil.rmtree(WRK, ignore_errors=True)
shutil.rmtree(LIB, ignore_errors=True)

de.create_workspace(WRK)                          # created is not opened
de.open_workspace(WRK, force=True)                # force: closes scratch from an earlier run
de.create_new_library("sim_lib", LIB)             # (name, path) — writable, no mode argument

design = db.create_schematic("sim_lib:sch:ads_schematic")
db.Instance.create(design, ("ads_rflib", "R"), (0.0, 0.0))
db.Instance.create(design, ("ads_rflib", "C"), (150.0, 0.0))
design.save_design()
print("instances :", [i.inst_name for i in db.InstanceIter(design)])
```

Two instances and no wires: that is deliberate, because "the netlist built fine and is still wrong"
is the interesting case (see *Every pin on its own net* below).

## `RuntimeError: … has no instances.`

```python
from keysight.ads.de import db_uu as db

empty = db.create_schematic("sim_lib:nothing:ads_schematic")
try:
    netlist = empty.generate_netlist()              # nothing was ever placed here
except RuntimeError as exc:                         # named: the real reason, from ADS
    print("generate_netlist ->", exc)
```

Measured, exactly:

```text
RuntimeError: Error generating netlist for "sim_lib:nothing:ads_schematic": Failed to create netlist:
The design `sim_lib:nothing:ads_schematic' has no instances.
```

**Cause:** a design was created and the placement loop silently did nothing — an uncommitted
`db.Transaction` is one common way (`docs:troubleshooting/transaction-errors`). **Fix:** count
before you netlist; `len(list(db.InstanceIter(design)))` is the check that costs nothing, and
`db.find_instance(design, "R1")` returning `None` tells you a specific instance never made it.

## Netlist it before you simulate it

`db_uu.Design.generate_netlist()` returns the same text the simulator would be handed, so the
cheapest possible pre-flight is to look at it:

```python
from keysight.ads.de import db_uu as db

design = db.open_design("sim_lib:sch:ads_schematic")
text = design.generate_netlist()
print(text[:300])
print("instance lines:", [ln.split()[0] for ln in text.splitlines() if ln and not ln[0] in "; \n"])
```

Measured output for the set-up design starts with the header (`; Top Design: "sim_lib:sch:…"` and a
`Hierarchy Policy: "Standard"` line), then an `Options …` line, then one line per instance —
`R:R1  N__0 N__1 R=50 Ohm Noise=yes` and `C:C1  N__3 N__2 C=1.0 pF`.

The two calls differ in one way worth memorising:

| call | needs | measured failure when misused |
|---|---|---|
| `design.generate_netlist()` | nothing, or a config view as `lib:cell:view` | `TypeError: The "view" argument must be specified.` when you pass a single string |
| `de.generate_netlist(hierarchy)` | a `DesignHierarchy` from `design.get_hierarchy_for_netlist()` | `TypeError: generate_netlist(): incompatible function arguments.` when you pass the design |

```python
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

design = db.open_design("sim_lib:sch:ads_schematic")
hierarchy = design.get_hierarchy_for_netlist()     # DesignHierarchy, not Design
print("hierarchy :", type(hierarchy).__name__)
print("same text :", de.generate_netlist(hierarchy)[:60])
try:
    de.generate_netlist(design)                    # wrong type on purpose
except TypeError as exc:                            # named: pybind rejected the argument
    print("generate_netlist ->", str(exc).splitlines()[0])
```

## `SweepVar`/`SweepPlan` missing: no simulation controller was placed

**Symptom:** the netlist has every part in it and the run does nothing, or the GUI reports no
simulation setup. There is no error to catch — you have to check for the line you expect.

**Cause:** simulation controllers are ordinary instances from the `ads_simulation` library
(measured: 250 cells, `AC`, `BatchSimController`, `SPICE_SOURCE`-style sources live in
`ads_sources`). If none is placed, nothing asks for a sweep.

**Fix:** place one, then assert on the netlist text instead of trusting the run:

```python
from keysight.ads.de import db_uu as db

design = db.open_design("sim_lib:sch:ads_schematic")
masters = [str(i.master_lcv_name) for i in db.InstanceIter(design)]
print("masters   :", masters)
if not any("ads_simulation:" in m for m in masters):    # idempotent: re-run-safe
    db.Instance.create(design, ("ads_simulation", "AC"), (0.0, 300.0))
    design.save_design()

print("instances :", [i.inst_name for i in db.InstanceIter(design)])
text = design.generate_netlist()
print("has a controller line:", "AC:" in text)
print("has a sweep          :", "SweepPlan" in text)
```

Measured after placing `AC`: the instance list is `['R1', 'C1', 'AC1']` and the netlist contains
`AC:AC1 CalcNoise=no … SweepVar="freq" SweepPlan="AC1_stim" …` followed by
`SweepPlan: AC1_stim Start=1.0 GHz Stop=10.0`. Check for those substrings in CI; it catches the
"design builds, simulation does nothing" class for the price of one string test.

## Every pin on its own net

**Symptom:** the netlist is produced, every instance is there, and the simulation results are
nonsense — because nothing is connected. Unwired pins get **one node each**: measured for the
two-instance set-up above, `R1` lands on `N__0`/`N__1` and `C1` on `N__3`/`N__2` — four nets for
four pins, i.e. nothing shared.

**Cause:** no wires, labels or dots were placed. Netlisting does not complain; it happily emits a
distinct node per pin.

**Fix:** make the shared-node expectation explicit before submitting. The cheap version counts
distinct node tokens against what the design should have:

```python
from keysight.ads.de import db_uu as db

design = db.open_design("sim_lib:sch:ads_schematic")
text = design.generate_netlist()
nodes = {tok for ln in text.splitlines() for tok in ln.split() if tok.startswith("N__")}
print("distinct auto-nodes:", len(nodes), sorted(nodes))
print("instances          :", len(list(db.InstanceIter(design))))
```

If `len(nodes)` is one per pin, connectivity was never placed — fix the build (wires, or
`DesignBuilder.make_connection`, see `docs:design/design-builder`) rather than the simulator
settings.

## `RuntimeError: View "…:my_config" does not exist`

**Cause:** a config view was named that the cell does not have. Config views are views like any
other, so discovery works the same way as for any component (`docs:troubleshooting/component-discovery`):

| call | measured error |
|---|---|
| `de.get_hierarchy_from_config_view(("sim_lib", "sch", "nope_cfg"))` | `RuntimeError: View "sim_lib:sch:nope_cfg" does not exist` |
| `de.get_hierarchy_from_current_expr_context()` in a headless session | `RuntimeError: Cannot get hierarchy, there is no current expression context.` |

The second one is the headless trap: the "current expression context" is what the application sets
up while it evaluates a design. In batch code, build the hierarchy yourself with
`design.get_hierarchy_for_netlist()` and pass that to `de.generate_netlist`.

## `RuntimeError: Failed to create a new local control file for "…"`

The dataset side has its own failures, and the text after the last colon is the diagnosis
(measured):

| call | measured message ends with |
|---|---|
| `dataset.open_dataset_for_reading(<path that is not a dataset>)` | `Cannot read missing VM file.` |
| `dataset.open_dataset_for_read_write(<brand new path>)` | `Cannot read missing VM file.` |
| `dataset.open_dataset_for_reading(<existing but empty directory>)` | `Failed to open internal file.` |
| `dataset.create_dataset(<path left over from an earlier run>)` | `The header of the VM file is dirty.  It is possible the file was not saved properly.` |

**Fix:** `create_dataset` is the only call that *makes* a dataset — the two `open_*` calls are for
something that already exists — and a re-runnable script has to delete its own dataset path first.
A dataset path is not necessarily a directory, so `shutil.rmtree` on its own leaves a leftover
behind, and the next `create_dataset` on that path is the one that fails:

```python
import os
import shutil

import pandas as pd

import keysight.ads.dataset as dataset

PATH = f"{SCRATCH}/ads_guide_sim_ds.aedbs"              # paths are inside the newly allocated SCRATCH directory
if os.path.isdir(PATH):
    shutil.rmtree(PATH)
elif os.path.exists(PATH):
    os.remove(PATH)                                # a leftover dataset may be a plain file

made = dataset.create_dataset(PATH)                # create; do not "open for write"
made.create_varblock_from_dataframe(
    "vb1", pd.DataFrame({"freq": [1.0e9, 2.0e9], "S(1,1)": [0.1, 0.2]}))
print("wrote    :", made.varblock_names, made.path)

again = dataset.open_dataset_for_reading(PATH)     # now this works
print("reopened :", again.varblock_names, "read-only:", again.is_read_only)
print("lookup   :", [b.name for b in again.find_varblocks_with_var_name("freq")])
print("frame    :\n", again.varblocks["vb1"].to_dataframe())
```

The same varblock built in memory, for checking variable names without touching the filesystem
(no path, so nothing to clean up):

```python
import pandas as pd

import keysight.ads.dataset as dataset

made = dataset.create_dataset_in_memory()
block = made.create_varblock_from_dataframe(
    "vb1", pd.DataFrame({"freq": [1.0e9, 2.0e9], "S(1,1)": [0.1, 0.2]}))
print("in memory:", made.is_in_memory_type, made.path, made.varblock_names)
print("ivars    :", [v.name for v in block.ivars], "dvars:", [v.name for v in block.dvars])
```

Measured gotcha worth designing around: the DataFrame **index becomes an independent variable named
`index`**, so `ivars` is `['index']` and `dvars` is `['freq', 'S(1,1)']` for the blocks above. Use
`reset_index()`/`set_index()` deliberately, or your sweeps get a phantom variable; and note that a
reopened dataset is read-only (`is_read_only` is `True`), so append-style edits need a new
`create_dataset`, not an `open`.

```python
import os
import shutil

import keysight.ads.dataset as dataset

MISSING = f"{SCRATCH}/ads_guide_sim_none.aedbs"          # paths are inside the newly allocated SCRATCH directory
if os.path.isdir(MISSING):
    shutil.rmtree(MISSING)
elif os.path.exists(MISSING):
    os.remove(MISSING)
try:
    dataset.open_dataset_for_reading(MISSING)      # nothing there
except RuntimeError as exc:                         # named: the message is the diagnosis
    print("missing dataset ->", str(exc)[:120])
```

## Practical rules

* **Netlist before you simulate.** `design.generate_netlist()` is free and it is exactly what the
  simulator sees; assert on the lines you expect (`R:`, `C:`, `AC:`, `SweepPlan`).
* **Assert on content, not on absence of exceptions.** An empty-design netlist raises; an
  unconnected or unswept design does not.
* **Controllers are instances.** Look for them with `db.InstanceIter` and
  `"ads_simulation:" in str(inst.master_lcv_name)`.
* **One dataset path per run**, created with `create_dataset`, cleaned up by the code that created
  it. `open_dataset_for_read_write` is for existing datasets only.
* **Real runs are a different surface** — `keysight.ads.experimental_simulation.hpc` (jobs,
  resource settings, submission) is its own module; check `search_docs` for it and keep this page's
  checks in front of any submission.

Related: `docs:design/design-builder`, `docs:troubleshooting/component-discovery`,
`docs:troubleshooting/transaction-errors`, `docs:getting-started/execution-modes`.
