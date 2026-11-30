# Import Errors

Almost every `keysight.ads.*` import failure comes down to one of three things: the interpreter
answering you is **not an ADS interpreter**, the dotted name you typed is **not a module**, or the
module is **app-only** and there is no application running in this process. The exact strings below
are what a live session prints, so you can match on them instead of guessing which of the three you
are looking at.

## The three questions, in order

| question | call | a wrong answer means |
|---|---|---|
| which Python answered? | `sys.executable` | anything other than `…/tools/python/bin/python3` → nothing under `keysight.ads` can import |
| did the package resolve? | `find_spec("keysight.ads.de")` from `importlib.util` | `None` → that install is not on this interpreter's path |
| which mode am I in? | `de.is_pde_app()` | `False` → the app-only submodule cannot be imported here (see below) |

```python
import sys
from importlib.util import find_spec

import pkgutil

import keysight.ads as ads_pkg
import keysight.ads.de as de

print("interpreter :", sys.executable)
for name in ("keysight.ads", "keysight.ads.de", "keysight.ads.de.app"):
    print(f"{name:24s}", "found" if find_spec(name) else "NOT FOUND")
print("submodules  :", sorted(m.name for m in pkgutil.iter_modules(ads_pkg.__path__)))
print("is_pde_app  :", de.is_pde_app())
```

Measured in a headless ADS 2027 session, that prints an interpreter under
`/usr/local/ADS2027/tools/python/bin/python3`, `found` for all three names, `False` for the mode
test, and this submodule list: `_de`, `_deprecation`, `ael`, `ann`, `ctle_editor`, `datalink`,
`dataset`, `dds`, `de`, `emtools`, `hsd`, `pcb`, `sparamtoolkit`, `subst`.

Two details worth knowing from the same block:

* `keysight.ads` is a **namespace package** — it has no `__file__` of its own, only search
  locations, and there are two of them (a `site-packages` one and a `packages` one). Do not test
  for the install by checking that one path exists; test with `find_spec`.
* `find_spec` **does not execute the module body**, which is why it reports `keysight.ads.de.app`
  as found even in a session that cannot import it. That makes it the right first probe: it tells
  you "installed" apart from "usable right now".
* There is no `app` at the top level — it is `keysight.ads.de.app`.

## `ModuleNotFoundError: No module named 'keysight'`

**Cause:** the interpreter is a plain Python. `keysight` is not on PyPI and cannot be pip-installed;
it ships inside the ADS install and only the bundled interpreter has it on its path.

**Fix:** run under the ADS interpreter (`<ADS install>/tools/python/bin/python3`). For this MCP
server that means the worker has to be started with `ADS_MCP_PYTHON` pointing at it — when it is
not, the server itself says so in the `start_local_session` error text rather than failing here
(see `docs:getting-started/execution-modes`). The same message with a longer name tells you the
package is there but the piece is not:

```python
import importlib

name = "keysight.ads.de." + "nothere"              # any wrong module name behaves like this
try:
    importlib.import_module(name)                  # not a module — the typo case
except ModuleNotFoundError as exc:                 # specific: this is the "no such module" case
    print("ModuleNotFoundError:", exc)
```

Measured: `ModuleNotFoundError: No module named 'keysight.ads.de.nothere'` — the module you asked
for does not exist, and the useful part of the message is that the **whole dotted name** appears in
it: `No module named 'keysight'` (the install is missing from this interpreter) and
`No module named 'keysight.ads.de.nothere'` (one wrong segment in an otherwise good path) are
different bugs, so read the name to the end.

## `ImportError: cannot import name 'X' from 'keysight.ads.de'`

**Cause:** the module imported fine; the attribute you asked for does not exist in it. This is the
message you get for a mistyped or renamed function, and it names both the symbol and the file it
looked in:

```python failing
from keysight.ads.de import not_a_thing        # deliberately fake: shows the exact message
```

Measured: `ImportError: cannot import name 'not_a_thing' from 'keysight.ads.de'
(/usr/local/ADS2027/tools/python/packages/keysight/ads/de/__init__.py)`.

