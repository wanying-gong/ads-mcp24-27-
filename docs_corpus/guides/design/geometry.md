# Layout geometry and database units (DBU)

Layout coordinates come in two flavours, and confusing them is the most expensive class of bug in
layout scripting. What you *draw* with is expressed in **user units** (uu): floats, in whatever
unit the design is set to — microns, inches, … What the database *stores* is expressed in
**database units** (dbu): integers on a fixed grid. This page covers the integer side
(`keysight.ads.de.db_dbu.DbBox`), where the dbu ↔ uu factor for a real design comes from, and how
a layer/purpose pair is expressed. Every `keysight.ads.*` name below was matched with an exact
`name = '…'` query in **both** locally built, tested corpora — `corpus/650.shp/index.db` (ADS 2027) and
`corpus/641.update2.1/index.db` (ADS 2026 Update 2.1) — so nothing on this page is version-scoped.

## Which object to reach for

| job | object | coordinates |
|---|---|---|
| draw a rectangle, read a shape's extent | `keysight.ads.de.db_uu.Rect`, `keysight.ads.de.db_uu.Shape.bbox`, `keysight.ads.de.db_uu.Design.bbox` | uu, `float` |
| integer rectangle tests: containment, overlap, degenerate checks | `keysight.ads.de.db_dbu.DbBox` | dbu, `int` |
| an integer point | `keysight.ads.de.PointDBU` | dbu, `int` |
| a point in user units | `keysight.ads.de.PointUU`, `keysight.ads.de.PointF` | uu, `float` |
| a rectangle in user units | `keysight.ads.de.BoxF` (keyword-only corners) | uu, `float` |
| a layer/purpose pair | `keysight.ads.de.db_uu.LayerId` | — |

`DbBox` is the only public class the `db_dbu` namespace has a row for in either corpus; at runtime
`dir()` on that module lists more names, and none of them has a row in either corpus, so this page
uses `db_uu` for everything except `DbBox` itself.

## Rectangle arithmetic without a workspace

`DbBox` needs no workspace, no library and no license — it is plain integer geometry, so it is the
cheapest thing on this page to run and the right place to unit-test your own coordinate maths.
Measured member behaviour, on `keepout = DbBox(0, 0, 1000, 600)`:

| call | measured result | note |
|---|---|---|
| `contains_point(PointDBU(1000, 600))` | `True` | the boundary counts as inside |
| `contains_coordinates(1001, 0)` | `False` | same test, coordinates instead of a point |
| `contains_box(DbBox(10, 10, 200, 200))` | `True` | full containment; an equal box is contained too |
| `contains_box(DbBox(10, 10, 200, 700))` | `False` | |
| `overlaps(DbBox(1000, 0, 2000, 300))` | `True` | sharing an edge already overlaps |
| `overlaps(DbBox(1001, 0, 2000, 300))` | `False` | |
| `has_zero_area`, `is_degenerate` on `DbBox(0, 0, 1000, 0)` | `True`, `False` | flat in one dimension |
| `has_zero_area`, `is_degenerate` on `DbBox(5, 5, 5, 5)` | `True`, `True` | a point box is reported by **both** |
| `DbBox(1000, 600, 0, 0).x1` | `0` | swapped corners are sorted for you |
| `DbBox().x1`, `contains_point(PointDBU(0, 0))`, `== DbBox(0, 0, 0, 0)` | `0`, `False`, `False` | the null box reads 0/0/0/0 but is not a point at the origin, and it contains nothing |

The four `__init__` forms, all measured:

| form | what you get |
|---|---|
| `DbBox(0, 0, 1000, 600)` | four integer coordinates, lower-left then upper-right |
| `DbBox(lower_left=PointDBU(1, 2), upper_right=PointDBU(3, 4))` | two `PointDBU` corners |
| `DbBox(lower_left=PointDBU(7, 7))` | a degenerate box sitting on one point |
| `DbBox()` | the empty/null box |
| `DbBox(0.5, 0.5, 10.5, 20.5)` | `TypeError: __init__(): incompatible constructor arguments.` — dbu really is integer-only |

