# Component Discovery

"Where is this component?" is four different questions in the data model, and each has its own
failure message: is the **workspace** open, is the **library** open (and writable), does the
**cell** exist, and does the **view** you asked for exist. Measured strings below come from a live
session with the standard libraries loaded.

## The shape of a component name

A component is a `lib:cell:view` triple. `db.create_schematic`, `db.open_design` and
`db.Instance.create` all take it either as `"lib:cell:view"` or as `("lib", "cell", "view")` — the
dotted `"lib.cell.view"` form is not one of the accepted spellings and comes back as
`TypeError: The "view" argument must be specified.`

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil

import keysight.ads.de as de
from keysight.ads.de import db_uu as db

WRK = f"{SCRATCH}/ads_guide_cmp_wrk"                    # paths are inside the newly allocated SCRATCH directory
LIB = f"{SCRATCH}/ads_guide_cmp_lib"

print("before      :", de.workspace_is_open(), end=" ")
try:
    de.active_workspace()                          # the call that asks the question
except RuntimeError as exc:                        # named: the "nothing attached" case
    print("|", exc)
else:
    print("| a workspace was already open")

shutil.rmtree(WRK, ignore_errors=True)
shutil.rmtree(LIB, ignore_errors=True)
de.create_workspace(WRK)                           # created is not opened
de.open_workspace(WRK, force=True)                 # force: closes scratch from an earlier run
de.create_new_library("cmp_lib", LIB)              # (name, path) — writable, no mode argument

design = db.create_schematic("cmp_lib:sch:ads_schematic")
db.Instance.create(design, ("ads_rflib", "R"), (0.0, 0.0))
print("workspace   :", de.active_workspace().path)
print("libraries   :", len(de.active_workspace().library_names), "open writable:",
      sorted(de.get_open_writable_library_names()))
```

`RuntimeError: No workspace is open.` is raised by `de.active_workspace()` (and by
`de.close_workspace()`) until `de.open_workspace(path)` has succeeded — `de.create_workspace(path)`
only builds the tree on disk. Test with `de.workspace_is_open()` rather than catching; see
`docs:troubleshooting/workspace-errors` for the three ways the path itself goes wrong.

A fresh workspace already knows about the standard libraries (measured: 22 names including
`ads_rflib`, `ads_sources`, `ads_simulation`, `ads_behavioral`), and only the libraries you created
are writable — measured `['cmp_lib']`.

## Is the library open, and is it writable?

Three different states, three different calls — measured against the standard `ads_rflib`:

| call | measured result |
|---|---|
| `de.library_is_open("ads_rflib")` | `True` |
| `de.library_is_read_only("ads_rflib")` | `True` — open, but you cannot write into it |
| `de.get_open_library("nope")` | `RuntimeError: Failed to get data for library "nope".  The library is not open.` |
| `de.get_path_to_open_library("cmp_lib")` | `PosixPath('/tmp/ads_guide_cmp_lib')` |

```python
import keysight.ads.de as de

print("ads_rflib:", de.library_is_open("ads_rflib"), "read-only:", de.library_is_read_only("ads_rflib"))
lib = de.get_open_library("ads_rflib")
print("path     :", lib.lib_path, "writable:", lib.is_writable)
try:
    de.get_open_library("no_such_lib")
except RuntimeError as exc:                        # named: the "known but not open" case
    print("get_open_library ->", exc)
```

A library the workspace knows but has not opened is opened with the **method on the workspace**
(`de.Workspace.open_library(lib_name, lib_path=None, mode=…)`); there is no module-level
`de.open_library` — that name does not exist.

## `RuntimeError: View "ads_rflib:R:schematic" does not exist`

**Symptom:** you found the part, you spelled the library and cell right, and the view is wrong.

**Cause:** most schematic components do not have a `schematic` view. The measurement for the
resistor `ads_rflib:R` is:

```text
views               : ['symbol', 'layout']
view_type_name      : ['schematicSymbol', 'maskLayout']
cellview_exists(…, 'symbol')        : True
cellview_exists(…, 'schematic')     : False
cellview_exists(…, 'ads_schematic') : False
```

The schematic-side view of a **component** is `symbol`; `ads_schematic` is the view for a design
**you** draw. That is also why `db.Instance.create(design, ("ads_rflib", "R"), …)` resolves to
`ads_rflib:R:symbol` — you can read it back off the instance:

```python
from keysight.ads.de import db_uu as db

design = db.open_design("cmp_lib:sch:ads_schematic")
for inst in db.InstanceIter(design):
    print(inst.inst_name, "|", inst.master_lcv_name, "|", inst.master_cell)
```

**Fix:** list the views instead of guessing them, and use `de.cellview_exists` when you only need a
yes/no:

```python
import keysight.ads.de as de

