# Instances

An **instance** is one placement of a master cellview inside a design: the resistor you drop into a
schematic is an `Instance` whose master is `ads_rflib:R:symbol`. This page is the instance
lifecycle on the stable `keysight.ads.de.db_uu` surface (the module the rest of the corpus calls
`db`) — find one by name, walk every instance in a design, place a new one, change its parameters
and placement, rename it, delete it — plus the exact shape of the errors when a name does not
resolve. Schematic and layout use the same calls; section 8 runs the layout case. Every name here
resolves in **both** locally built, tested corpora (`corpus/650.shp` = ADS 2027, `corpus/641.update2.1` = ADS
2026), so nothing on the page is version-scoped.

Two facts explain most of the surprises: a name is unique **inside one design**, not globally, so
every lookup takes the design as its first argument; and edits live in memory until
`Design.save_design()` — `de.close_workspace()` closes modified files *without saving*. The blocks
below run in order in one ADS session and share names, the way a reader following the page would, and
every path they touch is unique to the run and deleted by the last block.

## 1. Something to work on

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import os
import shutil

import keysight.ads.de as de
from keysight.ads.de import db_uu as db

TAG = "inst" + "".join(chr(ord("a") + int(d)) for d in f"{os.getpid():05d}")
WRK = f"{SCRATCH}/{TAG}_wrk"                            # workspace directories end in _wrk
LIBDIR = f"{SCRATCH}/{TAG}_lib"
LIB = f"{TAG}_lib"
shutil.rmtree(WRK, ignore_errors=True)             # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIBDIR, ignore_errors=True)

de.create_workspace(WRK)
ws = de.open_workspace(WRK)                        # creating is not opening
de.create_new_library(LIB, LIBDIR)                 # writable, no mode argument

design = db.create_schematic(f"{LIB}:if_amp:ads_schematic")
R = ("ads_rflib", "R", "symbol")                   # master = (library, cell, view)
r1 = db.Instance.create(design, R, (0.0, 0.0), name="R1")
r2 = db.Instance.create(design, R, (2.0, 0.0), name="R2")
r3 = design.add_instance(R, (4.0, 0.0), name="R3", angle=90.0)
print("names   :", sorted(design.instances.keys()))
print("one of  :", r1, "| master:", r1.master, "| origin:", r1.origin)
```

Measured output of the last two lines: `['R1', 'R2', 'R3']`, then
`<ScalarInst "R1"> | <Design "ads_rflib:R:symbol"> | PointF(x=0.0, y=0.0)`. A plain `R` comes back as
a `ScalarInst`, a subclass of `keysight.ads.de.db_uu.Instance`, so everything documented there is
available; `origin` is a `keysight.ads.de.PointF` — read `.x` / `.y`, and note that
`tuple(inst.origin)` raises `TypeError: 'PointF' object is not iterable`.

## 2. Find one instance by name

Four lookups, three behaviours. Use the one whose failure mode matches what your code does next.

| call | hit | miss |
|---|---|---|
| `db.find_instance(design, name)` | `Instance` | `None` |
| `Design.find_instance(name)` | `Instance` | `None` |
| `Design.get_instance(name)` | `Instance` | raises `RuntimeError` |
| `Design.instances[name]` | `Instance` | raises `KeyError` |
| `Design.instances.get(name)` | `Instance` | `None` |

```python
hit = db.find_instance(design, "R1")
print("find_instance hit:", hit, "| inst_name:", hit.inst_name)
print("find_instance miss:", db.find_instance(design, "R9"))        # None, and no exception
print("design.find_instance miss:", design.find_instance("R9"))     # None as well
print("get_instance hit:", design.get_instance("R2").inst_name, "| by key:", design.instances["R2"].inst_name)
print("get(miss):", design.instances.get("R9"), "| 'R1' in instances:", "R1" in design.instances)
print("lower case 'r1':", db.find_instance(design, "r1"))           # names are case sensitive
try:
    design.get_instance("R9")
except RuntimeError as exc:
    print("get_instance miss ->", type(exc).__name__ + ":", exc)
try:
    design.instances["R9"]
