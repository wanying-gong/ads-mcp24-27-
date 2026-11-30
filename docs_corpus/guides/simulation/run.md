# Running a simulation from a script

The scripted way to run a circuit simulation is `keysight.edatoolbox`: it takes a netlist and an
output directory and leaves a dataset behind. It works headless — no design window, no AEL context.

## Run a netlist you generated

Getting the netlist is the part with real prerequisites — see `docs:simulation/setup`: the design has
to contain instances of components that have item definitions, from a library that is open. Once you
have the text, running it is one call:

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import pathlib
import shutil
from keysight.edatoolbox.ads import CircuitSimulator

OUT = pathlib.Path(f"{SCRATCH}/sim_run_out")
shutil.rmtree(OUT, ignore_errors=True)              # paths are inside the newly allocated SCRATCH directory
OUT.mkdir(parents=True)

sim = CircuitSimulator()                            # (hpeesof_dir=None) — found from the environment
print(type(sim).__name__, sim is not None)
```

The call that consumes the netlist, with the signature as both corpora document it:

```python manual
sim.run_netlist(netlist, output_dir=str(OUT))       # netlist text, not a path
# run_netlist(netlist, output_dir, working_dir=None, output_file=None, netlist_file=None,
#             rel_data_dir=None, dataset_name=None, verilog_dir=None, pdk_dirs=None, extra_args=None)
```

It is a shape sketch because it only does something with a netlist taken from a real design; feeding
it the netlist of a hand-built empty cell is the failure documented in `docs:simulation/setup`.

* `__init__(hpeesof_dir=None)` — pass the install root explicitly if `HPEESOF_DIR` is not set.
* `run(commandline, working_dir=None)` — run the simulator as a command line.

## What the GUI-only path looks like, and why it is not run here

Anything reached through `ael.call` needs a live design window, so these lines belong in a headed
session attached to a running ADS — not in a headless script:

```python manual
import keysight.ads.ael as ael
show_context = getattr(ael.call, "de_show_context_in_new_window")   # needs a GUI
show_context(design)
```

That is a shape sketch of the call, not something this gate executes: `keysight.ads.ael.call` exists
in both corpora we ship, but the individual AEL function names are **not rows** in either corpus
(AEL functions are documented separately from the Python API), so the function is looked up by name
here rather than written as an attribute the corpora do not document. With no window open there is
no context to show, and the call cannot succeed anyway.
See `docs:getting-started/ael-bridge` for what `ael.call` can do and
`docs:getting-started/execution-modes` for which APIs need a GUI.

## Failure modes worth knowing

* **Empty netlist.** An empty or trivial netlist means the design was never saved or has no
  components — `generate_netlist()` reflects saved state, so save first.
* **No output directory contents.** `run_netlist` writes into `output_dir`; if it is empty the run
  did not reach the solver. Check the simulator's own log rather than assuming success: the call
  returning is not by itself proof that a dataset was produced. Look for the dataset file before
  you parse it.
* **PDK / model paths.** Model libraries referenced by name resolve against the workspace and
  `pdk_dirs`; a component that resolves in the GUI can fail here if it came from a library that was
  open only in the session.

Related: `docs:simulation/setup`, `docs:simulation/results`, `docs:troubleshooting/simulation-errors`.
