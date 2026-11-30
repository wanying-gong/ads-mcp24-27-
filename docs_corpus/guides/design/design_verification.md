# Design verification and rule checks

You want the script to answer "is this design clean?" before anyone opens a window: run DRC,
check design rules, compare a layout against its schematic. This page says exactly what the public
`keysight.ads.de` Python surface offers for that, name by name, and what it does not offer. The
short version: **there is no headless checker entry point in either locally built, tested corpus** — no
run-DRC call, no rule-violation report object, no LVS comparison — but there is a real design-rule
*definition* surface (`keysight.ads.de.tech.rule`), a layer role that marks where checker results
live (`ProcessRole.DRC`), name/liveness pre-flight checks, and a strict schematic↔layout
parameter-sync family. Every block below was executed against a live ADS session.

## What the corpora search actually finds

Existence here is decided by the two locally built, tested corpora, `corpus/650.shp/index.db` (ADS 2027) and
`corpus/641.update2.1/index.db` (ADS 2026), with exact `name` matches and `GLOB` — never `LIKE`,
which folds ASCII case. Every GLOB in the table was run as
`select name from docs where name GLOB '<pattern>'` against **both** databases:

| GLOB on `docs.name` | hits 650 / 641 | what the hits actually are |
|---|---|---|
| `keysight.ads.de.*[Vv]erif*` | 0 / 0 | — |
| `keysight.ads.de.*[Dd]rc*` | 0 / 0 | — |
| `keysight.ads.*[Dd][Rr][Cc]*` | 1 / 1 | `keysight.ads.de._pde.tech.ProcessRole.DRC` only |
| `keysight.ads.*[Cc]heck*` | 8 / 8 | menu `is_checkable` ×5 and three transient-convergence settings in `keysight.ads.hsd.memory.simulator` — none in the design environment |
| `keysight.ads.*[Rr]ule*` | 73 / 70 | the `keysight.ads.de.tech.rule.*` definition classes and the `Tech` rule collections |
| `keysight.ads.*[Vv]alid*` | 26 / 24 | `is_valid` liveness properties, `is_valid_name`, `validate_and_set_string_value` — naming/liveness, not rules |
| `keysight.ads.*[Vv]iolat*` | 0 / 0 | — |
| `keysight.ads.*[Ll][Vv][Ss]*` | 0 / 0 | — |
| `keysight.ads.*[Dd]ru*` | 0 / 0 | — |
| `keysight.ads.*[Ee]rc*` | 112 / 105 | substring noise only (`Interconnect`, `Superconductor`) |

A content-level search (`docs_fts match 'DRC'`) returns five rows in the 2027 corpus: the
`keysight.ads.de._pde.tech.ProcessRole` class page and its `DRC` member, the two `Purpose` class
listings (`keysight.ads.de.tech.Purpose` and `keysight.ads.de.tech._tech.Purpose`), and the
existing `technology/layers` guide. Nothing else in the shipped documentation talks
about a checker at all.

The names people reach for first simply are not there. None of these has a row in either corpus,
and none is importable at runtime:

* `keysight.ads.de.run_drc` — does not exist (no row in either corpus).
* `keysight.ads.de.check_design_rules` — does not exist (no row in either corpus).
* `keysight.ads.de.DrcSession` — does not exist; no DRC-session type of any spelling has a row.
* `keysight.ads.de.Violation` — does not exist; no rule-violation report class has a row in either corpus.
* `keysight.ads.de.run_lvs` — does not exist (no row in either corpus).
* `keysight.ads.de.compare_netlists` — does not exist; the `[Cc]ompare*` GLOB above returns 0 rows.

The import itself confirms the absence:

```python failing
from keysight.ads.de import drc
```

Measured: `ImportError: cannot import name 'drc' from 'keysight.ads.de'`. Reaching for the
submodule instead — `import keysight.ads.de.drc` — raises
`ModuleNotFoundError: No module named 'keysight.ads.de.drc'`; that module does not exist either.
The design-rule checker ships with the product's UI and command flows, but the corpora expose no
Python entry point that runs it.

## 1. A scratch area to check things in

