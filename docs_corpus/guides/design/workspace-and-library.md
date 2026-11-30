# Workspace and library

Before any design call can reach a cell, two things have to be attached to the session: a
**workspace** — the `…_wrk` directory that holds `lib.defs`, the designs and the simulation data —
and a **library** that is open *for writing* inside it. A session has room for exactly one open
workspace, so the useful questions are not "can I open one" but "which one do I have, is it mine,
and may I write into the library I am about to create in it".

This page is that setup path, top to bottom, plus the state queries that tell you what you actually
got. Two neighbouring pages cover adjacent ground: `docs:skills/open-workspace` is the 30-second
version of the open call, and `docs:troubleshooting/workspace-errors` is the full measured failure
catalogue. This one is the design-side walkthrough and does not repeat their tables.

The blocks run in order in one ADS session and share the names defined in the first block, the way
a reader following the page would. Every path they create is unique to the run
(`/tmp/gwr<letters>_wrk`, letters only so the derived library name stays a legal ADS identifier) and
is deleted again in the last block.

## 1. Ask what is open before you open anything

| what you want to know | call | what a wrong answer costs you |
|---|---|---|
| is any workspace attached? | `de.workspace_is_open()` → `bool` | `False` — no library and no design call can work |
| which one is it? | `de.active_workspace()` → `Workspace` | raises `RuntimeError: No workspace is open.` |
| is this handle still live? | `de.Workspace.is_open` | `False` — it was closed underneath you; re-read `de.active_workspace()` |
| is that library open at all? | `de.library_is_open(name)` → `bool` | `False`, and it does not raise — that one is on you |
| may I write into it? | `de.library_is_read_only(name)`, `de.Library.is_writable` | a `RuntimeError` whose text ends `Library is not writable.`, three calls later |

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import os
import keysight.ads.de as de

TAG = "gwr" + "".join(chr(ord("a") + int(d)) for d in f"{os.getpid():05d}")
WRK = f"{SCRATCH}/{TAG}_wrk"                       # ADS workspace directories end in _wrk
OTHER = f"{SCRATCH}/{TAG}_other_wrk"
LIB = f"{TAG}_lib"

print("workspace_is_open:", de.workspace_is_open())     # False in a clean headless session
if de.workspace_is_open():                               # e.g. running inside the ADS application
    ws = de.active_workspace()
    print("already attached:", ws.path)
    print("open libraries  :", sorted(ws.library_names))
    print("writable        :", sorted(ws.writable_library_names))
```

`de.active_workspace()` is the only one of those that raises, and it is the message you see most:

```python failing
import keysight.ads.de as de

de.active_workspace()                        # nothing is attached in a clean session
```

Measured: `RuntimeError: No workspace is open.` — the same text `de.close_workspace()` produces when
there is nothing to close. Test with `de.workspace_is_open()` rather than catching it, and never
close a workspace your code did not open: `de.close_workspace()` takes no arguments and its
documented behaviour is that it closes modified files **without saving** (the app-mode equivalent,
for a session attached to a running ADS, is `keysight.ads.de.app.prompt_and_save_modified_workspace`).

## 2. Create a workspace, then open it

`de.create_workspace(path)` builds the directory tree and returns a `Workspace` object; it does
**not** attach it, and the path must not exist yet. `de.open_workspace(path)` is the call that makes
a workspace active.

```python
import os
import shutil
import keysight.ads.de as de

shutil.rmtree(WRK, ignore_errors=True)        # paths are inside the newly allocated SCRATCH directory
de.create_workspace(WRK)