Before you go looking for the module, check the name against the corpus you are shipped:
`search_docs` (and, for the locally built, tested corpora, the `docs` table's `name` column) is authoritative for
what exists. Two names that come up often and **do not exist** anywhere: `db.create_instance` and
`de.new_sheet` — both raise `AttributeError`, and neither has a row in any corpus we ship.

## `keysight.ads.de.app`: found, but not importable here

**Symptom:** you reach for the application API and get

```text
ImportError: cannot import name 'WorkspaceItemType' from '_pde_app.ui' (unknown location)
```

**Cause:** `keysight.ads.de.app` is the GUI-side module; its import needs the running ADS
application. In a headless (local) session the import fails — measured, twice in a row, and the
failed import leaves nothing half-loaded behind, so retrying is safe.

**Symptom (the same bug from the other side):**

```text
AttributeError: module 'keysight.ads.de' has no attribute 'app'
```

**Cause:** `import keysight.ads.de` does **not** pull in the `app` submodule; `keysight.ads.de.app`
has to be imported by name, and in a headless session that import is the thing that fails.

**Fix:** ask which mode you are in first, and only import the app module when there is an
application to talk to:

```python
import importlib

import keysight.ads.de as de

if de.is_pde_app():                                # True only inside the running application
    app = importlib.import_module("keysight.ads.de.app")
    print("app window:", app.current_window())
else:
    print("headless session: keysight.ads.de.app is not importable; use the de/db surface")
```

`de.is_pde_app()` is the only portable mode test — see `docs:getting-started/execution-modes` and
`docs:troubleshooting/app-mode-errors` for what else the headless session does and does not have.

## The seven pre-imported names, and the one that surprises people

Both execution modes seed the same seven names, so snippets work without imports. They are **not**
all one-to-one with module names, and `db` is the one that costs people time:

```python
import keysight.ads.ael as ael_mod
import keysight.ads.dataset as dataset_mod
import keysight.ads.de as de_mod
import keysight.ads.de.db_uu as db_uu_mod
import keysight.ads.de.tech as tech_mod
import keysight.ads.subst as subst_mod
import keysight.ads.util as util_mod

for m in (de_mod, db_uu_mod, tech_mod, ael_mod, subst_mod, util_mod, dataset_mod):
    print(f"{m.__name__:30s}")
```

| alias | real module | note |
|---|---|---|
| `de` | `keysight.ads.de` | workspace / library / cell objects |
| `db` | `keysight.ads.de.**db_uu**` | user units — **not** `keysight.ads.de.db` |
| `tech` | `keysight.ads.de.tech` | layout technology objects |
| `ael` | `keysight.ads.ael` | the AEL bridge (`docs:getting-started/ael-bridge`) |
| `subst` | `keysight.ads.subst` | substrates and materials |
| `util` | `keysight.ads.util` | thin: the public names live under `keysight.ads.util._print` |
| `dataset` | `keysight.ads.dataset` | dataset files, no simulator needed |

`keysight.ads.de.db` **is** a real module — the shared, unit-agnostic design types — but it is a
different module from `keysight.ads.de.db_uu`, and the seeded `db` is the latter. If you need
database units, import `keysight.ads.de.db_dbu` explicitly; the two are not interchangeable at the
type level.

To check a name before you write it into a script, test the module rather than trusting memory:

```python
from keysight.ads.de import db_uu as db

for name in ("create_schematic", "open_design", "find_instance", "create_instance", "new_sheet"):
    print(f"{name:20s}", hasattr(db, name))
```

Measured: the first three are `True`, `create_instance` and `new_sheet` are `False`. That is a
`False` you can afford in a REPL; the same wrong name buried in a loop is an `AttributeError` at
the worst moment.

Related: `docs:getting-started/execution-modes` (modes and `ADS_MCP_PYTHON`),
`docs:troubleshooting/app-mode-errors` (what else needs the application),
`docs:troubleshooting/workspace-errors` (the first thing that fails *after* the imports work).