Every block below runs in order in one session and shares names, the way a reader following the
page would. The workspace and library use a run-unique tag and the last block deletes them.

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import os
import shutil

import keysight.ads.de as de
import keysight.ads.de.tech as tech
from keysight.ads.de import db_uu as db
from keysight.ads.de._pde import NS
from keysight.ads.de._pde.tech import ProcessRole
from keysight.ads.de.tech.rule import ClearanceRule

TAG = "dv" + "".join(chr(ord("a") + int(c)) for c in f"{os.getpid():05d}")
WRK = f"{SCRATCH}/{TAG}_wrk"                            # workspace directories end in _wrk
LIBDIR = f"{SCRATCH}/{TAG}_lib"
LIB = f"{TAG}_lib"
shutil.rmtree(WRK, ignore_errors=True)             # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIBDIR, ignore_errors=True)

de.create_workspace(WRK)
ws = de.open_workspace(WRK)                        # creating is not opening
de.create_new_library(LIB, LIBDIR)
lib = ws.open_library(LIB)
t = tech.create_tech(lib)                          # a brand-new library has no technology
t.dbu_per_uu = 1000
t.user_units = "mil"
t.save()
print("library:", lib, "| tech:", t)
```

Measured tail line: `<Library "dv..._lib"> | <Tech "dv..._lib">`.

## 2. Define and persist the design rules themselves

`keysight.ads.de.tech.Tech` owns named rule collections — `clearance_rules`, `via_rules`,
`stacked_via_rules`, `teardrop_rules` — holding the definition classes from
`keysight.ads.de.tech.rule` (module page: `docs:api/keysight.ads.de.tech.rule`). A
`ClearanceRule` is the closest thing to "a design rule" you can hold in Python: a minimum
spacing between two scoped sets of PCB objects.

```python
rule = ClearanceRule(lib, "min_gap", 0.2)
rules = t.clearance_rules
print("after construction, tech knows:", rules.names())
rules.add(rule)
t.save_rules()
back = rules.find("min_gap")
print("read back:", back.name, back.default_clearance, "| enabled:", back.enabled,
      "| layers:", back.layers, "| priority:", back.priority)
```

Measured: the constructor alone registers nothing — `names()` prints `[]` — so the
`clearance_rules.add(...)` step is not optional; after it, `find("min_gap")` returns the rule with
`enabled: True`, `layers: []` (empty list means all layers) and `priority: 0`.

* **Validate the numeric scale.** Check the local `ClearanceRule` reference for the selected ADS
  installation. Before adopting a spacing threshold, compare it with a technology whose physical
  gap is known; this guide does not establish a conversion for every release.
* `ClearanceRule(lib, name, value)` takes the **library**, because the technology database
  allocates rule storage inside the library at creation time; the library must already have a
  technology (see *When things go wrong*).
* `save_rules()` writes the rule data to the library; `Tech.save()` covers layers, purposes,
  rules, padstacks and line types in one call.

## 3. The layer role the checker reports into

`keysight.ads.de._pde.tech.ProcessRole` describes what shapes on a layer *mean*, and one of its
members is `DRC` — the role whose layers carry the errors reported by the design rule checker,
according to the member's own summary on the reference page. That is the API's whole involvement
with checker output: results are shapes on such a layer, so you can inspect and tag layers, but no
corpus name fills the layer.

```python
layer = t.create_physical_layer("drc_notes", 120)
print("new layer:", layer, "| process_role:", layer.process_role)
print("is ProcessRole.DRC:", layer.process_role is ProcessRole.DRC,
      "| == ProcessRole.CONDUCTOR:", layer.process_role == ProcessRole.CONDUCTOR)
same = t.find_layer("drc_notes")
print("find_layer read-back:", same.name, same.number,
      "| same object on two reads:", same.process_role is layer.process_role)