print("created, still not open:", de.workspace_is_open())     # False — creating is not opening
ws = de.open_workspace(WRK)                                   # this line is the attach
print("active              :", de.active_workspace().path)
print("handle is_open      :", ws.is_open, "| path:", ws.path)
print("lib.defs            :", ws.lib_defs_file, "| exists:", os.path.isfile(ws.lib_defs_file))
print("open libraries      :", len(ws.library_names))
print("writable libraries  :", sorted(de.get_open_writable_library_names()))
de.close_workspace()                        # nothing of ours to lose; keeps the next block clean
```

`ws.lib_defs_file` is the workspace's library-definitions file — the text file that records which
libraries the workspace refers to, as `DEFINE <name> <path>` lines with `ASSIGN <name> libMode
shared` beside the ones meant to be written. A library being *named* there and being readable are
different states; the queries in section 5 are what tell them apart.

## 3. Open a workspace that already exists

Reopening is the same call. Use the predicates first when the path came from a user, a config file
or a directory scan: they answer with a `bool` instead of an exception, which is the difference
between a check and a try/except.

```python
import keysight.ads.de as de

print("directory_is_workspace      :", de.directory_is_workspace(WRK))
print("directory_might_be_workspace:", de.directory_might_be_workspace(WRK))
if not de.workspace_is_open():
    de.open_workspace(WRK)                  # a workspace directory can be reopened any number of times
print("active:", de.active_workspace().path)
```

`de.directory_is_workspace(path)` is the strict test; `de.directory_might_be_workspace(path)` is the
laxer one for scanning candidate directories where a false negative costs more than a false
positive. Run either one on a candidate *directory* before you ask ADS to create or open something
there. There is no `de.directory_is_library()` — that name does not exist in either locally built, tested corpus;
whether a library directory is usable is decided by opening it (section 4) or by asking an open one
about itself (section 5).

## 4. Create the library you will write into

`de.create_new_library(library_name, library_path)` both creates the directory and opens the result
for writing — no mode argument, no second call. The path must **not** exist; ADS creates it.

```python
import keysight.ads.de as de

print("open before:", de.library_is_open(LIB))               # False, no exception
try:
    de.get_open_library(LIB)
except RuntimeError as exc:
    print("get_open_library ->", exc)

lib = de.create_new_library(LIB, f"{WRK}/{LIB}")             # (name, path)
print("created    :", lib.name, "| path:", lib.path)
print("writable   :", lib.is_writable, "| read_only:", lib.is_read_only, "| is_open:", lib.is_open)

try:
    de.create_new_library(LIB, f"{WRK}/{LIB}")               # same path a second time
except RuntimeError as exc:
    print("duplicate create ->", exc)

print("writable list:", sorted(de.get_open_writable_library_names()))
```

Measured, with the names above: `RuntimeError: Failed to get data for library "…".  The library is
not open.` for the unknown name, and `RuntimeError: Failed to create new library "…".: Library path
"…" already exists.` for the duplicate. Recovery for the duplicate is not "try again" — it is
`de.get_open_library(name)` if the library is already open, or a different path.

Two names people reach for here and do not find: `de.create_library` and
`de.Workspace.create_library` do not exist. The create-and-open call is the module-level
`de.create_new_library(name, path)` (documented as an alias for `keysight.ads.de.Library.create`),
and the *attach something that is already on disk* pair is
`de.Workspace.add_library(library_name, library_path, mode=…)` /
`de.Workspace.remove_library(library_name, library_path)`.

## 5. List what is available, and what is writable

Open, readable and writable are three states, and the module gives you one call per question:

| question | call | shape |
|---|---|---|
| which libraries are open? | `de.Workspace.library_names` | `set[str]`, read-only libraries included |
| which may I write into? | `de.Workspace.writable_library_names`, `de.get_open_writable_library_names()` | `set[str]` |
| hand me the object | `de.get_open_library(name)`, `ws.libraries[name]` | `Library` |
| is *this* library open? | `de.library_is_open(name)` | `bool`, never raises |
| is it read-only? | `de.library_is_read_only(name)`, `de.Library.is_read_only`, `de.Library.is_writable` | `bool` |
| where does it live? | `de.get_path_to_open_library(name)` | `Path`, or `None` if not open |
| does it belong to this workspace? | `de.is_open_library_in_workspace(name_or_lib)` | `bool` — needs the path to be inside the workspace |

```python
import keysight.ads.de as de