```python
from keysight.ads.de import PointDBU, dbu
from keysight.ads.de.db_dbu import DbBox

keepout = DbBox(0, 0, 1000, 600)
print(repr(keepout), keepout.lower_left, keepout.upper_right)
print(keepout.contains_point(PointDBU(1000, 600)))            # True  — boundary counts
print(keepout.contains_coordinates(1001, 0))                   # False
print(keepout.contains_box(DbBox(10, 10, 200, 200)))           # True
print(keepout.contains_box(DbBox(10, 10, 200, 700)))           # False
print(keepout.overlaps(DbBox(1000, 0, 2000, 300)))             # True  — touching edges
print(keepout.overlaps(DbBox(1001, 0, 2000, 300)))             # False
print(keepout.has_zero_area, keepout.is_degenerate)            # False False
print(DbBox(0, 0, 1000, 0).has_zero_area, DbBox(0, 0, 1000, 0).is_degenerate)   # True False
print(DbBox(5, 5, 5, 5).has_zero_area, DbBox(5, 5, 5, 5).is_degenerate)         # True True
print(DbBox(1000, 600, 0, 0).x1, DbBox(1000, 600, 0, 0).y1)    # 0 0 — corners sorted
print(DbBox().x1, DbBox().contains_point(PointDBU(0, 0)), DbBox() == DbBox(0, 0, 0, 0))
print(keepout.contains_point(dbu((500, 300))))                 # True — de.dbu() builds the point
```

## Points: `dbu()` and `uu()` retype, they never scale

`keysight.ads.de.dbu` and `keysight.ads.de.uu` (both `arg: Point2d | PointTuple`) only *change the
type* of a point; they do not multiply by anything. Measured: `dbu((3.7, 4.2))` is `PointDBU(3, 4)`
— fractional coordinates are **truncated toward zero**, not rounded — and
`keysight.ads.de.PointDBU.from_point(PointUU(1.9, 2.9))` is `PointDBU(1, 2)`. The sphinx reference
for that class says so directly: `from_point` moves the numeric values into a point of another
class and converts nothing (`doc/python/de/html/pypde/docs/reference/de/_autosummary/`, the
`PointDBU` page). Scaling needs a design; see the next section.

```python
from keysight.ads.de import PointDBU, PointUU, dbu, uu

print(dbu((3.7, 4.2)), uu((3, 4)))               # PointDBU(3, 4) PointUU(3.0, 4.0)
print(dbu((-3.7, -4.2)))                          # PointDBU(-3, -4) — toward zero, not down
print(PointDBU.from_point(PointUU(1.9, 2.9)))     # PointDBU(1, 2) — copies, scales nothing
```

## The dbu ↔ user-unit factor lives on the Design

There is no standalone unit-conversion call: no such function exists under
`keysight.ads.de.db_dbu`, `DbBox.to_boxf` does not exist, and `de.dbu`/`de.uu` (above) scale
nothing. The factor is a property of one design:

| member (all `keysight.ads.de.db_uu.Design`) | type | a fresh `ads_layout` | a fresh `ads_schematic` |
|---|---|---|---|
| `uu_to_dbu_factor` | `int` | `1000` | `160` |
| `dbu_to_uu_factor` | `float` | `0.001` | `0.00625` |
| `uu_to_meter_factor` | `float` | `1e-06` (µm) | `0.0254` (inch) |
| `dbu_to_meter_factor` | `float` | `1e-09` (nm) | `0.00015875` |
| `meter_to_dbu_factor` | `float` | `999999999.9999999` | `6299.212598425196` |
| `uu_to_dbu(arg: PointUU) → PointDBU` | method | scales up | scales up |
| `dbu_to_uu(arg: PointDBU) → PointUU` | method | scales down | scales down |

Two consequences worth internalising: a layout and a schematic do **not** share a grid, and the
factor is not even the same *kind* of unit — so a `PointUU` carried from one design to the other is
meaningless even when the type checks.

Rounding is not the same in both directions. `Design.uu_to_dbu` rounds half away from zero (with
the 1000-per-micron layout grid above, measured: `0.0005 → PointDBU(1, 0)`, `0.0004 →
PointDBU(0, 0)`, `-0.0005 → PointDBU(-1, 0)`), while `de.dbu()` truncates. Only the design's own
method is a legal way to cross the boundary.

