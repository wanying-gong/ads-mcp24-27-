# Instructions

How to drive ADS through this MCP server: the session states your code can run in, the names that
are already bound when a session starts, the modules worth knowing, and the rules that keep a
session usable. This page is the human-readable twin of the instructions string the server itself
sends at initialization; where the two overlap, the server's text is authoritative, and every
measured claim below was taken from a live session.

## Session states

The server starts **idle**. Everything except `execute_python` works while idle.

| state | started by | where your Python runs | use it for |
|---|---|---|---|
| idle | (initial) | nowhere — tools only | `list_sessions`, `search_docs`, `get_docs`, discovery |
| remote | `list_sessions`, then `connect_session` | inside the live ADS application, on its Qt main thread (app mode) | scripting what the user is looking at |
| local | `start_local_session` | a standalone headless interpreter (automation mode), no GUI | scripted work that must not disturb the user's window; CI |

`disconnect_session` returns to idle; if the ADS process goes away the server also returns to idle
and the REPL state goes with it. In both connected modes `execute_python` talks to **one persistent
REPL namespace**: imports, variables and an opened workspace survive from one call to the next.

## The names you get for free

A session seeds these seven imports for you, in either mode, so a snippet can use the short names:

| alias | module | what lives there |
|---|---|---|
| `de` | `keysight.ads.de` | the design environment: workspaces, libraries, cells, netlisting, `is_pde_app()` |
| `db` | `keysight.ads.de.db_uu` | designs and their content — `create_schematic`, `create_layout`, `open_design`, `Instance`, `InstanceIter`, in **user** units |
| `tech` | `keysight.ads.de.tech` | layer/technology objects (`Layer`, `DerivedLayer`, `LayerSlice`, line types) for layout tech work |
| `ael` | `keysight.ads.ael` | the AEL bridge: `keysight.ads.ael.call` to invoke an AEL function, `keysight.ads.ael.decl` to look one up, `AELValue` for what comes back |
| `subst` | `keysight.ads.subst` | substrate stackup item classes (`SubstrateItem`, `LayerItem`, `InterfaceItem`, `ViaItem`) |
| `util` | `keysight.ads.util` | print/report helpers — the paper-size, orientation and colour-mode enums used by print jobs |
| `dataset` | `keysight.ads.dataset` | measurement datasets: `dataset.open`, `create_dataset`, `Dataset`, `VariableBlock.to_dataframe` |

For a standalone snippet you hand to a user, write the import out — `from keysight.ads.de import
db_uu as db` — so it also runs outside this server. Reach for `keysight.ads.de.db_dbu` only when the
user explicitly asks for database units; the two are not interchangeable at the type level. Simulation
is not in this table on purpose: `keysight.edatoolbox` (not pre-imported) carries the circuit
simulator, see `docs:skills/simulate-and-plot`.

## Rules

* **Look before you leap.** Unsure how to do something with the ADS Python API? Call `search_docs`
  or `get_docs` *before* attempting code. The API is broad, and reading beats trial-and-error, which
  burns execution time and leads to wrong conclusions about what is possible.
* **Prefer supported APIs over widget automation.** Public Python APIs first. If a task is UI-only
  and no Python API exists, prefer a verified `keysight.ads.ael.call` path. Do not inject Qt events
  into ADS widgets when a supported Python or AEL path exists.
* **A remote call runs on the user's GUI thread.** Anything touching `keysight.ads.de` in a remote
  session is marshalled onto ADS's Qt main thread, so a call that blocks blocks the GUI. Never loop
  forever in there.
* **Batch your work.** One tool call is one execution; put a sequence in a single `execute_python`
  body rather than making many small calls.
* **A running call cannot be interrupted.** `execute_python` runs to completion even if the host
  cancels — the code is already executing in the user's interpreter. Think before you launch a long
  job.
* **Hand off Nexus work deliberately.** Resolve the schematic and ensure the Nexus view exists here,
  then continue setup, execution and results through a Nexus MCP server if one is deployed. Do not
  substitute ADS classic simulation APIs for a Nexus request.
* **A remote session is shared with the user.** They may have changed the design since your last
  command; re-read state (`workspace_summary`, queries) instead of assuming your last write is still
  there.

## Before significant design work

Read these first, with `get_docs`:

- `docs:getting-started/execution-modes` — the two ways code runs here, what each needs, their failure modes
- `docs:getting-started/ael-bridge` — when to call AEL instead of the Python API, and how `AELValue` behaves
- `docs:design/design-builder` — building designs by connectivity rather than coordinates
- `docs:skills/open-workspace` — the one-call recipe for attaching a workspace
- `docs:skills/create-design` — the one-call recipe for the schematic and layout views
- `docs:skills/simulate-and-plot` — netlist, run headless, read the dataset back
- `docs:pydocs/howto/execution.html` — running Python in the different contexts (app vs automation mode)
- `docs:pydocs/howto/python_integration.html` — enabling Python support for a library
- `docs:pydocs/concepts/workspace_elements.html` — what lives where inside a workspace
- `docs:api/keysight.ads.de` — the module index for the design-environment API, with every member listed

`get_docs("")` lists every module plus the guide and example pages the corpus holds; `search_docs`
finds a member by name or topic when you do not know the path.

## Workspaces

* **Workspace > Library > Cell > View** is the ADS hierarchy. Most API calls require a workspace to
  be open first.
* **One workspace at a time.** Close the current one before opening another: `de.close_workspace()`
  then `de.open_workspace(path, force=True)`. Measured, the second call without `force` raises
  `RuntimeError: A workspace is already open.` before it even looks at your path.
* **A workspace directory must end in `_wrk`.** For a path without that suffix `de.open_workspace()`
  reports "The workspace does not exist", which is misleading.
* **Creating is not opening.** `de.create_workspace(path)` only builds the directory tree on disk —
  the path must *not* already exist (pre-creating it makes creation fail with "Workspace directory
  already exists"). The workspace becomes the session's active one only after `de.open_workspace(path)`;
  until then `de.active_workspace()` raises "No workspace is open." and `workspace_summary` reports no
  workspace. Sequence: `create_workspace(path)` if absent, then `open_workspace(path)`.
* `de.close_workspace()` takes **no arguments** — it closes whichever workspace is active.
* Call `workspace_summary` before assuming a library or cell is present — it reports what is actually
  open right now. Note that it is a *tool of this server*: there is no module-level
  `de.workspace_summary`, that attribute does not exist on `keysight.ads.de`.

## Which mode am I in?

One small thing to ask before you touch app-only behaviour, rather than letting an attribute error
teach you the difference:

```python
import keysight.ads.de as de
from keysight.ads.de import db_uu as db          # explicit, so the snippet also runs outside this server

print("app mode  :", de.is_pde_app())             # False in a local (headless) session
print("workspace :", de.workspace_is_open())      # False until de.open_workspace() has succeeded
print("db        :", type(db), "| user units, not db_dbu")
```

Related: `docs:getting-started/execution-modes`, `docs:getting-started/ael-bridge`,
`docs:troubleshooting/import-errors`, `docs:api/keysight.ads.de`.