ws = de.active_workspace()
print("library_names          :", sorted(ws.library_names))
print("writable_library_names :", sorted(ws.writable_library_names))
print("writable subset of open:", set(ws.writable_library_names) <= set(ws.library_names))

for name in sorted(ws.library_names):
    # library_is_open / is_open_library_in_workspace answer with a bool; de.get_open_library(name)
    # (or ws.libraries[name]) is the call that hands you the Library itself.
    print(f"  {name:26s} open={de.library_is_open(name)} "
          f"inside_workspace={de.is_open_library_in_workspace(name)}")

ours = de.get_open_library(LIB)
print("ours                     :", ours.name, "writable=", ours.is_writable,
      "read_only=", ours.is_read_only, "path=", ours.path)
if de.library_is_open("ads_rflib"):                            # the standard library is a good control
    std = de.get_open_library("ads_rflib")
    print("ads_rflib                : writable=", std.is_writable, "read_only=", std.is_read_only)

de.close_library(LIB)
print("after close_library    : open=", de.library_is_open(LIB),
      "path=", de.get_path_to_open_library(LIB))              # None: not open any more
back = de.active_workspace().open_library(LIB, f"{WRK}/{LIB}")  # documented default is READ_ONLY
print("reopened               : writable=", back.is_writable,
      "read_only=", back.is_read_only,
      "| writable list:", sorted(de.active_workspace().writable_library_names))
```

Whether the standard Keysight libraries are already open is a property of the workspace you opened,
not of the API — ask `de.library_is_open("ads_rflib")` instead of assuming either answer. To open
something writable again, pass the documented mode string to `de.Workspace.open_library` /
`de.Library.open` (`mode="Shared"`, or a member of `keysight.ads.de._pde.LibraryMode`: `SHARED`,
`NON_SHARED`, `READ_ONLY`); `de.create_new_library` needs no mode because it always opens writable.

Three calls people expect here do not exist: `de.get_open_library_names()`,
`de.library_is_writable()` and `de.get_library_path()`. The replacements are
`de.Workspace.library_names`, the pair `de.library_is_read_only(name)` /
`de.Library.is_writable`, and `de.get_path_to_open_library(name)` (or `de.Library.path` on an open
library). There is also no API that hands you the libraries *named in* `lib.defs` but not open, as a
set or otherwise — `de.Workspace.library_names` lists open libraries only, so read
`de.Workspace.lib_defs_file` yourself when you need the file's contents.

## 6. The one-workspace rule

`de.open_workspace` refuses a second workspace **before** it looks at your path, so a mistyped
second path is reported as "already open" and the typo is never mentioned. Two ways out:
`de.close_workspace()` first, or `de.open_workspace(path, force=True)`, which does the same thing in
one call and discards unsaved changes.

```python
import shutil
import keysight.ads.de as de

shutil.rmtree(OTHER, ignore_errors=True)
de.create_workspace(OTHER)
before = de.active_workspace().path

try:
    de.open_workspace(OTHER)               # another workspace is still active
except RuntimeError as exc:
    print("second open ->", exc)

de.open_workspace(OTHER, force=True)       # closes the current one, discarding unsaved changes
print("now active  ->", de.active_workspace().path)
de.open_workspace(before, force=True)      # back to the workspace this page created
print("back to     ->", de.active_workspace().path)
```

Measured: `RuntimeError: A workspace is already open.` In a session attached to a user's ADS
application, "close the current one" means closing *the user's* workspace, so prefer checking
`de.workspace_is_open()` and comparing `de.active_workspace().path` over reaching for `force`.

## 7. Path errors: three messages, three fixes

`de.open_workspace` reports the reason after the colon, and it only gets that far when nothing else
is in the way — which is why the block below closes the workspace first.

| the message ends with | what is wrong | the fix |
|---|---|---|
| `The workspace does not exist.` | no directory at that path | `de.create_workspace(path)`, then `de.open_workspace(path)` |
| `Library definition file not found.` | a plain directory: no `lib.defs` in it | you are pointing at the wrong root, or it was never a workspace |
| `The workspace is not a directory.` | the path is a file | usually one level too deep, or the wrong name |

```python
import os
import shutil
import keysight.ads.de as de

