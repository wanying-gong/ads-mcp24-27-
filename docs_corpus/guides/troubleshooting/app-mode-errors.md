# App Mode Errors

`de.is_pde_app()` tells you whether the **ADS application** is running in this process. Half of the
API surface assumes it is: `keysight.ads.de.app` (windows, menus, palettes, add-ons) and every AEL
word that reaches into the application. In a headless session those are not "partly available" —
they fail at import or at lookup, with messages that name neither the mode nor the fix. Everything
below is measured against a live headless session and a live workspace.

## What the two modes are

| | attached to a running ADS GUI | headless (`start_local_session`) |
|---|---|---|
| `de.is_pde_app()` | `True` | `False` (measured) |
| `keysight.ads.de.app` | importable | `ImportError` (measured, see below) |
| AEL application words | available | `RuntimeError: Did not find AEL word …` (measured) |
| `keysight.ads.de`, `db`, `subst`, `dataset` | available | available — this is what batch work is for |
| your code runs on | the user's UI thread | our worker process |

See `docs:getting-started/execution-modes` for how each mode is started.

## The one test to write before any app call

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil

import keysight.ads.de as de

WRK = f"{SCRATCH}/ads_guide_appmode_wrk"               # paths are inside the newly allocated SCRATCH directory
LIB = f"{SCRATCH}/ads_guide_appmode_lib"
shutil.rmtree(WRK, ignore_errors=True)
shutil.rmtree(LIB, ignore_errors=True)

de.create_workspace(WRK)                          # created is not opened
de.open_workspace(WRK, force=True)                # force: closes scratch left by an earlier run
de.create_new_library("app_lib", LIB)             # (name, path) — writable, no mode argument

print("is_pde_app     :", de.is_pde_app())
print("workspace      :", de.active_workspace().path)
print("writable libs  :", sorted(de.get_open_writable_library_names()))
```

Branch on `de.is_pde_app()` and **name the exception you are prepared for**. A broad
`except Exception:` around app code is how a wrong API name survives review: it swallows the
`AttributeError` from the typo along with the `ImportError` you were guarding against.

## `ImportError: cannot import name 'WorkspaceItemType' from '_pde_app.ui' (unknown location)`

**Symptom:** `import keysight.ads.de.app` (or `from keysight.ads.de.app import …`) fails headless
with exactly that text, no matter how many times you retry.

**Cause:** the module is there but its import needs the application process. Measured:
`find_spec("keysight.ads.de.app")` (from `importlib.util`) finds the file, and `keysight.ads.de.app`
is also in the API corpus with `Window`, `Menu`, `Addon`, `create_schematic_palette` and friends —
the corpus is generated from a full install, so **presence in the docs is not evidence that the
import works in your session**.

**Fix:** decide at runtime, and keep app-only work in one place:

```python
import importlib

import keysight.ads.de as de

try:
    app = importlib.import_module("keysight.ads.de.app")   # GUI-side: needs the application
except ImportError as exc:                                  # named — this is the headless signal
    print("no app module here:", exc)
    app = None

if app is not None:
    print("windows:", app.find_windows_by_type(0))          # app-only calls live behind that gate
```

`de.is_pde_app()` is the cheaper test when you just want to branch; the `try` above is what you
want when you need to log *why*. Both are safe to re-run: a failed import leaves no partially
initialised module behind (measured — the second attempt raises the identical `ImportError`).

## `RuntimeError: Did not find AEL word "…" in default vocabulary`

**Symptom:** an AEL call that works in the GUI throws here:

```python
from keysight.ads import ael

for word in ("get_global_var", "get_config_var"):            # the AEL words you wanted
    try:
        print(word, "->", getattr(ael.call, word)())
    except RuntimeError as exc:                               # named: the AEL side refused
        print(word, "-> RuntimeError:", exc)
