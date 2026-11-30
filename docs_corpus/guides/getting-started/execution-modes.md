# Execution Modes

The same `keysight.ads.de` API behaves differently depending on where the Python code runs.
This server gives you two modes, and picking the wrong one explains most "the attribute does
not exist" and "no workspace is open" surprises.

## The two modes

| | attached to a running ADS GUI | headless (this server calls it *local*) |
|---|---|---|
| started by | `connect_session` (needs a session from `list_sessions`) | `start_local_session` |
| where your code runs | inside the ADS application process, on its Qt main thread | inside our Python worker process |
| `de.is_pde_app()` | `True` — the ADS application is running | `False` in a bare interpreter; see below |
| GUI state you can see | the user's open window, selections, active workspace | none — nothing is drawn |
| what it is for | scripting what the user is looking at; anything needing the app | batch creation, CI, generating designs from a template |

`de.is_pde_app()` (`docs:api/keysight.ads.de`) is the portable way to ask which world you are
in: it returns `True` if the ADS application is running in this process. Branch on it before
touching app-only behaviour rather than letting an attribute error teach you the difference.

## What both modes need

Almost every design call needs an **open workspace**, and "created" is not "open":

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import os
import shutil
import keysight.ads.de as de
path = f"{SCRATCH}/my_wrk"                 # must end in _wrk
try:
    ws = de.open_workspace(path)     # attaches it as the active workspace
except RuntimeError:                 # raised when the workspace does not exist yet
    de.create_workspace(path)        # creates the tree; path must NOT exist yet
    ws = de.open_workspace(path)     # ...and still has to be opened
```

Until `open_workspace` succeeds, `de.active_workspace()` raises `No workspace is open.` and
`workspace_summary` reports no workspace. Call `workspace_summary` when in doubt — it reports
what is actually open right now instead of what you expect to be.

## Rules that come from running on the GUI thread (attached mode)

* One call at a time, and it blocks the user's UI while it runs. Batch your work into as few
  `execute_python` calls as you can instead of one call per property.
* There is **no way to interrupt** a running call. `notifications/cancelled` is recorded and
  ignored — the code is executing inside the user's application and killing our worker would
  not stop it.
* The session is shared with the human. Do not close windows or workspaces you did not open,
  and prefer reading first (`docs:pydocs/concepts/workspace_elements.html`).

## Pre-imported names

Both modes seed the same seven names (`de`, `db`, `tech`, `ael`, `subst`, `util`, `dataset`),
so snippets can use the short names — see the server instructions. `db` is
`keysight.ads.de.db_uu` (user units). Use `keysight.ads.de.db_dbu` explicitly only when the
task is about database units.

## Troubleshooting

| symptom | cause |
|---|---|
| `NameError: name 'de' is not defined` right after `start_local_session` | the worker interpreter is not an ADS one; see the error text, which names `HPEESOF_DIR` / `ADS_MCP_PYTHON` |
| `No workspace is open.` | created but not opened, or a path that does not end in `_wrk` |
| `Workspace directory already exists` | you pre-created the directory; `create_workspace` wants to create it |
| `RuntimeError: HPEESOF_DIR must be set.` | the worker has no ADS install to load |
| attribute missing only in headless mode | app-only API; check `de.is_pde_app()` and the module page `docs:api/keysight.ads.de.app` |

Related: `docs:getting-started/ael-bridge` for bulk operations, `docs:design/design-builder`
for building geometry by connectivity.