The technology also carries a resolution, but it is not the value to trust blindly:
`keysight.ads.de.tech.Tech.dbu_per_uu` and `keysight.ads.de.tech.Tech.user_units` are typed
`int | None` / `str | None` and measure `None` on a library whose technology was never filled in,
while `keysight.ads.de.tech.Tech.actual_dbu_per_uu` and
`keysight.ads.de.tech.Tech.actual_user_units` report the effective `1000` / `'micron'`.
`keysight.ads.de.tech.Tech.dbu_per_uu_sch` is the schematic-side resolution (`160` measured).

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil

import keysight.ads.de as de
from keysight.ads.de import PointUU
from keysight.ads.de import db_uu as db

WRK = f"{SCRATCH}/guide_geometry_wrk"                 # paths are inside the newly allocated SCRATCH directory
LIB_DIR = f"{SCRATCH}/guide_geometry_lib"
for scratch in (WRK, LIB_DIR):
    shutil.rmtree(scratch, ignore_errors=True)

de.create_workspace(WRK)
ws = de.open_workspace(WRK, force=True)
de.create_new_library("geom_lib", LIB_DIR)
if not de.library_is_open("geom_lib"):
    ws.open_library("geom_lib")
lib = de.get_open_library("geom_lib")

print("has_tech:", lib.has_tech)                 # False — a property, not a method
lib.create_layout_tech_std_ads("micron", 1000)   # (unit_name, dbu_per_uu)
print("has_tech:", lib.has_tech)                 # True
technology = lib.tech                             # the Tech object, now that one exists

layout = db.create_layout("geom_lib:patch:ads_layout")
schematic = db.create_schematic("geom_lib:patch:ads_schematic")
print("layout   :", layout.uu_to_dbu_factor, layout.dbu_to_uu_factor, layout.uu_to_meter_factor)
print("schematic:", schematic.uu_to_dbu_factor, schematic.dbu_to_uu_factor, schematic.uu_to_meter_factor)
print("tech     :", technology.dbu_per_uu, technology.actual_dbu_per_uu, technology.actual_user_units)

point = layout.uu_to_dbu(PointUU(2.5, -1.25))
print(point, layout.dbu_to_uu(point), layout.dbu_to_meter_factor)   # PointDBU(2500, -1250) PointUU(2.5, -1.25) 1e-09
print(layout.uu_to_dbu(PointUU(0.0005, 0.0)), layout.uu_to_dbu(PointUU(0.0004, 0.0)))
```

## A layer is a layer/purpose pair

Geometry calls take a `keysight.ads.de.db_uu.LayerId`, which is a layer **number** plus a purpose
**number** — names only ever appear at the moment you build one:

| call (all in both corpora) | measured behaviour |
|---|---|
| `db.LayerId(layer=21, purpose=0)` | `LayerId(21, 0)`; `.layer` → `21`, `.purpose` → `0` |
| `db.LayerId(21).purpose` | `-1` — "no purpose" is `-1`, **not** `0` |
| `db.LayerId.from_name(tech_or_lib_or_design, name, purpose)` | unknown names return `LayerId(0)` instead of raising |
| `db.LayerId.create_layer_id_from_library(library, name, purpose)` | same idea, takes a `Library` object |
| `db.LayerId.create_layer_id_from_library_name(...)` | deprecated: measured `DeprecationWarning: … will be removed in the 2028 release. Use 'from_name' instead.` |
| `keysight.ads.de.db_uu.Design.create_layer_id(name, purpose_name)` | `LayerId(1)` for `("cond", "drawing")` in the standard ADS tech |
| `keysight.ads.de.tech.Tech.find_layer(name)` | `keysight.ads.de.tech.PhysicalLayer` (`number`, `name`, `process_role`), or `None` when the name is unknown |
| `keysight.ads.de.tech.Tech.find_purpose(name)` | a `keysight.ads.de.tech.Purpose` (`number`, `name`, `is_reserved`) |
| `keysight.ads.de.tech.Tech.layer_names()`, `…purpose_names()` | the name lists — the standard ADS tech gave 39 layers (`default`, `cond`, `cond2`, `resi`, …) and purposes `drawing`, `fill`, `slot`, … |

The standard tech's purposes have **negative** numbers (`drawing` = `-1`, `fill` = `-2`, `slot` =
`-3` measured), which is exactly why hard-coding a purpose number is a bad idea and why
`LayerId(21)` silently means `(21, -1)`.

Two traps in the drawing path, both measured: name lookup never complains (`db.LayerId.from_name`
with a nonsense layer name still hands you `LayerId(0)`, which is the legitimate `default`/`drawing`
pair), and `add_rectangle` happily draws on a layer the technology has never heard of —
`db.LayerId(999, 999)` returned a `Rect` without a word. So read the design back with
`keysight.ads.de.db_uu.Design.get_layers()` instead of trusting the call, and convert a shape's
`BoxF` extent to dbu through the design's `uu_to_dbu` (never through `from_point`):

```python
layer_id = db.LayerId(layer=21, purpose=0)
print(layer_id, layer_id.layer, layer_id.purpose)   # LayerId(21, 0) 21 0
print(db.LayerId(21).purpose)                       # -1 — not 0
print(technology.layer_names()[:6], technology.purpose_names()[:4])

