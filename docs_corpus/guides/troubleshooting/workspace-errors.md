# Workspace Errors

Nearly every design call needs an open workspace, and almost all workspace failures are one of
three mistakes: the workspace was **created but never opened**, the **path is wrong**, or
**another workspace is already open**. The strings below are the exact text a live ADS session
prints (measured against an ADS 2027 session), so you can match on them instead of guessing.

## The three questions to ask first

| question | call | what a wrong answer means |
|---|---|---|
| is any workspace open? | `de.workspace_is_open()` | `False` → every `db.*` design call will fail |
| which one is active? | `de.active_workspace()` | raises `RuntimeError: No workspace is open.` |
| is this handle still live? | `de.Workspace.is_open` | `False` → the workspace was closed; the handle is stale |

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil
import keysight.ads.de as de

WRK = f"{SCRATCH}/ads_guide_ws_wrk"                    # ADS workspace directories end in _wrk
shutil.rmtree(WRK, ignore_errors=True)           # paths are inside the newly allocated SCRATCH directory

print("before          :", de.workspace_is_open())
de.create_workspace(WRK)                         # creates the tree on disk...
print("after create    :", de.workspace_is_open())
ws = de.open_workspace(WRK)                      # ...this is the call that makes it active
print("after open      :", de.workspace_is_open())
print("active workspace:", de.active_workspace().path)
print("handle is_open  :", ws.is_open)
```

**`create_workspace` does not open the workspace it just created.** That single fact explains
most of the traffic in this section: `create_workspace` returns a `Workspace` object, which
tempts you to keep using it, and every method on it then fails with
`RuntimeError: The workspace "/tmp/ads_guide_ws_wrk" is not open.` (measured). `open_workspace`
is what attaches it.

## `RuntimeError: No workspace is open.`

Raised by `de.active_workspace()` and `de.close_workspace()` when nothing is attached — including
the case where you created the directory five lines ago. Fix: call `de.open_workspace(path)`, or
test first with `de.workspace_is_open()` instead of catching the exception.

```python
import keysight.ads.de as de

if not de.workspace_is_open():                   # the check that costs nothing
    print("nothing open; opening", f"{SCRATCH}/ads_guide_ws_wrk")
    de.open_workspace(f"{SCRATCH}/ads_guide_ws_wrk")

ws = de.active_workspace()
print("open:", de.workspace_is_open(), "path:", ws.path, "is_open:", ws.is_open)
print("libraries in the workspace:", len(ws.library_names), "writable:", sorted(ws.writable_library_names))
```

## `Failed to open workspace "…".: <reason>`

`de.open_workspace` reports the real reason *after* the colon, and there are three of them.
Which one you get tells you what to fix — but note that ADS only checks the path once it has
decided no workspace is in the way (see the next section), so reproduce these with nothing open:

| message after the colon | cause | fix |
|---|---|---|
| `The workspace does not exist.` | no directory at that path | `de.create_workspace(path)` first, then `open_workspace` |
| `Library definition file not found.` | the directory exists but has no `lib.defs` — it is a plain directory, not a workspace | create it, or point at the real workspace root |
| `The workspace is not a directory.` | the path is a file | you are one level too deep, or the name is wrong |

```python
import os
import shutil
import keysight.ads.de as de

MISSING = f"{SCRATCH}/ads_guide_ws_missing_wrk"
PLAIN = f"{SCRATCH}/ads_guide_ws_notws"
NOTAFILE = f"{SCRATCH}/ads_guide_ws_afile"
for p in (MISSING, PLAIN, NOTAFILE):
    if os.path.isdir(p):
        shutil.rmtree(p)
    elif os.path.exists(p):
        os.remove(p)
os.makedirs(PLAIN)                               # exists, but is not a workspace
open(NOTAFILE, "w").write("not a workspace either\n")

de.close_workspace()                             # nothing open, so the path is really tested
for p in (MISSING, PLAIN, NOTAFILE):
    try:
        de.open_workspace(p)
    except RuntimeError as exc:                  # named on purpose: this is the message you want
        print(f"{p:34s} -> {exc}")

