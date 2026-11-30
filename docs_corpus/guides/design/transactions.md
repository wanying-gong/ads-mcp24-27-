# Transactions and commit/rollback

Three different things get called "commit" in ADS design scripting, and mixing them up is how work
disappears. Every mutating call in `keysight.ads.de` lands in the open design **immediately** —
there is no database commit behind an ordinary edit. A `keysight.ads.de.db_uu.Transaction` groups
edits on **one design** so they can be thrown away as one rollback or recorded as one undo step, and
it is also what runs the rule checker. Writing bytes to the library is a third thing again,
`Design.save_design()`. This page separates the three, walks the complete transaction surface, and
gives the recipes for batch edits, for finding out what a partially-failed batch left behind, and for
detecting a design that was changed only halfway.

Every `keysight.ads.*` name on this page was looked up with `name =` (never `LIKE`) in **both**
locally built, tested corpora — `corpus/650.shp/index.db` (ADS 2027) and `corpus/641.update2.1/index.db`
(ADS 2026) — so nothing here is version-scoped unless it says so; the check is
`sqlite3 corpus/<stamp>/index.db "select name, role from docs where name = 'keysight.ads.de.db_uu.Transaction'"`
against each index. The executable blocks run in order in one headless session and share names, and
every path they touch is unique to the run (`<tag>` is built from the process id) and deleted by the
last block.

## 1. Three durability levels, not one

| you call | what becomes visible | what survives closing the workspace |
|---|---|---|
| a plain edit (`db.Instance.create`, `Design.add_wire`, `Instance.parameters[...] = …`) | immediately, in this session | nothing |
| `Transaction.commit()` | already visible; now grouped as one undo step and the rule checker runs | nothing |
| `Design.save_design()` | — | yes, this is the only per-design write |

Two consequences to hold onto: a committed transaction that was never saved is lost in silence, and
`de.close_workspace()` closes modified designs **without** saving them
(`docs:design/instances` measured both). Nothing commits on a timer, on a garbage collection, or at
exit — the only automatic action in this area is the *rollback* described in section 3.

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import os
import shutil

import keysight.ads.de as de
from keysight.ads.de import db_uu as db
from keysight.ads.de._pde import TransactionState

TAG = "txg" + str(os.getpid())
WRK = f"{SCRATCH}/{TAG}_wrk"                            # workspace directories end in _wrk
LIBDIR = f"{SCRATCH}/{TAG}_lib"
LIB = f"{TAG}_lib"
shutil.rmtree(WRK, ignore_errors=True)             # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIBDIR, ignore_errors=True)
de.create_workspace(WRK)
ws = de.open_workspace(WRK)                        # creating is not opening
de.create_new_library(LIB, LIBDIR)                 # writable, no mode argument

def fingerprint(design):
    """Everything a script can read off a design without changing it."""
    return {"insts": sorted(design.instances.keys()),
            "nets": sorted(design.nets.keys()),
            "shapes": len(list(db.ShapeIter(design)))}

R = ("ads_rflib", "R", "symbol")                   # master = (library, cell, view)
design = db.create_schematic(f"{LIB}:probe_main:ads_schematic")
print("empty        :", fingerprint(design))
db.Instance.create(design, R, (0.0, 0.0), name="R1")
design.add_wire([(0.0, 0.0), (10.0, 0.0)])         # touching geometry, no transaction yet
print("no txn yet   :", fingerprint(design))
print("readable now :", db.find_instance(design, "R1") is not None)
```

That block placed an instance and a wire with no transaction anywhere in sight, and both are readable
on the next line: transactions are not what makes an edit take effect. The official examples say the
same thing from the other side — moves and shapes apply without a transaction, and you add one only
when you want the change on the undo stack
(`de/examples/automation/ex_move.py`). What you *do* need a transaction for is connectivity: the
`Transaction` reference (`docs:api/keysight.ads.de.db/Transaction`) states that the rule checker runs
at commit time, and on a schematic it is the rule checker that connects touching wires, pins and
instance pins into one net — so an uncommitted batch is a design whose connectivity has not been
repaired yet.

## 2. The whole surface, and the state machine

| member | signature | what it does |
|---|---|---|
| `db_uu.Transaction.__init__` | `(design: Design \| DesignDb, command: str = 'Edit')` | opens the group; `command` is its label in the undo history |
| `db_uu.Transaction.state` | `property state: TransactionState` | `IN_PROGRESS` → `COMMITTED` / `ROLLED_BACK` |
| `db_uu.Transaction.is_empty` | `() → bool` | `True` when nothing modifying has happened since construction |
| `db_uu.Transaction.commit` | `() → None` | makes the group permanent, runs the rule checker, records one undo step |
| `db_uu.Transaction.rollback` | `() → None` | restores the design to the state it had when the object was built |

`keysight.ads.de._pde.TransactionState` has exactly `IN_PROGRESS = 0`, `COMMITTED = 1`,
`ROLLED_BACK = 2`. All four members forward to one wrapped `_pde.Transaction` object, which is why the
lifetime rule in section 3 matters. Compare `state.name`, not the enum object: our own measurement
(`docs:troubleshooting/transaction-errors`) found `txn.state is TransactionState.COMMITTED` false even
after a successful commit, because the enum class you import and the object the property returns are
not the same Python object. `is_empty()` is reliable at construction and after edits; after a commit
the official example (`de/examples/automation/ex_transaction.py`) asserts it is `False` while our own
page `docs:troubleshooting/transaction-errors` records `True`, so do not branch on that one value —
re-read the design instead.

```python
txn = db.Transaction(design, "Place bias resistor")
print("state        :", txn.state.name, "| name test:", txn.state.name == "COMMITTED",
      "| isinstance:", isinstance(txn.state, TransactionState))