t.save()
```

Measured tail: `is ProcessRole.DRC: False`, `== ProcessRole.CONDUCTOR: True`, and two reads of the
same property are **not** the same object — compare roles with `==`, not `is`.
A freshly created physical layer defaults to `ProcessRole.CONDUCTOR`, not `NOT_DEFINED`, so check
the role rather than assuming it. `Purpose` works the same way at the shape level: the reference
page explains that shapes on one layer can be split by purpose precisely so that different rules
apply to each purpose — purposes are how a technology carves up what the checker will consider.

## 4. Cheap pre-flight: names and liveness

The two honest "validation" primitives that exist everywhere are naming rules and object liveness.
`keysight.ads.de.Namespace` applies the naming rules of one name category; instance and net names
use `NS.NETLIST` (pass the enum member — the plain-string form fails, measured, see
*When things go wrong*).

```python
ns = de.Namespace(NS.NETLIST)
for candidate in ["R1", "R 1", "1R", "a-b", ""]:
    print(f"{candidate!r:8} is_valid_name: {ns.is_valid_name(candidate)}"
          f"  is_valid_scalar_name: {ns.is_valid_scalar_name(candidate)}")
print("Namespace(lib).ns:", de.Namespace(lib).ns)
```

Measured: `"R1"`, `"1R"` and `"a-b"` pass both checks; `"R 1"` and `""` fail both;
`de.Namespace(lib)` resolves to `NS.WIN` for an ADS-created library. On the liveness side,
`keysight.ads.de.db_uu.Design.is_valid` is the cheap "is this handle still a live design" test. The
technology equivalent, `keysight.ads.de.Library.tech_is_valid`, is a 2027 addition — the 2026
(641.update2.1) corpus has no row for that name, so do not call it from code that must run on both
releases.

## 5. Connectivity sanity: extract a netlist and diff it yourself

With no LVS in the corpus (`keysight.ads.*[Ll][Vv][Ss]*` returns 0 rows), the closest headless
connectivity check is to *produce* a netlist and compare it against your expectation or a saved
baseline. `Design.create_netlist()` returns the netlist string; `Design.get_hierarchy_for_netlist`
plus `keysight.ads.de.generate_netlist(hierarchy)` is the hierarchy-based variant (both names have
rows in both corpora).

```python
design = db.create_schematic(f"{LIB}:under_check:ads_schematic")
R = ("ads_rflib", "R", "symbol")
r1 = db.Instance.create(design, R, (0.0, 0.0), name="R1")
r2 = db.Instance.create(design, R, (4.0, 0.0), name="R2")
design.save_design()
print("is_valid:", design.is_valid)
netlist = design.create_netlist()
print("netlist:", type(netlist).__name__, "| mentions R1:", "R1" in netlist,
      "| mentions R2:", "R2" in netlist)
```

Measured: `is_valid: True`, a `str` came back, and both instance names appear in it. Store the
string and diff it between revisions — a vanishing instance or net in the diff is exactly what a
checker would have shouted about, at least for connectivity.

## 6. The equivalent-design family: real, strict, and easy to mislead yourself with

The design-hierarchy function family is the nearest thing to a built-in comparison:
`keysight.ads.de.find_equivalent_design(design) → Design | None`,
`keysight.ads.de.designs_have_different_parameters(design, equiv_design) → bool`,
`keysight.ads.de.find_inst_in_associated_schematic(inst_name, design)`,
`keysight.ads.de.find_inst_in_schematic_hierarchy(inst_name, hierarchy)` and
`keysight.ads.de.update_design_parameters_to_match_other_design(target_design, source_design)`
(target first, despite how the summary reads). All five have rows in both corpora. They work on a
schematic and its **associated** layout, and the association is not something two fresh views
create by existing in the same cell — measured on a scratch cell holding a saved
`ads_schematic` and a saved `ads_layout`:

```python
sch = db.create_schematic(f"{LIB}:paired:ads_schematic")
db.Instance.create(sch, R, (0.0, 0.0), name="R1")
sch.save_design()
lay = db.create_layout(f"{LIB}:paired:ads_layout")
db.Instance.create(lay, R, (0.0, 0.0), name="R1")
lay.save_design()
print("find_equivalent_design(sch):", de.find_equivalent_design(sch))
try:
    de.designs_have_different_parameters(sch, lay)
except RuntimeError as exc:
    print("designs_have_different_parameters ->", type(exc).__name__ + ":", exc)
