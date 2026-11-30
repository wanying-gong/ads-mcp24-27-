# Transaction Errors

`db.Transaction` (that is `keysight.ads.de.db_uu.Transaction`; `db` is the pre-imported
user-units module) groups design edits so they are committed — or thrown away — as one unit.
Used as documentation suggests it is the cheapest undo you get; used casually it silently deletes
work, and one call order takes the whole worker process down with it. Everything below is
measured against a live ADS session.

## The members, and what each one really does

| member | signature | measured behaviour |
|---|---|---|
| `__init__` | `(design: Design \| DesignDb, command: str = 'Edit')` | opens the group; `command` names it in undo/rollback text |
| `state` | `property state: TransactionState` | `IN_PROGRESS` → `COMMITTED` / `ROLLED_BACK` |
| `is_empty` | `() → bool` | `True` when nothing modifying has happened since construction **and after a commit** |
| `commit` | `() → None` | makes the group permanent; a second call is a silent no-op |
| `rollback` | `() → None` | discards the group — **including after a commit, where it acts as an undo** |

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

WRK = f"{SCRATCH}/ads_guide_tx_wrk"                    # workspace paths end in _wrk
LIB = f"{SCRATCH}/ads_guide_tx_lib"
shutil.rmtree(WRK, ignore_errors=True)           # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIB, ignore_errors=True)
de.create_workspace(WRK)
de.open_workspace(WRK)                           # created is not opened
de.create_new_library("tx_lib", LIB)             # writable, no mode argument

def placed(design):
    return sorted(i.inst_name for i in db.InstanceIter(design))

design = db.create_schematic("tx_lib:amp:ads_schematic")
txn = db.Transaction(design, "Place bias network")   # keep a name: see "never committed" below
print("state      :", txn.state.name)            # IN_PROGRESS
print("is_empty   :", txn.is_empty())            # True — nothing done yet
for x in (0.0, 100.0, 200.0):
    db.Instance.create(design, ("ads_rflib", "R"), (x, 0.0))
print("is_empty   :", txn.is_empty())            # False — three edits inside
txn.commit()
print("after commit:", txn.state.name, placed(design))
```

## The state machine, and how to test it

`state` returns a `TransactionState`. Compare its **`.name`**, and use `isinstance` for the type
test: `txn.state is TransactionState.COMMITTED` is `False` even after a successful commit, because
the enum class you import and the object the property hands back are not the same Python object
(measured). `.name` is a plain string and behaves the way you expect in logs and assertions:

```python
from keysight.ads.de._pde import TransactionState
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

design = de.active_workspace().design(("tx_lib", "amp", "ads_schematic"))
txn = db.Transaction(design, "Read-only probe")
print("type test  :", isinstance(txn.state, TransactionState), "| name:", txn.state.name)
txn.commit()
print("after commit:", txn.state.name, "| as text:", txn.state.name == "COMMITTED")
txn.commit()                                     # second commit is accepted and does nothing
print("still      :", txn.state.name, "| is_empty:", txn.is_empty())
```

## Symptom: the edits are simply not there afterwards

**Cause:** the transaction was never committed and the object went away. An uncommitted
transaction keeps its edits visible while the Python object is alive; once it is garbage the
edits are rolled back with it, and nothing warns you.

```python
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

design = db.create_schematic("tx_lib:uncommitted:ads_schematic")
txn = db.Transaction(design, "Work I will forget")
db.Instance.create(design, ("ads_rflib", "R"), (0.0, 0.0))
print("while the object is alive:", len(list(db.InstanceIter(design))))
del txn                                          # what a function return / an early exit does for you
print("after it is gone         :", len(list(db.InstanceIter(design))))
```

**Fix:** commit on every path. If you want "commit unless something threw", name the exception you
are prepared to roll back for and re-raise it — a bare `except Exception:` around the whole block
would swallow a wrong API name *and* the failed commit, which is how this bug survives review:

```python
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

design = db.create_schematic("tx_lib:guarded:ads_schematic")
txn = db.Transaction(design, "Guarded placement")
try:
    db.Instance.create(design, ("ads_rflib", "R"), (0.0, 0.0))
    db.Instance.create(design, ("ads_rflib", "C"), (100.0, 0.0))
except RuntimeError:                             # name what can actually fail here, then roll back
    txn.rollback()
    raise
else:
    txn.commit()
print("committed:", txn.state.name, "instances:", len(list(db.InstanceIter(design))))
```

## Symptom: committed work disappeared

**Cause:** `rollback()` was called on a transaction that had already committed. Measured: the
committed instance is removed again, and `rollback()` returns `None` — it does not complain that
the group is already committed.

```python
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

design = db.create_schematic("tx_lib:undone:ads_schematic")
txn = db.Transaction(design, "Place then undo")
db.Instance.create(design, ("ads_rflib", "R"), (0.0, 0.0))
txn.commit()
print("after commit :", len(list(db.InstanceIter(design))), txn.state.name)
txn.rollback()                                   # this is an undo, not an error
print("after rollback:", len(list(db.InstanceIter(design))), txn.state.name)
```

So a `rollback()` in a cleanup path is only safe if you know the commit did **not** happen. Track
it: check `txn.state.name == "COMMITTED"` before rolling back, or set a flag when you commit.

## Symptom: the session dies

**Cause:** `commit()` after `rollback()`. In our measurements this kills the worker process
outright (the server reports `worker exited with status None; the worker was discarded`), taking
every object you were holding with it. It is the one call order here that is not recoverable from
inside the script, so do not write it: after a `rollback()` that transaction object is finished —
build a new `db.Transaction` instead.

## Symptom: `AttributeError: 'NoneType' object has no attribute '_impl'`

**Cause:** the first argument is not a `Design`. `db.Transaction` accepts a design from the units
module you are working in and nothing else; strings and `None` get through the constructor and
fail later, which is why the error names `_impl` instead of your argument.

| call | measured error |
|---|---|
| `db.Transaction(design)` | works — `design` from `db.create_schematic` |
| `db.Transaction(None)` | `AttributeError: 'NoneType' object has no attribute '_impl'` |
| `db.Transaction("tx_lib:amp:ads_schematic")` | `AttributeError: 'str' object has no attribute '_impl'` |
| `db.Transaction()` | `TypeError: Transaction.__init__() missing 1 required positional argument: 'design'` |
| `db.Transaction(design, "a", "b")` | `TypeError: Transaction.__init__() takes from 2 to 3 positional arguments but 5 were given` |

```python
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

design = de.active_workspace().design(("tx_lib", "amp", "ads_schematic"))
for bad in (None, "tx_lib:amp:ads_schematic"):
    try:
        db.Transaction(bad)
    except AttributeError as exc:                # specific: this is the wrong-argument signature
        print(f"Transaction({bad!r:30s}) -> AttributeError: {exc}")
try:
    db.Transaction()
except TypeError as exc:
    print("no argument                -> TypeError:", exc)
```

## Practical rules

* **One transaction per logical edit**, and keep the object in a name for that whole scope.
* **Commit at the end of the unit of work**, not at the end of the script — an uncommitted
  transaction is an edit that only exists until something lets the object go.
* **Check `is_empty()` before committing** when the edit may have silently done nothing; `True`
  after your loop means the loop never placed anything.
* **Never `rollback()` a committed transaction** unless you meant to undo it.
* **Never `commit()` a rolled-back one** — it takes the process with it.

Related: `docs:api/keysight.ads.de.db_uu.Transaction`, `docs:design/design-builder` for building a
design inside one commit, `docs:troubleshooting/workspace-errors` for the workspace the design
lives in.