except KeyError as exc:
    print("instances[miss]   ->", type(exc).__name__ + ":", exc)
```

Measured, verbatim: `RuntimeError: Design "<lib>:if_amp:ads_schematic" has no instance "R9".` and
`KeyError: 'Cannot find item matching key: "R9".'` — both printed by the block above.

Measured edges: `db.find_instance(design, None)` raises `TypeError: find_instance(): incompatible
function arguments …` (a miss is `None`, a wrong *type* is an exception); `" R1"` and `""` return
`None` — no trimming, no fuzzy match, so `name.strip()` anything from a file; and a name where a
`Design` is wanted raises `AttributeError: 'str' object has no attribute '_impl'`. Compare designs
with `==`, not `is` (measured: `inst.parent == design` is `True`, `inst.parent is design` is `False`).

There is no wildcard or regex lookup for instances — no `find_instances` and no pattern argument
anywhere in `keysight.ads.de.db_uu`, in either corpus. Filter `Design.instances` yourself, as
section 3 does.

## 3. Walk every instance in a design

Two containers: `Design.instances` is a name-and-index collection
(a `keysight.ads.de._nameditemcollection.NamedItemCollection`); `db.InstanceIter` is a one-shot
iterator with region and content filters.

```python
print("len:", len(design.instances), "| keys:", list(design.instances.keys()))
for inst in design.instances:
    print(f"  {inst.inst_name:6s} {inst.component_name:16s} {inst.orient.name:4s} "
          f"({inst.origin.x}, {inst.origin.y}) master={inst.master}")
print("by index:", design.instances[0].inst_name, design.instances[-1].inst_name,
      "| by name:", design.instances["R1"].inst_name, "| count(obj):", design.instances.count(r1))
print("items():", [(k, v.inst_name) for k, v in design.instances.items()])
print("InstanceIter:", [i.inst_name for i in db.InstanceIter(design)],
      "| next():", next(iter(db.InstanceIter(design))).inst_name)
print("iterators are independent:", len(list(db.InstanceIter(design))) == len(list(db.InstanceIter(design))))
window = db.InstanceIter(design)
window.limit_region(de.BoxF(x1=-1.0, y1=-1.0, x2=3.0, y2=1.0), False)
print("inside the box:", sorted(i.inst_name for i in window))
```

The members of `keysight.ads.de.db_uu.InstanceIter` (`docs:api/keysight.ads.de.db_uu.InstanceIter`):
`__init__(design)` walks every instance placed in the design; `include_pin_insts()` /
`exclude_pin_insts()` control pin instances (in by default); `include_implicit_insts()` adds the
implicit ones, e.g. the bits of a bus instance; `include_composite_children()` /
`exclude_composite_children()` do the same for children of composite objects; `limit_region(region,
allow_intersect)` restricts the walk to a `keysight.ads.de.BoxF`; `design` is the design it walks.

Measured:

* **An `InstanceIter` is single-pass** — iterate it to the end and iterating it again yields
  nothing; build a fresh one per pass. `design.instances` is re-iterable.
* `limit_region` filters on the instance **bbox**, not the origin, so `allow_intersect` decides the
  borderline cases; `de.BoxF` is keyword-only, a plain 4-tuple raises `AttributeError: 'tuple' object
  has no attribute '_impl'`.
* `Design.instances` supports `keys()`, `items()`, `get(key)`, `[name]`, `[index]`, `in`, `len`,
  `count`, `index` — and **not** `names()` or `find(key)`, even though the collection-ABC pages list
  them; the object you get is the smaller `NamedItemCollection`.
* One level deeper inside an instance: `Instance.inst_terms` (keys look like `R1.1`),
  `Instance.get_inst_term_iter()`, `Instance.find_inst_term_numbered(1)`, `Instance.inst_pins`.
  `InstTerm.term_name` raises `RuntimeError: This InstTerm is referenced by number. Use the
  term_number property to access the number.` on numbered pins — branch on `InstTerm.is_numbered`.

```python failing
from keysight.ads.de import db_uu as db