print("is_empty     :", txn.is_empty())
db.Instance.create(design, R, (6.0, 0.0), name="R2")
print("mid-flight   :", fingerprint(design), "| is_empty:", txn.is_empty())
txn.commit()
print("after commit :", txn.state.name)
print("still in mem :", fingerprint(design))
```

A second `commit()` is accepted and does nothing (`docs:troubleshooting/transaction-errors`).
`commit()` returns `None`, so success is not something you can test for — check the design.

## 3. The context manager: one use only

`Transaction` supports `with`, and the wrapper is thin enough to read: in
`/usr/local/ADS2027/tools/python/packages/keysight/ads/de/db/_transaction.py` (the file behind both
spellings of the class) `__enter__` returns `self`, `__exit__` calls `rollback()` **only when an
exception propagated**, and then does `del self._impl`. Every member — `commit()`, `rollback()`,
`is_empty()`, `state` — forwards to that wrapped object, so once a `with` block has finished the
transaction object cannot answer any question at all:

```python
with db.Transaction(design, "Add a resistor, forget to commit") as forgotten:
    db.Instance.create(design, R, (12.0, 0.0), name="R3")
    print("inside block :", fingerprint(design), "| is_empty:", forgotten.is_empty())
    print("state inside :", forgotten.state.name)
print("after block  :", fingerprint(design))
print("R3 still there:", db.find_instance(design, "R3") is not None)
```

Two rules follow. **Read the transaction inside its own block** — after it ends the wrapper cannot
answer anything (see the failure below). And **do not rely on `with` to commit for you**: a clean exit
does not call `commit()`, so an uncommitted group disappears the same way an uncommitted dropped
transaction does — the wrapped transaction is released and the edits go with it. `is_empty()` is the
cheap "did my loop do anything?" check to run *inside* the block: `True` after your batch means the
batch never modified the design and committing is pointless.

```python failing
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import os, shutil

import keysight.ads.de as de
from keysight.ads.de import db_uu as db

TAG = "txgf" + str(os.getpid())                      # paths are inside the newly allocated SCRATCH directory
WRK, LIBDIR, LIB = f"{SCRATCH}/{TAG}_wrk", f"{SCRATCH}/{TAG}_lib", f"{TAG}_lib"
for path in (WRK, LIBDIR):
    shutil.rmtree(path, ignore_errors=True)
de.create_workspace(WRK)
de.open_workspace(WRK)
de.create_new_library(LIB, LIBDIR)
probe = db.create_schematic(f"{LIB}:probe_cm:ads_schematic")
try:
    with db.Transaction(probe, "place R1") as used_up:
        db.Instance.create(probe, ("ads_rflib", "R", "symbol"), (0.0, 0.0), name="R1")
        used_up.commit()
    used_up.is_empty()                               # the block is over: the wrapper is empty
finally:
    de.close_workspace()
    for path in (WRK, LIBDIR):
        shutil.rmtree(path, ignore_errors=True)
