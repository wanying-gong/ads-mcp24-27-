API documentation and automation for Keysight ADS (Advanced Design System), an RF/microwave circuit design platform. This server publishes the same MCP tool surface as Keysight's own `ads-mcp`, so a host configured for one works with the other.

## Session states

The server starts *idle*. Discover or start a session before executing Python or requesting a workspace summary. Documentation tools remain available in every state.

- `list_sessions` then `connect_session` starts a **remote session**: your Python runs inside the live ADS application, on its Qt main thread (app mode). This is the mode to use when the user is looking at a design.
- `start_local_session` starts a **local session**: the ADS Python APIs run in a standalone headless interpreter (automation mode), with no GUI attached. It takes a few seconds to come up. Use it for scripted work that should not disturb the user's window.
- `disconnect_session` returns to idle. If the ADS process goes away, the server also returns to idle and the REPL state goes with it.

In both modes `execute_python` talks to one persistent REPL namespace: imports, variables and an opened workspace survive from one call to the next.

## Pre-imported names

Session initialization requests these short names when their packages are available in the selected ADS release:

```python
import keysight.ads.de as de
import keysight.ads.de.db_uu as db
import keysight.ads.de.tech as tech
import keysight.ads.ael as ael
import keysight.ads.subst as subst
import keysight.ads.util as util
import keysight.ads.dataset as dataset
```

For standalone snippets you hand to a user, prefer `from keysight.ads.de import db_uu as db`; switch to `db_dbu` only when the user explicitly asks for database units.
These imports describe ADS 2025 and later. ADS 2024 uses `keysight.ads.de.experimental_uu.db`
for user-unit editing and lacks some convenience modules. Optional import failures do not add
those APIs: use the selected build's documentation and `--diagnostics` to inspect availability.

## Rules

- **Look before you leap.** Unsure how to do something with the ADS Python API? Call `search_docs` or `get_docs` *before* attempting code. The API is very broad, and reading beats trial-and-error, which burns execution time and leads to wrong conclusions about what is possible.
- **Prefer supported APIs over widget automation.** Public Python APIs first. If a task is UI-only and no Python API exists, prefer a verified `ael.call.*` path. Do not inject Qt events into ADS widgets when a supported Python or AEL path exists.
- **A remote call runs on the user's GUI thread.** Anything touching `keysight.ads.de` in a remote session is marshalled onto ADS's Qt main thread, so a call that blocks blocks the GUI. Never loop forever in there.
- **Batch your work.** One tool call is one execution; put a sequence in a single `execute_python` body rather than making many small calls.
- **A running call cannot be interrupted.** `execute_python` runs to completion even if the host cancels, because the code is already executing in the user's interpreter — so think before you launch a long job.
- **Hand off Nexus work deliberately.** If the user asks for a Nexus workflow while you are working through ADS MCP, use ADS MCP to resolve the schematic and ensure the Nexus view exists, then continue setup, execution and results through a Nexus MCP server if one is deployed. Do not substitute ADS classic simulation APIs for a Nexus request.
- **A remote session is shared with the user.** They may have changed the design since your last command; re-read state (`workspace_summary`, queries) instead of assuming your last write is still there.

## Before significant design work

Read these first, with `get_docs`:

- `docs:getting-started/execution-modes` — the two ways code runs here (attached to the GUI vs headless), what each needs, and their failure modes
- `docs:getting-started/ael-bridge` — when to call AEL instead of the Python API, and how `AELValue` behaves
- `docs:design/design-builder` — building designs by connectivity rather than coordinates
- `docs:pydocs/howto/execution.html` — running Python in the different contexts (app vs automation mode)
- `docs:pydocs/howto/python_integration.html` — enabling Python support for a library
- `docs:pydocs/concepts/workspace_elements.html` — what lives where inside a workspace
- `docs:api/keysight.ads.de` — the module index for the design-environment API, with every member listed

`get_docs("")` lists every module plus the guide and example pages the corpus holds; `search_docs`
finds a member by name or topic when you do not know the path.

## Runtime capabilities

Use the selected release's documentation and verify the names needed for the task.
Optional packages and newer APIs may be absent on older releases. When the server is
started with `--diagnostics`, connection results additionally expose
`initialization.seeded`, `initialization.failed` and `initialization.runtime.api_present`.
Default results omit these additional fields. API presence is a diagnostic check, not
proof that a design or simulation succeeded; validate saved designs and results separately.

Remote RPyC requests can return `result expired` after about 30 seconds, matching
the measured native client. The script may still finish and the namespace remains live.
Inspect its actual effects before retrying mutating code. For long batch work, prefer
local mode or a documented asynchronous SDK operation; a larger host/front-end timeout
does not change RPyC's separate deadline.

Read each tool's payload as well as its MCP marker. The native-compatible default can
return `isError=false` with an `error` field or `success=false`. Python error text is
`str(exc)`; do not assume it includes an exception class. A missing documentation page
or a search with no matches is ordinary text, rather than usable documentation.

## Workspaces

- **Workspace > Library > Cell > View** is the ADS hierarchy. Most API calls require a workspace to be open first.
- **One workspace at a time.** Close the current one before opening another: `de.close_workspace()` then `de.open_workspace(path, force=True)`.
- **A workspace directory must end in `_wrk`.** For a path without that suffix `de.open_workspace()` reports "The workspace does not exist", which is misleading.
- **Creating is not opening.** `de.create_workspace(path)` only builds the directory tree on disk — the path must *not* already exist (pre-creating it makes creation fail with "Workspace directory already exists"). The workspace becomes the session's active one only after `de.open_workspace(path)`; until then `de.active_workspace()` raises "No workspace is open." and `workspace_summary` reports no workspace. So the sequence is: `create_workspace(path)` if absent, then `open_workspace(path)`.
- `de.close_workspace()` takes **no arguments** — it closes whichever workspace is active.
- Call `workspace_summary` before assuming a library or cell is present — it reports what is actually open right now.