db.InstanceIter("if_amp:ads_schematic")        # a string is not a Design
```

Measured: `AttributeError: 'str' object has no attribute '_impl'` — the DE layer's generic "that was
not the object I expected" failure, which does not name the argument.

## 4. Place instances

Seven documented ways to place one object; the block below executed all of them.

| call | master type | picks the name? |
|---|---|---|
| `db.Instance.create(design, master, origin, *, name='', angle=0.0, mirror=MirrorType.NONE, ads_annot=None)` | `CellviewRefLike` | yes, `name=` |
| `Design.add_instance(master, origin, *, angle=None, mirror=None, ads_annot=None)` | `ItemInfo` (a 3-tuple works) | yes, `name=` |
| `db.Instance.create_from_item(design, item, origin, *, angle=0.0, mirror=…, ads_annot=None)`, or `ItemInfo.create_new_instance(location, auto_connect=False)` | `ItemInfo` | no — auto name |
| `Design.add_array_instance(master, origin, spacing, rows, cols, *, name=None, …)` | `CellviewRefLike` | optional |
| `Design.add_var_instance(origin, name=None)`, `DesignEditor.copy(objects, destination, *, reference=None, angle=None, mirror=None)` | — | optional / auto |

```python
from keysight.ads.de import PointF
from keysight.ads.de._pde.db import MirrorType

cap = db.Instance.create(design, "ads_rflib:C:symbol", (6.0, 0.0), name="C1")   # "lib:cell:view" too
mirrored = db.Instance.create(design, R, PointF(8.0, 0.0), name="R_M", mirror=MirrorType.MIRROR_X)
turned = db.Instance.create(design, R, (9.0, 0.0), name="R_T", angle=90.0)
auto = db.Instance.create(design, R, (10.0, 0.0))                                # name chosen for you
item = de.ItemInfo.for_placement(design, R)                                      # an ItemInfo master
from_item = db.Instance.create_from_item(design, item, (12.0, 0.0))
placed = item.create_new_instance((13.0, 0.0))
print("placed:", cap.inst_name, mirrored.inst_name, turned.inst_name, auto.inst_name,
      from_item.inst_name, placed.inst_name, "| orient:", mirrored.orient, turned.orient)
print("array:", design.add_array_instance(R, (14.0, 0.0), (1.0, 1.0), 2, 2, name="ARR1"),
      "| var:", design.add_var_instance((20.0, 0.0), name="VAR1").inst_name)
design.edit.copy(design.get_instance("R1"), (0.0, 5.0))     # duplicates the parameters too
print("all   :", sorted(design.instances.keys()))
```

Measured from that block: `mirror=MirrorType.MIRROR_X` gives `<Orientation.MX: 6>`, `angle=90.0` gives
`<Orientation.R90: 1>` (`-90.0` gives `R270`), the un-named instance came back as the next free `R<n>`,
the array is an `ArrayInst`, and the copy carried `R1`'s parameters.

**The master argument is where the errors are.** `CellviewRefLike` accepts the 3-tuple and the
`lib:cell:view` string — not dots. Measured against `ads_rflib`:

| `master` | measured result |
|---|---|
| `("ads_rflib", "R", "symbol")` / `"ads_rflib:R:symbol"` | works |
| `("no_such_lib", "R", "symbol")` | `RuntimeError: "no_such_lib" is not the name of an open library.` |
| `("ads_rflib", "no_such_cell", "symbol")` | `RuntimeError: Could not find cell "no_such_cell" in library "ads_rflib".` |
| `("ads_rflib", "R", "no_such_view")` | `RuntimeError: Cell "R" in library "ads_rflib" does not have a view "no_such_view".` |
| `"ads_rflib.R.symbol"` | `RuntimeError: "" is not the name of an open library.` — the dotted form is parsed as an empty library |

The component-side view is `symbol`, which is why masters are `("ads_rflib", "R", "symbol")` while
the designs you draw are `ads_schematic` (`docs:troubleshooting/component-discovery`).

Naming rules, measured: omit `name=` and ADS takes the next free `<cell><n>` in that design, which is
fine for throwaways and not fine for a script that has to find the instance again; re-using a name is
a hard error (`RuntimeError: Instance with name 'R1' already exists.`); ADS validates some characters
and not others — `name="R 7"` raises `RuntimeError: Invalid character ' ' in input name: R 7.` while
`name="1bad!"` was **accepted**, so keep to `[A-Za-z][A-Za-z0-9_]*`; `angle=45.0` on a symbol with 90°
steps prints `Warning: ... does not support non-90 degree rotation.` and leaves `orient` at `R0`
without raising, so read `inst.orient` back; and `mirror=` wants the enum, not its name —
`mirror="MIRROR_X"` raises `RuntimeError: MirrorType has no value: "MIRROR_X".`

## 5. Change an instance

Parameters, placement and simulation state are three separate surfaces.

```python
target = design.get_instance("R1")
print("parameters:", len(target.parameters), list(target.parameters.keys())[:4], "| R =",
      target.parameters["R"].value)