de.open_workspace(f"{SCRATCH}/ads_guide_ws_wrk")       # put the example back the way it was
```

`de.directory_is_workspace(path)` answers the same question without an exception: `True` only for
a directory ADS recognises as a workspace. `de.directory_might_be_workspace(path)` is the laxer
version — use it when you are scanning candidate directories and want fewer false negatives.

## `RuntimeError: A workspace is already open.`

`de.open_workspace` checks this **before** it looks at your path, so a typo in the second path
still reports "already open" and never mentions the typo. Two ways out:

* `de.close_workspace()` — but the documented behaviour is that it *closes modified files without
  saving*, so treat it as discarding work;
* `de.open_workspace(path, force=True)` — same effect (the docs say `force` closes the currently
  open workspace, discarding unsaved changes), in one call.

```python
import shutil
import keysight.ads.de as de

WRK = f"{SCRATCH}/ads_guide_ws_wrk"
OTHER = f"{SCRATCH}/ads_guide_ws_other_wrk"
shutil.rmtree(OTHER, ignore_errors=True)
de.create_workspace(OTHER)

try:
    de.open_workspace(OTHER)                     # another workspace is still active
except RuntimeError as exc:
    print("second open      ->", exc)

de.open_workspace(OTHER, force=True)             # closes the current one, then opens this
print("now active       ->", de.active_workspace().path)
de.open_workspace(WRK, force=True)               # back to the example's own workspace
print("back to          ->", de.active_workspace().path)
```

## The handle you kept is not the handle ADS is using

`de.active_workspace()` builds a new Python object on every call, so `is` comparisons between two
handles are always false even when both name the same workspace. Compare paths (or close the
loop and re-read `is_open`) instead:

```python
import keysight.ads.de as de

ws = de.active_workspace()
print("same object  :", de.active_workspace() is ws)          # False, always
print("same workspace:", de.active_workspace().path == ws.path)  # True — this is the test to write
```

## Libraries: open, readable and writable are three different things

A workspace can *know* a library and still not have it open, and an open library can be
read-only. Measured messages:

| call | measured result |
|---|---|
| `de.library_is_open("nope")` | `False` — no exception |
| `de.get_open_library("nope")` | `RuntimeError: Failed to get data for library "nope".  The library is not open.` |
| `db.create_schematic("ads_rflib:foo:ads_schematic")` | `RuntimeError: Error creating empty design: "ads_rflib:foo:ads_schematic": Library is not writable.` |
| `de.create_new_library("guide_lib", <existing path>)` | `RuntimeError: Failed to create new library "guide_lib".: Library path "…" already exists.` |
| `de.create_new_library("only_name")` | `TypeError: create_new_library() missing 1 required positional argument: 'library_path'` |
| `ws.open_library("ghost", "/tmp/no_such_lib")` | `RuntimeError: Failed to open library "ghost".: Library path "/tmp/no_such_lib" does not exist.` |

```python
import shutil
import keysight.ads.de as de

LIB = f"{SCRATCH}/ads_guide_ws_lib"
shutil.rmtree(LIB, ignore_errors=True)

print("ads_rflib open      :", de.library_is_open("ads_rflib"))
print("ads_rflib read-only :", de.library_is_read_only("ads_rflib"))
print("writable libraries  :", sorted(de.get_open_writable_library_names()))
try:
    de.get_open_library("guide_lib")             # not created yet
except RuntimeError as exc:
    print("get_open_library    ->", exc)

lib = de.create_new_library("guide_lib", LIB)    # (name, path); writable, no mode argument
print("created             :", lib.name, "writable:", lib.is_writable, "open:", lib.is_open)
try:
    de.create_new_library("guide_lib", LIB)      # same path twice
except RuntimeError as exc:
    print("duplicate create    ->", exc)
```

There is no module-level `de.open_library` — that name does not exist; opening a library that the
workspace already knows about is the method `de.Workspace.open_library(lib_name, lib_path=None,
mode=…)`, and `create_new_library` is the one that both creates and hands you a writable library.

One measured trap worth knowing: `de.close_library("ads_rflib")` succeeds, and the standard
library then **cannot be reopened by name** — `de.active_workspace().open_library("ads_rflib")`
fails with `Failed to open library "ads_rflib".: Library path "" does not exist.` because the
path came from the workspace state you just closed. Close libraries you created; leave the
standard libraries alone.

Related: `docs:getting-started/execution-modes` (which mode you are in), `docs:api/keysight.ads.de`
for the module page, `docs:api/keysight.ads.de.Workspace` for the object, and
`docs:troubleshooting/transaction-errors` for what happens to edits after the workspace is open.