```

measured: `AttributeError: 'Transaction' object has no attribute '_impl'` — the same message from
`state`, `commit()` and `rollback()`. It is the wrapper saying the group is gone, not a bug in your
call; build a new `db.Transaction` if you need another one.

## 4. Batch edits: one transaction per logical change

A transaction is built on one design (`__init__(design, command)`); there is no transaction over a
set of designs, a library or a workspace. Nesting is the way to compose helpers: inner groups
commit their own work, the outer group decides for all of them, and the whole outer group is one
entry in the undo history. If any inner group was rolled back, the outer group cannot be committed —
see section 5.

```python
def place(name, x):
    with db.Transaction(design, f"place {name}") as inner:
        db.Instance.create(design, R, (x, 6.0), name=name)
        inner.commit()
        print(f"inner {name} :", inner.state.name)      # readable only inside its own block

with db.Transaction(design, "bias network") as outer:
    for i, x in enumerate((0.0, 2.0, 4.0), start=10):
        place(f"R{i}", x)
    print("mid batch    :", fingerprint(design))
    print("outer state  :", outer.state.name)
    outer.rollback()                                    # the whole batch, inner commits included
    print("post rollback:", fingerprint(design), "| outer:", outer.state.name)
print("after block  :", fingerprint(design))
```

The rule that makes this safe: **precompute, then modify, then commit, then read back, then save.**
Anything that can fail — a master name that may not resolve, a parameter that may not exist, a file
that may be missing — belongs before the transaction, not inside it.

## 5. Partial failure: exactly what you are left with

| what happened | design afterwards | the transaction object afterwards |
|---|---|---|
| exception inside `with` | back to the state it had when `Transaction(...)` was built: `__exit__` rolls back while the group is still `IN_PROGRESS` | emptied; every member raises `AttributeError: 'Transaction' object has no attribute '_impl'` |
| clean exit from `with`, no `commit()` | the uncommitted edits disappear with the released transaction | emptied, same |
| no `with`, object still referenced | the edits are still there and **readable by anyone in this session** | `IN_PROGRESS` |
| no `with`, object dropped (function return, `del`) | rolled back silently (`docs:troubleshooting/transaction-errors`) | gone |
| `commit()` then `rollback()` | the committed group is undone; `rollback()` does not complain | `ROLLED_BACK` |
| `rollback()` then `commit()` | **do not write this** — recorded as killing the worker process outright (`docs:troubleshooting/transaction-errors`) | — |
| inner group rolled back, then `outer.commit()` | forced rollback instead of a commit; the attempt raises, and the message names the forced rollback (`de/examples/automation/ex_transaction.py` shows it) | `ROLLED_BACK` |
| committed, never saved, workspace closed | gone | — |

Two things are worth repeating. There is no isolation: while a group is `IN_PROGRESS` its edits are
visible to every reader in the session, so a later line of yours can read a design that is halfway
through someone's batch. And the rollback boundary is the moment the `Transaction` object was
constructed, not the moment you started editing — an edit made before `db.Transaction(design)`
survives a later `rollback()`.

```python
baseline = fingerprint(design)
try:
    with db.Transaction(design, "Batch that dies halfway") as broken:
        db.Instance.create(design, R, (0.0, 12.0), name="R20")
        # The second item is the one that fails: an unknown library is a hard error.
        db.Instance.create(design, ("no_such_lib", "R", "symbol"), (2.0, 12.0), name="R21")
        broken.commit()                                 # never reached
except RuntimeError as exc:                             # the only thing this batch can raise
    print("aborted with :", type(exc).__name__ + ":", str(exc)[:60])
print("before batch :", baseline)
print("after abort  :", fingerprint(design))
print("half-applied :", fingerprint(design) != baseline)
```

`half-applied` is the number to look at: `False` means the transaction did its job and the failed
item took its already-placed neighbour with it. If it prints `True`, the edits were made outside the
group (built before `Transaction(...)`, or on another design) and you have a real half-done design —
the fix is `db_uu.Design.revert_design()` for unsaved work, or `Design.save_design_as` to keep the
evidence before you clean up by hand.

## 6. `commit()` is not `save_design()`

```python
from keysight.ads.de._pde import LibraryMode
from keysight.ads.de._pde.db import DesignMode

def view_on_disk(lib_name, cell_name, view_name):
    """Ask the open library, not the file system: None when the cellview is not there."""
    cell = de.get_open_library(lib_name).get_cell_if_exists(cell_name)
    return None if cell is None else cell.get_view_if_exists(view_name)

for cell, save_it in (("probe_saved", True), ("probe_lost", False)):
    part = db.create_schematic(f"{LIB}:{cell}:ads_schematic")
    with db.Transaction(part, "one resistor") as t:
        db.Instance.create(part, R, (0.0, 0.0), name="R1")
        t.commit()
    if save_it:
        part.save_design()