target.parameters["R"].value = "330 Ohm"
print("R now =", target.parameters["R"].value, "| display_value =", target.parameters["R"].display_value,
      "| find('NOPE') =", target.parameters.find("NOPE"))
try:
    target.parameters["NOPE"]
except KeyError as exc:
    print('parameters["NOPE"]  ->', type(exc).__name__ + ":", exc)
target.move((0.0, 1.0))                                  # relative offset; origin has no setter
print("origin:", target.origin, "| x =", target.origin.x, "| bbox =", target.bbox)
target.orient = "R90"
print("orient:", target.orient)
target.deactivate()
print("is_deactivated:", target.is_deactivated)
target.activate()
print("after activate:", target.is_deactivated)
print("props:", type(target.props).__name__, "| find_prop('Substrate') =",
      target.find_prop("Substrate"), "| is_var_instance:", target.is_var_instance)
```

* **Parameters.** `Instance.parameters` is a `ParamBaseCollection`; read `["R"].value` (a string,
  exactly as it appears on the schematic), write by assigning to `.value`. `parameters[key]` raises
  `KeyError: 'Cannot find item named: "NOPE".'` while `parameters.find(key)` returns `None`. The other
  two collections are not parameters: `Instance.props` / `Instance.find_prop(name)` are cellview
  *properties* (on a resistor `find_prop` returns `None`), and `Instance.vars` is for VAR instances —
  measured on a resistor it raised `AssertionError`, so check `Instance.is_var_instance` first.
* **Placement.** `Instance.move(offset)` is the only movement call on the object; `origin` has no
  setter (`AttributeError: property 'origin' of 'ScalarInst' object has no setter`) while `orient`
  takes an orientation name or a `keysight.ads.de._pde.db.Orientation` member. For rotation about a
  point use `DesignEditor.move(objects, offset, …)` / `DesignEditor.rotate(objects, angle,
  center=…)`; `Instance.move_annotation(offset)` moves the label, and `Design.set_origin` moves the
  *design* origin, not an instance's.
* **Simulation state.** `Instance.deactivate()` keeps the object but drops it from the netlist
  (`is_deactivated` → `True`); `activate()` restores it and `deactivate_and_short()` also shorts the
  pins (`is_shorted`). Re-creating after a delete loses parameters; deactivating does not.
* **Read it back, then save.** All of these return `None` on success, so a silent no-op is only
  visible by re-reading `.parameters["R"].value`, `.origin`, `.orient`; and `Design.save_design()` is
  what makes it survive — section 9 measures what happens when you forget it.

## 6. Rename an instance

There is no rename API; what there is, is `Instance.name` — a writable property whose assignment
renames the instance inside the design, reflected in `Design.instances`, in `find_instance` and, after
`save_design()`, on disk.

```python
rename_me = design.get_instance("R3")
print("before:", rename_me.inst_name, "|", sorted(design.instances.keys()))
rename_me.name = "R_LOAD"                                # the route that works
print("after :", rename_me.inst_name, "|", sorted(design.instances.keys()))
print("by new name:", design.find_instance("R_LOAD"), "| by old name:", design.find_instance("R3"))
print("rename-shaped attributes on the object:", [a for a in dir(rename_me) if "renam" in a.lower()])
try:
    rename_me.inst_name = "R_NOPE"