MISSING = f"{SCRATCH}/{TAG}_nope_wrk"           # never created
PLAIN = f"{SCRATCH}/{TAG}_plain"                # a directory that is not a workspace
NOTAFILE = f"{SCRATCH}/{TAG}_afile"             # a file
for p in (PLAIN, NOTAFILE):
    if os.path.isdir(p):
        shutil.rmtree(p)
    elif os.path.exists(p):
        os.remove(p)
os.makedirs(PLAIN)
with open(NOTAFILE, "w") as fh:
    fh.write("not a workspace either\n")

if de.workspace_is_open():
    de.close_workspace()                   # ours, created above; nothing unsaved in it
for path in (MISSING, PLAIN, NOTAFILE):
    try:
        de.open_workspace(path)
    except RuntimeError as exc:
        print(f"{os.path.basename(path):18s} -> {exc}")
```

Those three tails are what a live ADS session prints for those three inputs — the block above prints
them for your install. Match on the tail after `.:` rather than the whole sentence. All three are
`RuntimeError`, not
`FileNotFoundError`, not `NotADirectoryError` — so catch `RuntimeError` if you want to branch on
them, and `de.directory_is_workspace(path)` if you would rather not branch at all.

## 8. Permissions: pre-check, do not parse

There is no ADS API for this — no permission or writability query in `keysight.ads.de` exists for
either a workspace or a library directory. What you get instead is the OS failure wrapped by the DE
layer, in whatever words your platform supplies, so the recovery is to test before you ask:
`os.access(path, os.W_OK)` on the **parent** directory (ADS creates the leaf itself), and
`os.access(path, os.R_OK | os.W_OK)` when a shared library lives on a mounted volume.

```python
import os
import shutil
import keysight.ads.de as de

de.open_workspace(WRK, force=True)         # the page's own workspace, for the write below
RO_PARENT = f"{SCRATCH}/{TAG}_ro"
if os.path.isdir(RO_PARENT):
    os.chmod(RO_PARENT, 0o700)
    shutil.rmtree(RO_PARENT)
os.makedirs(RO_PARENT)
os.chmod(RO_PARENT, 0o500)                 # r-x: readable, not creatable

if os.access(RO_PARENT, os.W_OK):
    print("this filesystem lets us write anyway; nothing to demonstrate")
else:
    try:
        de.create_new_library(f"{TAG}_ro_lib", f"{RO_PARENT}/{TAG}_ro_lib")
        print("create_new_library -> unexpectedly succeeded")
    except (RuntimeError, OSError) as exc:  # the DE layer or the OS; catch both
        print("create_new_library ->", type(exc).__name__, "|", exc)   # prints your platform's wording

os.chmod(RO_PARENT, 0o700)
shutil.rmtree(RO_PARENT, ignore_errors=True)

de.close_workspace()                       # closes modified files without saving
shutil.rmtree(WRK, ignore_errors=True)     # the library created in section 4 lives inside it
shutil.rmtree(OTHER, ignore_errors=True)
for path in (MISSING, PLAIN, NOTAFILE):    # the scratch paths from section 7
    if os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)
print("after cleanup, workspace_is_open:", de.workspace_is_open())
try:
    de.close_workspace()                   # and closing twice is an error, not a no-op
except RuntimeError as exc:
    print("second close ->", exc)
```

The same `os.access` pre-check covers `de.create_workspace` in a read-only parent, which fails the
same way and for the same reason. One more permission-shaped failure worth recognising: a library
opened `READ_ONLY`, or one that is writable in ADS but read-only on disk, is reported by
`de.Library.is_writable` as `False` — that is the query to make before a batch of edits, because the
alternative is one `RuntimeError` per design.

Related: `docs:troubleshooting/workspace-errors` (measured catalogue, including the libraries you
should not close), `docs:skills/open-workspace`, `docs:skills/create-design` (the next step once a
writable library exists), `docs:api/keysight.ads.de`, `docs:api/keysight.ads.de/Workspace`.
