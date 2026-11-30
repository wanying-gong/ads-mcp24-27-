# Setting up a simulation from a script

A simulation "setup" in ADS is an object that belongs to a design and is normally created in the
schematic window. The scripting surface that is reliably available in every version we support is
the one that bypasses it: take a design, produce a netlist, and hand that to the circuit simulator
through `keysight.edatoolbox`. That path is what this page gates and executes.

## The netlist path

A `Design` can produce both a hierarchy walk object and a netlist string. Both are documented
members of `keysight.ads.de.db_uu.Design` in the corpora we ship:

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

WRK = f"{SCRATCH}/sim_setup_wrk"                       # workspace paths end in _wrk
LIB = f"{SCRATCH}/sim_setup_lib"
shutil.rmtree(WRK, ignore_errors=True)           # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIB, ignore_errors=True)

de.create_workspace(WRK)                         # must not exist yet
ws = de.open_workspace(WRK)                      # ...and still has to be opened
de.create_new_library("sim_lib", LIB)            # (name, path)
if not de.library_is_open("sim_lib"):
    ws.open_library("sim_lib")

design = db.create_schematic("sim_lib:amp_stage:ads_schematic")   # lib:cell:view
# A netlist needs something to netlist: an empty design is refused, so give it one instance.
db.create_schematic("sim_lib:res_pass:ads_schematic")
inst = db.Instance.create(design, "sim_lib:res_pass:ads_schematic", (0.0, 0.0))

hierarchy = design.get_hierarchy_for_netlist()      # → DesignHierarchy
print(hierarchy.is_valid, hierarchy.design)         # the walk object, not a constructor call
```

`get_hierarchy_for_netlist()` succeeds; turning that into a netlist is where hand-built designs
stop working, because the netlister only accepts instances of components that have item definitions:

```python failing
import tempfile
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
de.create_workspace(f"{SCRATCH}/simulation_failure_wrk")
de.open_workspace(f"{SCRATCH}/simulation_failure_wrk")
de.create_new_library("sim_lib", f"{SCRATCH}/sim_lib")
design = db.create_schematic("sim_lib:amp_stage:ads_schematic")
db.create_schematic("sim_lib:res_pass:ads_schematic")
db.Instance.create(design, "sim_lib:res_pass:ads_schematic", (0.0, 0.0))
netlist = design.generate_netlist()
```

Measured: `RuntimeError: Error generating netlist for "sim_lib:amp_stage:ads_schematic": Failed to
create netlist: There is no netlistable view for instance 'X1' ... The component
'sim_lib:res_pass' has no item definition but has no schematic, layout, or custom view from the
current Hierarchy Policy.` Two consequences for real scripts:

* Instantiate **real components from a library that is open in the workspace**. The master string is
  `lib:cell:view`, and a library that is merely present is not enough — measured, `R:R` raises
  `RuntimeError: "R" is not the name of an open library.`
* An **empty design is refused too**, with `Failed to create netlist: The design ... has no
  instances.` Check that the design has content before asking for a netlist.

`create_netlist()` and `generate_netlist()` are both documented on
`keysight.ads.de.db_uu.Design` and both return a string; `generate_netlist` resolves the hierarchy
and takes an optional `config_view`.

## Do not build a `DesignHierarchy` yourself

The obvious-looking constructor is refused, and the error tells you exactly what to do instead:

```python failing
import tempfile
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
de.create_workspace(f"{SCRATCH}/simulation_failure_wrk")
de.open_workspace(f"{SCRATCH}/simulation_failure_wrk")
de.create_new_library("sim_lib", f"{SCRATCH}/sim_lib")
design = db.create_schematic("sim_lib:amp_stage:ads_schematic")
hierarchy = de.DesignHierarchy(design)
```

Measured: `TypeError: Do not initialize DesignHierarchy directly. Get a DesignHierarchy object
from a function that returns one.` Obtain it from `Design.get_hierarchy_for_netlist()` (above), or
walk it with `DesignHierarchy.traverse_instances(...)`, whose members are documented under
`keysight.ads.de.DesignHierarchy`.

## What about the Nexus route?

Other ADS documentation shows simulation data going through Nexus (`keysight.nexus`,
`keysight.nexus.datastore`, `keysight.nexus.dataframe`). In the installation used to build and
gate these pages, that package is **not importable**, and there is no `api/keysight.nexus/*` page in
the corpora we ship — nor in the official corpus either, which documents Nexus only in prose:

```python failing
import keysight.nexus.datastore
```

Measured: `ModuleNotFoundError: No module named 'keysight.nexus'`. Do not write scripts against it
unless you have confirmed it imports in *your* installation (`python -c "import keysight.nexus"`);
if it does not, use the netlist path above and read results with `keysight.ads.dataset` — see
`docs:simulation/results`.

## Practical notes

* **Run the netlist, then read the dataset.** `keysight.edatoolbox.ads.CircuitSimulator` takes the
  netlist text and an output directory; the results land as a dataset you open with
  `keysight.ads.dataset.open`. See `docs:simulation/run` for the executed version.
* **A setup created in the UI is invisible to `generate_netlist` only if the design was never
  saved.** Save the design before generating, or the netlist reflects the last saved state.
* **Headless is fine here.** Nothing on this path needs a GUI: `de.app` calls do (see
  `docs:getting-started/execution-modes`).

Related: `docs:simulation/run`, `docs:simulation/results`, `docs:design/design-builder`.