lib = de.get_open_library("ads_rflib")
cell = lib.cell("R")
print("views    :", [v.view_name for v in cell.views])
print("exists   :", cell.view_exists("symbol"), de.cellview_exists("ads_rflib", "R", "symbol"))
print("as design:", db.open_design(("ads_rflib", "R", "symbol")))
```

## `RuntimeError: Could not find cell "X" in library "Y".`

Raised by `Library.cell`, and by placement when the master name is wrong. Two measured variants:

| call | measured error |
|---|---|
| `lib.cell("NOT_A_CELL")` | `RuntimeError: Could not find cell "NOT_A_CELL" in library "ads_rflib".` |
| `db.Instance.create(design, ("ads_rflib", "NOT_A_PART"), (0.0, 0.0))` | the same message — the master is resolved before anything is written |
| `db.Instance.create(design, "ads_rflib.R", (0.0, 0.0))` | `RuntimeError: "" is not the name of an open library.` — the dotted form parses as `"":'R'`, it is not a shorthand |

**Fix:** test with the non-raising lookups, and enumerate when the name is only approximately
known. `Library.get_cell_if_exists` returns `None`; `Library.cell_exists` returns `bool`; a cell
collection is iterated with `cell_name`:

```python
import keysight.ads.de as de

lib = de.get_open_library("ads_rflib")
print("get_cell_if_exists:", lib.get_cell_if_exists("NOT_A_CELL"))
print("cell_exists       :", lib.cell_exists("R"), lib.cell_exists("NOT_A_CELL"))
names = sorted(c.cell_name for c in lib.cells)
print("cells in library  :", len(names), "first:", names[:6])
print("starts with 'ADS' :", [n for n in names if n.startswith("ADS")][:6])
```

`de.design_exists` is the whole-triple version of the same test, and its keys are exactly `lib`,
`cell`, `view`:

```python
import keysight.ads.de as de

print(de.design_exists({"lib": "ads_rflib", "cell": "R", "view": "symbol"}))
try:
    de.design_exists({"library_name": "ads_rflib", "cell_name": "R", "view_name": "symbol"})
except TypeError as exc:                           # named: the wrong-keys case
    print("design_exists -> TypeError:", exc)
```

Measured: `True`, then `TypeError: CellviewRef.__init__() got an unexpected keyword argument
'library_name'`.

## `RuntimeError: Cell "X" does not have CDF.`

**Symptom:** you reach for the component definition (parameters, form, simulation info) and the
CDF call throws — even for a cell you just placed.

**Cause:** CDF is optional metadata. Measured across the shipped libraries
(`ads_rflib`, `ads_simulation`, `ads_sources`, `ads_behavioral`, `ads_tlines`, `ads_common_cmps`)
`find_library_cdf` returns `None` for every one, and `cell_cdf` on a plain cell raises:

```python
from keysight.ads.de.experimental import cdf

import keysight.ads.de as de

lib = de.get_open_library("ads_rflib")
print("find_library_cdf :", cdf.find_library_cdf(lib))
print("find_cell_cdf(R) :", cdf.find_cell_cdf(lib, "R"))

mine = de.get_open_library("cmp_lib")
try:
    cdf.cell_cdf(mine, "sch")                       # raises when there is no CDF
except RuntimeError as exc:                         # named: this is the "no CDF" case
    print("cell_cdf        ->", exc)
print("find_cell_cdf    :", cdf.find_cell_cdf(mine, "sch"))
```

**Fix:** use the `find_*` form whenever you are *asking whether* a CDF exists — it returns `None`
instead of raising — and keep `cell_cdf` / `library_cdf` for the point where you already know it is
there. The same rule is worth applying to `de.design_exists` vs `db.open_design` above.

These members live in `keysight.ads.de.experimental.cdf`, and "experimental" is load-bearing: the
wider `experimental` module changes shape between releases. `keysight.ads.de.experimental.DesignBuilder`
has no row at all in the 2026 corpus and appears only in 2027, and the config-view helpers
`keysight.ads.de.experimental.create_config_view` / `keysight.ads.de.experimental.open_config_view`
have rows in 2027 but none in 2026 — so check `search_docs` for the version you are on before
building on any of them.

## Where does a component physically live?

Libraries can carry Python/AEL modules next to the cells. The two lookups hand you namespace
modules whose search path *is* the directory on disk — measured for the standard library and for the
scratch library this page created:

```python
import keysight.ads.de as de

print(de.get_library_module("ads_rflib"))
print(de.get_cell_module("ads_rflib", "R"))
print(de.get_path_to_open_library("cmp_lib"))
```

A `None`-looking module is not an error: these are namespace packages over `…/ads_rflib` and
`…/ads_rflib/%R`, and their presence is how you find AEL-defined components without scraping the
filesystem yourself.

## Practical rules

* **Ask in order**: `de.workspace_is_open()` → `de.library_is_open` / `de.library_is_read_only` →
  `lib.get_cell_if_exists` → `de.cellview_exists`. Each step has a cheap, non-raising test.
* **Component view is `symbol`, your own drawing is `ads_schematic`.** When in doubt print
  `[v.view_name for v in cell.views]`.
* **`find_*`/`*_exists` to test, plain getters to use.** The raising forms tell you *why* when you
  already believe the answer should be yes.
* **Read back what you placed**: `db.find_instance(design, "R1")` returns `None` for a name that is
  not there (measured), and `inst.master_lcv_name` shows the view the master really resolved to.

Related: `docs:api/keysight.ads.de.Library`, `docs:api/keysight.ads.de.Cell`,
`docs:api/keysight.ads.de.experimental.cdf`, `docs:design/design-builder`,
`docs:troubleshooting/workspace-errors`.