except AttributeError as exc:
    print("inst_name = ... ->", type(exc).__name__ + ":", exc)
print("save:", design.save_design())
```

Measured: the key list goes `['R1', 'R2', 'R3', …]` → `['R1', 'R2', 'R_LOAD', …]`, the new name finds
the object, the old name returns `None`, the `dir()` scan prints `[]`, and the alias assignment raises
`AttributeError: property 'inst_name' of 'ScalarInst' object has no setter`. The official page
(`docs:api/keysight.ads.de.db_uu.Instance`) lists both `name` and `inst_name` as `property … : str`
and says nothing about writing to either; only `name` has a setter.

Say the absence out loud, because it is the API: `keysight.ads.de.db_uu.rename_instance` does not
exist, `Design.rename_instance` does not exist, and `Instance` has no `rename*` method in either
corpus — the `rename_term` in `keysight.ads.de.db_uu` belongs to `Term` and renames a *terminal*. The
alternative to `.name` is delete-and-recreate, which loses every parameter and placement edit; and the
assignment does not rewrite net names, wire labels or expressions mentioning the old name.

## 7. Delete instances

```python
db.Instance.create(design, ("ads_rflib", "C", "symbol"), (30.0, 0.0), name="C_DROP1")
db.Instance.create(design, ("ads_rflib", "C", "symbol"), (31.0, 0.0), name="C_DROP2")
victim = design.get_instance("C1")
victim.delete_object()                                   # Instance.delete_object()
print("after delete:", design.find_instance("C1"), "| keys:", sorted(design.instances.keys()))
try:
    design.get_instance("C1")
except RuntimeError as exc:
    print("get_instance ->", type(exc).__name__ + ":", exc)
try:
    victim.origin
except RuntimeError as exc:
    print("stale handle ->", type(exc).__name__ + ":", exc)
caps = [i for i in list(design.instances) if i.component_name == "ads_rflib:C"]
print("batch delete:", [i.inst_name for i in caps])
for cap in caps:
    cap.delete_object()
gone = db.Instance.create(design, R, (33.0, 0.0), name="R_EDITOR")
design.edit.delete(gone)                                 # DesignEditor.delete(objects)
print("keys now:", sorted(design.instances.keys()), "| save:", design.save_design())
```

The delete calls: `Instance.delete_object()` removes one instance, immediately invisible to
`find_instance` and `Design.instances`; `DesignEditor.delete(objects)` (via `Design.edit`) takes one
object or an iterable and leaves the handles as `<ScalarInst expired>`; `Design.clear_design()` empties
the view; `DesignEditor.delete_selected()` needs an attached session; and `Design.instances` has no
`__delitem__`. Three consequences:

* **A deleted `Instance` handle points at dead storage.** Reading it raises `RuntimeError: Internal
  error: Attempt to access deleted object`, writing a parameter raises `RuntimeError: Internal Error
  - No owner for parameters.`, and a second `delete_object()` repeats the first message — keep names,
  not handles, across a delete pass.
* **Filter from a copy** — `[i for i in list(design.instances) if …]` — so the list cannot change
  under the filter.
* **Deleting an instance does not delete the wires that touched it.** Re-read `Design.nets` /
  `InstTerm.net` afterwards, and save before judging the result from another session.

## 8. The same calls in a layout

Layout instances are the same objects and the same API; only the view, and the technology, differ.

```python
layout = db.create_layout(f"{LIB}:if_amp:ads_layout")
lay_inst = db.Instance.create(layout, R, (0.0, 0.0), name="RL1")
print("layout:", layout, "| is_layout:", layout.is_layout, "| unit:", layout.unit_name)
print("instance:", lay_inst, "at", lay_inst.origin, "| parent:", lay_inst.parent)
print("iterate:", [i.inst_name for i in db.InstanceIter(layout)])
print("the name lives in its own design:", db.find_instance(design, "RL1"))
print("save:", layout.save_design())
```

Measured: placing into a brand-new layout with no technology still succeeds and prints a warning to
stdout — `This instance has pins on a layer that is not defined in the technology of "<lib>". You will
not be able connect to these pins. The layer number is: 229` — a warning, not an exception, so
connectivity is silently broken. Give the library a technology first
(`de.Library.create_layout_tech_std_ads(unit_name, dbu_per_uu)`,
`de.Library.create_layout_tech_from_library`, `de.Library.create_layout_tech_from_pdk`;
`docs:technology/layers`); the unit-name string is validated — `"micrometer"` was refused with
`RuntimeError: Invalid userUnitsType name.`

## 9. Save, reopen, and clean up

```python
transient = db.Instance.create(design, R, (40.0, 0.0), name="R_TEMP")     # deliberately not saved
print("in memory:", design.find_instance("R_TEMP") is not None)
de.close_workspace()                    # closes modified files WITHOUT saving
ws = de.open_workspace(WRK)
ws.open_library(LIB, LIBDIR)            # a reopened workspace does not re-open its libraries
again = db.open_design(f"{LIB}:if_amp:ads_schematic")
print("names after reopen:", sorted(again.instances.keys()))
print("unsaved instance survived? ", again.find_instance("R_TEMP") is not None,
      "| saved rename survived?  ", again.find_instance("R_LOAD") is not None,
      "| saved parameter?        ", again.instances["R1"].parameters["R"].value)