```

Measured: `find_equivalent_design(sch): None`, and the parameter check raised
`RuntimeError: Attempting to check parameter sync between designs that are not equivalents of
each other.` — the same error it raises for two unrelated schematics or for a design compared with
itself. Placing an instance into a brand-new layout with this minimal technology also prints a
stdout warning about pins on an undefined layer (a warning, not an exception — connectivity is
silently broken; see `docs:design/instances` for giving the library a real layout technology first).

Read that as the contract: the family verifies designs the application flow has already paired
(layout generated from the schematic in a PDK flow, associated views carried in from a design
exchange), and it refuses everything else. Nothing in either corpus *establishes* the association
headlessly — `keysight.ads.de.establish_design_equivalence` does not exist, no row anywhere
matches `[Ee]stablish*` — so do not script this family against hand-built pairs and read the
silence as "clean". If it refuses, the comparison never ran.

## Clean up what this page created

```python
de.close_workspace()                               # closes modified files without saving
shutil.rmtree(WRK, ignore_errors=True)
shutil.rmtree(LIBDIR, ignore_errors=True)
print("scratch removed")
```

Everything the blocks were meant to keep (`t.save()`, `t.save_rules()`, `save_design()`) was
written before this block; `close_workspace` only discards what is still dirty.

## When things go wrong

* **`lib.tech` on a library without a technology raises** — measured: `RuntimeError: Library
  "..." has no technology.` Ask that question first (or the 2027-only `Library.tech_is_valid`
  mentioned in section 4); the reference page for `create_tech` states the library must **not**
  already have a `Tech`, so the two failure modes together tell you which state you are in.
* **`de.Namespace("NETLIST")` does not accept the enum's name as a string** — measured:
  `RuntimeError: NS has no value: "NETLIST".` Pass the enum member instead.

```python failing
import keysight.ads.de as de

de.Namespace("NETLIST")
```

Measured: `RuntimeError: NS has no value: "NETLIST".` — the line above is the same call, run fresh.

* **A rule that never lands**: `ClearanceRule(...)` without `Tech.clearance_rules.add(...)` leaves
  `names()` empty (measured above), and rules created but never `save_rules()`-ed die with the
  session.
* **A comparison that never ran**: `find_equivalent_design` returning `None` is not "the designs
  match" — it means no associated design was found, and `designs_have_different_parameters` on an
  unpaired couple raises rather than returning `True`/`False`.
* **Check, then trust**: every `add`/`set` call in the rule sections returns `None` on success, so
  the `find(...)` read-backs above are the actual verification, not decoration.

## Version notes

Every `keysight.ads.*` name on this page has a row in **both** locally built, tested corpora
(`corpus/650.shp` = ADS 2027, `corpus/641.update2.1` = ADS 2026) except the 2027 additions
`keysight.ads.de.db_uu.PCBVia.get_rule` (`get_rule() → ViaRule`) and
`keysight.ads.de.db_uu.PCBVia.rule_has_layer_constraints` — ADS 2027 has both rows, the 2026
corpus has no row for either; in 2026 the stable handle on a via's rule is
`keysight.ads.de.db_uu.PCBVia.rule_name`, which is in both. `keysight.ads.de.experimental` is
experimental in the 2027 corpus and is not where a checker is hiding — the `[Dd][Rr][Cc]*` and
`[Vv]erif*` GLOBs above already covered every submodule.

## Practical notes

* **A green script is not a clean design.** Everything in this page checks definitions, names,
  liveness and connectivity; none of it can report "track closer than 0.2 mil". Only the product's
  own checker does that, so keep the UI/CLI sign-off step in the plan.
* **Rule definitions are technology data**, owned by the library and its tech; two libraries can
  carry different `min_gap` rules under the same name. Read them back from the library you are
  about to write, not from the one you created them in.
* **One workspace at a time**: ADS allows a single open workspace, so a script that leaves one
  open poisons the next run — the reset between gate files closes it for the same reason.

Related: `docs:design/instances` (layout technology warnings, instance parameters),
`docs:technology/layers` (layer/purpose pairs, `create_tech`), `docs:design/design-builder`
(connectivity-driven building), `docs:getting-started/execution-modes` (headless vs attached).