design.save_design()                                   # keep the main design for section 8
de.close_workspace()
ws = de.open_workspace(WRK)
# The documented default of open_library is READ_ONLY; section 8 writes again, so open writable.
# NON_SHARED means "read-write, this process only, no lock files" — true for a scratch library.
ws.open_library(LIB, LIBDIR, LibraryMode.NON_SHARED)
for cell in ("probe_saved", "probe_lost"):
    if view_on_disk(LIB, cell, "ads_schematic") is None:
        print(f"{cell:12s} -> no cellview on disk at all")
        continue
    print(f"{cell:12s} ->", fingerprint(ws.design((LIB, cell, "ads_schematic"))))
if view_on_disk(LIB, "probe_main", "ads_schematic") is None:
    design = db.create_schematic(f"{LIB}:probe_main:ads_schematic")
else:
    design = ws.design((LIB, "probe_main", "ads_schematic"), DesignMode.APPEND)
print("main, saved  :", fingerprint(design))
```

`probe_lost` is the row that matters: it prints `[]` (or `no cellview on disk at all`) while
`probe_saved` prints `['R1']`. Both were committed; only one was saved, and saving is what decided the
answer. The `probe_lost` line also answers a question the corpus does not answer for you — whether
`db_uu.create_schematic` had put the cellview on disk before the workspace was closed. Nothing in
either corpus documents it and there is no `save` call next to it, so read the print rather than
trusting a claim. What is documented is the rule that matters: design *content* is written by
`Design.save_design()` only.

`ws.design(...)` opened with no mode gives you `DesignMode.READ_ONLY`, and writes on such a handle
pretend to succeed and fail later at `save_design()` (`docs:design/instances`); open for editing with
`DesignMode.APPEND` (`APPEND = 2`, the documented `"Append"` string works too). Never use
`DesignMode.WRITE` by reflex: it opens for writing **and deletes the design's contents** first
(`WRITE = 1`). The same trap sits one level up — `Workspace.open_library` also defaults to
`LibraryMode.READ_ONLY`, so a reopened library needs `LibraryMode.SHARED` or
`LibraryMode.NON_SHARED` before anything can be created in it
(`docs:design/workspace-and-library`).

## 7. Undo, redo, revert

Three more members of `keysight.ads.de.db_uu.Design` belong to this page: `undo()` ("undo the last
operation"), `redo()` ("redo the last undone operation") and `revert_design()` ("revert this design to
its last saved state"). They exist in both corpora. `undo`/`redo` walk the same undo history that
`Transaction.commit()` records into — which is the practical reason to commit a group instead of
editing bare — while `revert_design()` ignores that history and reloads from disk.

```python manual
# Not executed by this page's gate: nothing in either corpus documents what the undo stack contains
# in a headless automation session (the official example says committed transactions are undone
# "from the UI"), so undo()/redo() are shown as documented, not proven.
design.undo()                       # the last step that reached the undo stack, off again
design.redo()                       # the undone step back on
design.revert_design()              # throw away everything that was never saved
```

For "throw away the whole batch" prefer `rollback()` while the transaction is alive: it is scoped to
the group you built. `revert_design()` is the blunt instrument — it also drops edits you did mean to
keep, and it cannot help after `save_design()`, because by then the saved state *is* the bad one.
## 8. Detecting a design that was changed halfway

Ask the corpus for a dirty flag and you hit a wall. `keysight.ads.de.db_uu.Design.is_modified`
does not exist, and `de.workspace_is_modified()` does not exist either — `Design` has no
`is_modified` attribute of any kind. The only `is_modified`-shaped APIs in either corpus cover other
databases: `keysight.ads.de.tech.Tech.is_modified` plus `Tech.save()` for technology, and
`keysight.ads.de.DMData.modified` plus `DMData.save()` / `DMData.revert()` for the property database.
Inside the interactive application there is `keysight.ads.de.app.register_design_modified_callback`
(check `de.is_pde_app()` first), which is a callback, not a query, and is not what an automation
script can poll.

So detect it yourself, from the design itself:

* **Before/after fingerprint** — `fingerprint()` above (instance names, net names, shape count) is the
  cheap version; `Design.create_netlist()` returns a string, convenient to hash and compare.
* **`txn.state.name` and `txn.is_empty()`** — `IN_PROGRESS` after your loop means a group was left
  open, and `True` after your loop means the loop never modified anything.
* **A checkpoint you can diff against** — copy the design to a scratch cellview, save it, close that
  handle with `Design.close_design()`, and read the copy back; that is how you see memory-versus-disk
  drift instead of trusting the object your script still holds.
* **`db_uu.design_saving(design)`** — a documented context manager that yields the design and saves it
  on exit; use it when "remember to save" is the failure mode you are actually defending against.

```python
print("in memory    :", fingerprint(design))
checkpoint = db.create_schematic(f"{LIB}:probe_ckpt:ads_schematic")
with db.design_saving(checkpoint) as cp:      # documented: yields the design, saves it on exit
    db.copy_design(design, cp)                # documented: copy_design does NOT save the destination