de.close_workspace()
shutil.rmtree(WRK, ignore_errors=True)
shutil.rmtree(LIBDIR, ignore_errors=True)
print("workspace open after cleanup:", de.workspace_is_open())
```

Measured: `in memory: True`, then after the reopen the unsaved `R_TEMP` is gone, the saved rename to
`R_LOAD` is still there and `R1`'s parameter reads back `330 Ohm`. Two gotchas in one block:
`close_workspace()` discards unsaved work silently, and `open_workspace()` does not re-open the
libraries a previous session had opened — until `ws.open_library(LIB, LIBDIR)` every design call fails
with `RuntimeError: Failed to get data for library "<lib>".  The library is not open.`
(`docs:troubleshooting/workspace-errors`).

`db.open_design(name)` also came back read-only (its documented default is `READ_ONLY`), and on such a
design the writes are *not* refused: `parameters["R"].value = …`, `delete_object()` and `inst.name = …`
all "succeed", with the failure arriving at `save_design()` as `RuntimeError: Attempt to save a
read-only design.` Check `de.Library.is_writable` first, or work on the `Design` from
`db.create_schematic` / `db.create_layout`.

## Error catalogue

Every row was produced by the call in the left column in a clean headless ADS 2027 session.

| the call | what you get |
|---|---|
| `db.find_instance(design, "R9")` / `design.find_instance("R9")` | `None` |
| `design.get_instance("R9")` | `RuntimeError: Design "…:if_amp:ads_schematic" has no instance "R9".` |
| `design.instances[7]` | `IndexError: tuple index out of range` |
| `db.Instance.create(design, R, (0, 0), name="R1")` again | `RuntimeError: Instance with name 'R1' already exists.` |
| `db.Instance.create(design, R, (0, 0), name="R 7")` | `RuntimeError: Invalid character ' ' in input name: R 7.` |
| `db.Instance.create(design, R, "0,0")` | `TypeError: Unrecognized argument type "<class 'str'>".` |
| `db.Instance.create(design, R, (0, 0), mirror="MIRROR_X")` | `RuntimeError: MirrorType has no value: "MIRROR_X".` |
| `inst.origin` after `delete_object()` | `RuntimeError: Internal error: Attempt to access deleted object` |
| `db.open_design(name)` then edit, then `save_design()` | `RuntimeError: Attempt to save a read-only design.` |

Related: `docs:design/design-builder` (placing by connectivity instead of by coordinate),
`docs:skills/create-design` (getting the `Design` these calls want),
`docs:design/workspace-and-library` (writable libraries, the one-workspace rule),
`docs:troubleshooting/component-discovery` (finding the master),
`docs:api/keysight.ads.de.db_uu.Instance`, `docs:api/keysight.ads.de.db_uu.Design`.
