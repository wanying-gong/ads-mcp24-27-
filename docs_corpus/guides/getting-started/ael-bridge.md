# AEL Bridge

`keysight.ads.ael` calls **AEL** (Application Extension Language) functions from Python. Reach
for it when the operation you want exists as an AEL command but not as a Python method — most
often for bulk actions over many objects, where a Python loop would mean one remote round trip
per object.

## What is pre-imported

`ael` is bound for you in both execution modes, so `ael.call(...)` works without an import.
The pieces you use are:

| name | what it is |
|---|---|
| `keysight.ads.ael.call` | invoke an AEL function by name |
| `keysight.ads.ael.decl` | declare/look up an AEL symbol |
| `keysight.ads.ael.AELValue` | an AEL-side value (`ael_type_name()`, `as_python_value()`, `is_null`) |

Full signatures: `docs:api/keysight.ads.ael`.

## Deciding between AEL and the Python API

Try the supported Python API first (`docs:api/keysight.ads.de`, `docs:api/keysight.ads.de.db_uu`):
it is typed, documented per member, and its objects are the ones every other page talks about.
AEL is the bridge for the gap, not the default route. Two concrete tie-breakers:

* **Many objects, one operation** — AEL usually wins, because one AEL call does the whole set
  while a Python loop costs a remote dispatch per object (and in an attached session each
  dispatch blocks the user's UI).
* **You need the result as Python data** — the Python API wins; AEL values arrive as `AELValue`
  and have to be converted with `as_python_value()`.

## Working with `AELValue`

An `AELValue` is a handle to a value that lives on the AEL side. Convert it when you want a
Python object (`as_python_value()`), test it with `is_null` before using it, and ask
`ael_type_name()` when an argument is being refused — a type name in an error message is
usually the whole diagnosis.

## Pitfalls we have actually hit

* **Quoting.** The AEL function name and its arguments are ordinary Python strings on the way
  in; ADS-side quoting rules apply after that. Prefer passing real Python objects and letting
  the bridge convert, rather than building one big quoted string.
* **Failure surfaces as a string.** AEL errors come back in the tool's `error` field with the
  exception type name in front (e.g. `RuntimeError: ...`). Read the type, not just the text:
  it distinguishes "the AEL function rejected the arguments" from "the bridge could not reach
  the application".
* **Attached sessions run on the GUI thread.** A long AEL sweep freezes the window until it
  returns; there is no way to interrupt it (see `docs:getting-started/execution-modes`).
* **Availability differs by mode.** Some AEL entry points need the running application. Check
  `de.is_pde_app()` before assuming one is there.

Related: `docs:pydocs/howto/execution.html`, `docs:pydocs/howto/python_integration.html`.
