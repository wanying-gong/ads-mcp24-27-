# Open a Workspace

`de.open_workspace(path)` is the call that attaches a workspace directory to the session. Until it
has returned, nothing in `keysight.ads.de` can reach a design: `de.active_workspace()` raises
`RuntimeError: No workspace is open.` and every `db.*` call fails the same way. Use it at the top of
any job that reads or writes designs — including immediately after `de.create_workspace(path)`,
which only builds the directory tree on disk.

**When you need it:** as the first statement of a script that touches libraries, cells or designs;
to switch to another workspace; to re-attach after `de.close_workspace()`. You do not need it when
the workspace you want is already the active one — ask with `de.workspace_is_open()` and
`de.active_workspace().path` (or the server's `workspace_summary` tool) before opening a second one.

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil

import keysight.ads.de as de

PATH = f"{SCRATCH}/skill_open_workspace_wrk"            # ADS workspace directories end in _wrk
shutil.rmtree(PATH, ignore_errors=True)           # paths are inside the newly allocated SCRATCH directory

try:
    ws = de.open_workspace(PATH)                  # the call that actually attaches it
except RuntimeError as exc:                        # named: raised when the path is not a workspace
    print("open_workspace ->", exc)
    de.create_workspace(PATH)                      # builds the tree; the path must not exist yet
    ws = de.open_workspace(PATH)                   # ...and still has to be opened

print("active   :", de.active_workspace().path)
print("is_open  :", de.workspace_is_open(), "| handle:", ws)
print("libraries:", len(ws.library_names), "writable:", sorted(de.get_open_writable_library_names()))

de.close_workspace()                               # no arguments; closes whichever one is active
try:
    de.active_workspace()
except RuntimeError as exc:
    print("after close ->", exc)
```

**What you get back:** a `de.Workspace` object for the directory you named — measured
`<Workspace "/tmp/skill_open_workspace_wrk">`. The useful members are `ws.path` (a `Path`),
`ws.library_names` (the `set[str]` the workspace knows, standard libraries included) and
`ws.is_open`. `de.get_open_writable_library_names()` is the separate question of what you may
*write* into, which for a fresh workspace is only the libraries you created. The live workspace is
whatever `de.active_workspace()` returns right now: a handle you kept from earlier goes stale when
the workspace is closed, so compare `path` values rather than handles, and re-read `is_open`
before using an old one.

Measured behaviour, so you can match on it instead of guessing:

| situation | what the call does | what to do |
|---|---|---|
| no directory at that path | `RuntimeError: Failed to open workspace "…".: The workspace does not exist.` | `de.create_workspace(path)`, then `open_workspace(path)` |
| directory exists but is not a workspace | `RuntimeError: Failed to open workspace "…".: Library definition file not found.` | create it properly, or point at the real workspace root |
| another workspace is already active | `RuntimeError: A workspace is already open.` — your path is not even looked at | `de.open_workspace(path, force=True)`, or `de.close_workspace()` first |
| nothing is open | `de.active_workspace()` and `de.close_workspace()` raise `RuntimeError: No workspace is open.` | test `de.workspace_is_open()` instead of catching |

Three rules that come straight out of those measurements:

* **The path must end in `_wrk`.** That is the shape a workspace directory has (see
  `docs:getting-started/execution-modes`), so name scratch paths that way from the start: a scratch
  directory with the wrong name costs you a `RuntimeError` whose text blames the path rather than
  the naming. `de.directory_is_workspace(path)` is the non-raising way to check a candidate.
* **Creating is not opening.** `de.create_workspace(path)` wants a path that does *not* exist yet
  (pre-creating it gives `RuntimeError: Failed to create workspace "…".: Workspace directory
  already exists.`) and leaves the session with nothing attached.
* **Closing discards.** `de.close_workspace()` takes no arguments and closes modified files
  without saving, so in a session attached to the user's ADS application close only workspaces your
  own code opened — never the one the user is looking at.

Related: `docs:troubleshooting/workspace-errors` (the full measured catalogue, including libraries),
`docs:getting-started/execution-modes` (which mode you are in), `docs:skills/create-design`
(the next step once a workspace is open), `docs:api/keysight.ads.de`.