```

Measured in a headless session:

```text
get_global_var -> RuntimeError: Did not find AEL word "get_global_var" in default vocabulary.
get_config_var -> RuntimeError: Did not find AEL word "get_config_var" in default vocabulary.
```

**Cause:** `ael.call` looks the name up in the AEL vocabularies **at call time**. Application
functions are registered by the running application, so a headless session has none of them. The
same applies to `ael.decl`: `ael.decl(vocab="ads").ads_path` fails with
`RuntimeError: Did not find AEL word "ads_path" in vocabulary "ads".`

**Fix — in order of preference:**

1. Use the Python API instead. `keysight.ads.de` and `keysight.ads.de.db_uu` do not need the
   application, and they give you typed objects instead of `AELValue`.
2. If the operation only exists in AEL, run it **attached** (`connect_session`) behind an
   `de.is_pde_app()` check.
3. Treat the message as a name-resolution failure, not a crash: it is raised by the call, so a
   loop over candidate words can keep going (that is what the block above does).

One thing that *does* work headless is the value layer, so you can still test conversion code
without an application:

```python
from keysight.ads.ael import AELValue

for value in (3, "hi"):
    v = AELValue(value)
    print(f"{value!r:6s}", v.ael_type_name(), v.is_null(), repr(v.as_python_value()))
```

Measured: `'int  False 3'` and `'string  False 'hi''` — `ael_type_name()` for the AEL-side type,
`is_null()` before you use it, `as_python_value()` to get a Python object back.

## `RuntimeError: Library "ads_rflib" is read-only` — the mode-independent one

Not every "the app is not here" shaped error is about the app. `keysight.ads.subst` works fully in
a headless session, which makes it a good smoke test that your worker is healthy:

```python
import keysight.ads.subst as subst

lib = de.get_open_library("app_lib")                # created by the first block of this page

subst.create_substrate(lib, "smoke_sub")
subst.save_substrate(lib, "smoke_sub")              # writes app_lib/substs/smoke_sub.subst
opened = subst.open_substrate(lib, "smoke_sub")
print("exists:", subst.substrate_exists(lib, "smoke_sub"), "opened:", opened)
print("unit   :", subst.get_unit("mil"), subst.unit_name(subst.get_unit("mil")),
      subst.unit_conversion_factor(subst.get_unit("mil")))
subst.delete_substrate(lib, "smoke_sub")
print("after delete:", subst.substrate_exists(lib, "smoke_sub"))
```

The failures here are about the **library**, not the mode. Measured messages:

| call | measured error |
|---|---|
| `subst.create_substrate(<ads_rflib>, "x")` | `RuntimeError: Library "ads_rflib" is read-only.` |
| `subst.open_substrate(lib, "never_saved")` | `RuntimeError: Failed to load substrate from "…/never_saved.subst".: The substrate file "…" does not exist.` |
| `subst.get_unit("furlong")` | `RuntimeError: Invalid unit "furlong".` |

```python
import keysight.ads.subst as subst

read_only = de.get_open_library("ads_rflib")         # standard library: open, not writable
try:
    subst.create_substrate(read_only, "not_yours")
except RuntimeError as exc:                           # named: this is a real diagnosis
    print("read-only lib  ->", exc)

for unit in ("mil", "mm", "um", "inch"):
    u = subst.get_unit(unit)
    print(f"{unit:5s}", u, subst.unit_name(u), subst.unit_conversion_factor(u))
```

`de.library_is_read_only(name)` and `de.get_open_writable_library_names()` answer the same question
before the call — use them instead of catching, when you are choosing where to write.

## Practical rules

* **Test the mode, then import.** `if de.is_pde_app():` in front of every
  `keysight.ads.de.app` use; never import it at module top level in code that also runs headless.
* **Name the exception** (`ImportError`, `RuntimeError`, `AttributeError`). `except Exception` hides
  both the mode problem and the typo.
* **Do not trust the docs as an availability test.** The corpus is built from a full install; the
  headless session is a subset of it.
* **Batch app work into one call** when you are attached: it runs on the user's UI thread and
  cannot be interrupted (`docs:getting-started/execution-modes`).
* **Keep scratch paths per page.** Each run allocates a new `SCRATCH` directory; cleanup is limited to
  paths created inside it.

Related: `docs:getting-started/execution-modes`, `docs:getting-started/ael-bridge`,
`docs:api/keysight.ads.de.app`, `docs:troubleshooting/import-errors`.