cond = technology.find_layer("cond")
print(cond, cond.number, cond.name, cond.process_role)
drawing = technology.find_purpose("drawing")
print(drawing, drawing.number, drawing.name, drawing.is_reserved)
print(technology.find_layer("no_such_layer"))       # None — find_layer does say "not found"

patch = layout.create_layer_id("cond", "drawing")
print(patch, patch.layer, patch.purpose)            # LayerId(1) 1 -1
rect = layout.add_rectangle(patch, de.BoxF(x1=0.0, y1=0.0, x2=10.0, y2=4.0))
print(rect, rect.layer_id, rect.bbox)

lo = layout.uu_to_dbu(de.PointUU(rect.bbox.lower_left.x, rect.bbox.lower_left.y))
hi = layout.uu_to_dbu(de.PointUU(rect.bbox.upper_right.x, rect.bbox.upper_right.y))
box = DbBox(lower_left=lo, upper_right=hi)          # <DbBox 0, 0, 10000, 4000>
print(box, box.contains_point(lo), box.contains_coordinates(10000, 4000), box.has_zero_area)
print(layout.get_layers(), layout.bbox)             # [LayerId(1)] — the read-back

layout.save_design()
de.close_workspace()
for scratch in (WRK, LIB_DIR):
    shutil.rmtree(scratch, ignore_errors=True)
```

## When it goes wrong

**A tuple is not a point.** The rectangle methods want real point objects; the underlying call
reaches for a private accessor and the traceback is cryptic until you have seen it once.

```python failing
from keysight.ads.de.db_dbu import DbBox

box = DbBox(0, 0, 100, 200)
box.contains_point((50, 50))
```

Measured against a live session: `AttributeError: 'tuple' object has no attribute '_get_impl'`.
Build a `keysight.ads.de.PointDBU` (or hand the coordinates to
`keysight.ads.de.db_dbu.DbBox.contains_coordinates`, which takes two `int`s).

Other errors measured on this page:

* `TypeError: __init__(): incompatible constructor arguments.` from `DbBox` with float coordinates
  — dbu coordinates are integers; convert with the design's `uu_to_dbu` first.
* `TypeError: 'bool' object is not callable` from `lib.has_tech()` —
  `keysight.ads.de.Library.has_tech` is a property, read it without parentheses.
* `RuntimeError: Library "geom_lib" has no technology.` from `keysight.ads.de.Library.tech` on a
  library that has no technology. Give the library one first —
  `keysight.ads.de.Library.create_layout_tech_std_ads` takes `(unit_name, dbu_per_uu)`, and
  `keysight.ads.de.Library.create_layout_tech_from_library` and
  `keysight.ads.de.Library.create_layout_tech_from_pdk` copy one — or skip the technology and read
  the resolution off the design instead.
* `AssertionError` with **no message** from `add_rectangle` when the box argument is a plain tuple
  — the parameter is a box type, so pass `de.BoxF(x1=…, y1=…, x2=…, y2=…)`, all keyword-only.
* `TypeError: unhashable type: 'DbBox'` and the same for `LayerId`. Neither can be a dict key or a
  set member; key on the numbers instead — `(layer_id.layer, layer_id.purpose)`.

Related: `docs:technology/layers`, `docs:skills/create-design`, `docs:design/design-builder`,
`docs:troubleshooting/workspace-errors`.