checkpoint.close_design()                     # drop the handle so the read below goes to the file
design.save_design_as(f"{LIB}:probe_snap:ads_schematic")
for name in ("probe_ckpt", "probe_snap"):
    print(f"{name:12s}:", fingerprint(ws.design((LIB, name, "ads_schematic"))))
print("drift        :", fingerprint(ws.design((LIB, "probe_snap", "ads_schematic"))) != fingerprint(design))
print("stale handle : design.is_valid ->", design.is_valid)
```

`drift` prints `False` when the checkpoint on disk still matches what your script holds; `True` means
something changed memory without going through the checkpoint, and that is your "changed halfway"
signal. `Design.is_valid` ("a design that is valid and not expired") catches the other half-done case,
a handle whose design was closed or deleted under you.

```python failing
from keysight.ads.de import db_uu as db

db.Design.is_modified
```

measured: `AttributeError` from the class — `type object 'Design' has no attribute 'is_modified'`.
There is no dirty flag to poll on a design, which is why the checkpoint above has to be your own.

## 9. What is *not* there

Checked with `name =` in both corpora; none of the left-hand names exists in either.

| you might reach for | reality |
|---|---|
| `de.commit()`, `db.commit_all_designs()`, `de.save_all()` | do not exist — there is no session-wide commit or save; the only saves are per object: `Design.save_design()`, `Tech.save()`, `DMData.save()`, `LibDefList.save()` |
| `Design.commit()`, `Design.rollback()`, `Design.begin_transaction()` | do not exist — the group lives on `db_uu.Transaction` and nowhere else |
| `db_uu.Transaction.begin()`, `.start()`, `.abort()` | do not exist — constructing the object is the begin, `rollback()` is the abort |
| a transaction over several designs | does not exist — `__init__(design, command)` takes exactly one design |
| `Library.save()`, `Cell.save()` | do not exist, so `Library.delete_cell` and `Cell.delete_view` have nothing to commit, roll back or undo |
| `Design.is_modified`, `Workspace.is_modified` | do not exist — use the detectors in section 8 |

```python failing
from keysight.ads.de import db_uu as db

db.commit_all_designs()
```

measured: `AttributeError` — the module has no such attribute
(`module 'keysight.ads.de.db_uu' has no attribute 'commit_all_designs'`). Save per design.

## 10. When it goes wrong

| symptom | cause | do this |
|---|---|---|
| the batch is simply not there | `with` block never committed | commit at the end of the unit of work, then `save_design()` |
| edits are there now, gone later | never saved, or the workspace was closed | `save_design()` before any `close_workspace()`; check with the section 6 print |
| only some of the batch is left | edits made before `Transaction(...)` were outside it, or on another design | build the transaction first, or compare against a checkpoint (section 8) |
| `rollback()` in a cleanup path ate committed work | `rollback()` on a committed transaction is an **undo**, not an error | test `txn.state.name == "COMMITTED"` before rolling back |
| the worker process dies | `commit()` after `rollback()` on the same object | never reuse a finished transaction; build a new one (`docs:troubleshooting/transaction-errors`) |
| `AttributeError: 'Transaction' object has no attribute '_impl'` | a member was called after its `with` block ended | keep the checks inside the block, or keep the transaction out of a `with` and manage it yourself |
| touching wires still are not one net | the group was never committed, so the rule checker never ran | commit, then re-read `InstTerm.net` / `Design.nets` |
| `RuntimeError: Attempt to save a read-only design.` | design opened `READ_ONLY` (the default) | reopen with `ws.design(name, "Append")`, or check `Library.is_writable` |

```python
de.close_workspace()
shutil.rmtree(WRK, ignore_errors=True)
shutil.rmtree(LIBDIR, ignore_errors=True)
print("workspace open after cleanup:", de.workspace_is_open())
```

Related: `docs:troubleshooting/transaction-errors` (measured failure modes of these same calls),
`docs:design/instances` (durability), `docs:design/workspace-and-library` (writable libraries),
`docs:api/keysight.ads.de.db/Transaction`, `docs:api/keysight.ads.de.db_uu/Designs`.
