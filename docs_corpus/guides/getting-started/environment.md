# Environment

Before the first `keysight.ads.*` call there are three separate questions, and conflating them
is why environment debugging feels random: **which interpreter is answering**, **is the package
on that interpreter's search path**, and **is there an ADS application in this process**. This
page answers all three with calls you can run in a clean session — no workspace, no design, no
simulation. Everything here was measured on two installs: ADS 2026 Update 2.1 (`/usr/local/ADS2026_Update2.1`)
and ADS 2027 (`/usr/local/ADS2027`).

## 1. Which interpreter is answering

ADS ships `keysight.ads.*` inside the install tree — it is not an index package you can install
into an arbitrary interpreter. Only an interpreter whose search path already contains the
install's `packages` directory can import it, and in practice that means the interpreter ADS
ships:

```text
<install>/tools/python/bin/python3          # Linux; this is the one to script against
```

Both installs here carry their own CPython (ADS 2027: 3.14, ADS 2026 Update 2.1: 3.13), so the
interpreter belongs to the install, not to you. If you need extra third-party packages, the
public setup page describes building a virtual environment **from that interpreter**
(`--system-site-packages`) and then selecting it with `ADS_PYTHONHOME`, as an environment
variable or a line in a `de_sim.cfg` above workspace level — see
`docs:pydocs/setup/venv.html` (ADS 2027; the same page ships as `docs:pydocs/howto/venv.html` in
the ADS 2026 corpus). Two consequences of that page worth repeating: a venv built against one
ADS release is not expected to work against another, and a venv is selected **before** the
process starts, never from inside the script.

Ask the session which interpreter it is, and derive everything else from the answer rather than
from a hard-coded path:

```python
import os
import sys

import keysight.ads.de as de

print("interpreter :", sys.executable)
print("python      :", ".".join(map(str, sys.version_info[:3])))
print("install root:", de.hpeesof_path())
print("release     :", de.version(), "-", de.product_version().strip())
for name in ("HPEESOF_DIR", "LD_LIBRARY_PATH", "DISPLAY", "QT_QPA_PLATFORM"):
    print(f"{name:16s}:", os.environ.get(name) or "<not set>")
```

Measured in a headless ADS 2027 base-build (`650.shp`) session, the first four lines were
`/usr/local/ADS2027/tools/python/bin/python3`, `3.14.6`, `/usr/local/ADS2027`, and
`650 - Design Environment (*) 650.shp Jul 29 2026 (64-bit)`.

## 2. Explaining the environment versus setting it

These two sentences look alike and are not the same act:

* *explaining* the environment: "the install's native library directory has to be on
  `LD_LIBRARY_PATH` when the process starts" — a statement about how you launch things;
* *setting* it from a script: `os.environ["LD_LIBRARY_PATH"] = ...` on line 1 of your program —
  which does nothing useful, because the dynamic loader read the environment when the process
  started, before your first line ran.

So the launch environment belongs in the shell (or in the unit/CI job that starts the script),
and this page deliberately keeps it out of the Python blocks. In a terminal — **these are shell
commands, not code for `execute_python`**:

```bash
export HPEESOF_DIR=/usr/local/ADS2027
export LD_LIBRARY_PATH="$HPEESOF_DIR/lib/linux_x86_64:$HPEESOF_DIR/bin${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export DISPLAY=:0                     # or run the whole thing under: xvfb-run -a
"$HPEESOF_DIR/tools/python/bin/python3" my_script.py
```

What each one buys you is in sections 5 and 6, where each missing piece is demonstrated failing.

## 3. Is the package on this interpreter's path?

`find_spec` answers without executing the module body, so it separates "installed" from
"usable right now" — the distinction that makes it the right first probe:

```python
from importlib.util import find_spec

for name in ("keysight", "keysight.ads", "keysight.ads.de", "keysight.ads.de.app"):
    spec = find_spec(name)
    origin = (getattr(spec, "origin", None) or "") if spec else ""
    print(f"{name:24s}", "found" if spec else "NOT FOUND", origin)
```

Measured headless on ADS 2027: all four report `found`, and `keysight.ads.de` reports
`/usr/local/ADS2027/tools/python/packages/keysight/ads/de/__init__.py`. Two readings:

* `keysight` and `keysight.ads` report `found` with **no file** behind them — they are namespace
  packages, spread over more than one search location. Never test for an install by checking
  whether one particular directory exists; ask `find_spec`, or ask the API (section 4).
* `keysight.ads.de.app` reports `found` in a session that **cannot import it**, precisely
  because `find_spec` does not run the module. It is a path question, not a liveness question.

## 4. The install root, from the API

Do not hard-code `/usr/local/ADS2027`: one machine routinely has several installs (this one
does), and a script that guesses the wrong one produces confusing import failures rather than
clean ones. The three members that give you the install, in increasing detail:

| call | returns | measured on ADS 2027 | measured on ADS 2026 Update 2.1 |
|---|---|---|---|
| `keysight.ads.de.hpeesof_path` | the install root, as a string | `/usr/local/ADS2027` | `/usr/local/ADS2026_Update2.1` |
| `keysight.ads.de.version` | the release number, as an int | `650` | `641` |
| `keysight.ads.de.product_version` | the build stamp, as a string | `'Design Environment (*) 650.shp Jul 29 2026 (64-bit)'` | `'Design Environment (*) 641.update2.1 Apr 29 2026 (64-bit)'` |

All three exist in both corpora, so they are safe to call from a script that has to run on either
release. Two details you will hit:

* `keysight.ads.de.product_version` ends with a **newline** (measured: the raw value above
  printed as `'…(64-bit)\n'`). Strip it before comparing or embedding it.
* The middle token of that stamp — `650.shp`, `641.update2.1` — is the same version stamp this
  server names its documentation corpora with (`corpus/650.shp`, `corpus/641.update2.1`). It is
  the cheapest way to check that the docs you are reading were built from the install you are
  running. Section 6 is what it looks like when they disagree.

Build paths from `hpeesof_path()` instead of guessing them; the interpreter and the native
library directory are both under the root it returns:

```python
import os

import keysight.ads.de as de

install = de.hpeesof_path()
print("interpreter:", os.path.join(install, "tools", "python", "bin", "python3"))
print("native libs:", os.path.join(install, "lib", "linux_x86_64"))
print("exists    :", os.path.isfile(os.path.join(install, "tools", "python", "bin", "python3")))
```

## 5. Running without a GUI

A script started from a shell, or by this server's `start_local_session`, runs in
**automation** mode: no ADS application is inside the process. Ask instead of assuming —
`keysight.ads.de.is_pde_app` returns `True` only when the application is running in this
process:

```python
import keysight.ads.de as de

print("is_pde_app        :", de.is_pde_app())
print("running_automation:", de.running_automation())
```

Measured headless on both installs: `False` and `True`. Read the second line carefully —
`keysight.ads.de.running_automation` is a poor name for what it answers: it means "this script
is not executing inside the ADS or DDS application", not "some automation is running". The public
how-to for execution contexts says as much and flags the name for deprecation
(`docs:pydocs/howto/execution.html`); branch on `de.is_pde_app()` and treat this one as a
cross-check.

What automation mode costs you:

* **`keysight.ads.de.app` is not importable.** The application-side module needs a live
  application. `find_spec` still finds it (section 3), and `import keysight.ads.de` does not pull
  it in either — so the failure arrives as an `ImportError` at the `import keysight.ads.de.app`
  line. Measured error text and the portable guard are in `docs:troubleshooting/import-errors`
  and `docs:troubleshooting/app-mode-errors`.
* **Anything user-interface-shaped is unavailable**: windows, message boxes, menus, palettes,
  and the AEL application functions that drive them.
* **A display is still required to import.** This surprises people. With a minimal but otherwise
  correct environment and no `DISPLAY`, the import does not degrade gracefully:

```python failing
import os
import subprocess

import keysight.ads.de as de

install = de.hpeesof_path()
interpreter = os.path.join(install, "tools", "python", "bin", "python3")
libraries = os.path.join(install, "lib", "linux_x86_64")
# A minimal launch environment: PATH, HPEESOF_DIR, LD_LIBRARY_PATH — and no DISPLAY.
child = subprocess.run([interpreter, "-c", "import keysight.ads.de"],
                       capture_output=True, text=True, check=True,
                       env={"PATH": "/usr/bin:/bin", "HPEESOF_DIR": install,
                            "LD_LIBRARY_PATH": libraries})
print(child.stdout)
```

Measured: the child exits non-zero (so `check=True` raises `subprocess.CalledProcessError`) and
its stderr ends with `RuntimeError: DISPLAY must be set.` — same on ADS 2027 and ADS 2026 Update
2.1. `QT_QPA_PLATFORM=offscreen` does **not** satisfy the check (measured), so the fix is a
display, not a Qt platform: run the job under a virtual one. Measured on ADS 2027, once
`DISPLAY` is removed from the environment, `xvfb-run -a <that interpreter> -c "import
keysight.ads.de as de; print(de.version())"` prints `650`. Do not fake `DISPLAY` with a value no
X server is listening on — measured with `DISPLAY=:1` on a machine where only `:0` exists, the
child did not raise, it aborted (exit status `-6`) and left a crash report in `/tmp`.

None of the blocks on this page needs a workspace; `docs:getting-started/execution-modes` covers
what does — the user's open window, or a design you did not create.

## 6. The two failures that account for most of the traffic

### 6.1 The interpreter is not the ADS one

A plain OS interpreter has no route to the install's `packages` directory. The failing block
below spawns one with a clean environment — Linux `/usr/bin/python3` — and asks it to do what
your script does:

```python failing
import subprocess

child = subprocess.run(["/usr/bin/python3", "-c", "import keysight.ads.de"],
                       capture_output=True, text=True, check=True,
                       env={"PATH": "/usr/bin:/bin"})     # nothing inherited: no PYTHONPATH
print(child.stdout)
```

Measured: the child exits 1, `check=True` raises `subprocess.CalledProcessError`, and the child's
stderr ends with `ModuleNotFoundError: No module named 'keysight'`. Read that name to the end:
`No module named 'keysight'` means the interpreter cannot see the install at all (this failure),
while a longer name such as `No module named 'keysight.ads.de.nothere'` means a wrong module
segment in a path that is otherwise fine — a different bug, fixed by correcting the name
(`docs:troubleshooting/import-errors`).

The other version of "right interpreter, wrong environment" is the one people try to fix from
inside the script. This is **not** a way to set the environment — the child below sets
`LD_LIBRARY_PATH` on its own line 1 and is still too late for the loader:

```python failing
import os
import subprocess

import keysight.ads.de as de

install = de.hpeesof_path()
interpreter = os.path.join(install, "tools", "python", "bin", "python3")
script = ("import os\n"
          f"os.environ['LD_LIBRARY_PATH'] = {os.path.join(install, 'lib', 'linux_x86_64')!r}\n"
          "import keysight.ads.de\n")
child = subprocess.run([interpreter, "-c", script], capture_output=True, text=True,
                       check=True, env={"PATH": "/usr/bin:/bin", "HPEESOF_DIR": install})
print(child.stdout)
```

Measured: `check=True` raises `subprocess.CalledProcessError`; the child dies with
`ImportError: libael_python.so: cannot open shared object file: No
such file or directory`, identical on ADS 2027 and ADS 2026 Update 2.1. The value is right and
the timing is wrong: the loader had already read the environment when the child started. Set it
before launch (section 2), or start the session through this server, which injects `HPEESOF_DIR`,
`LD_LIBRARY_PATH`, `PATH` and `QT_QPA_PLATFORM=offscreen` into the worker it spawns.

### 6.2 The docs are for another release

The API moves between releases, and a page you read is not necessarily the release you are
scripting against. `keysight.ads.de.experimental.DesignBuilder` is the standing example: the
ADS 2027 corpus has it (and `docs:design/design-builder` is written against it), the ADS 2026
corpus has no row for it at all. Do not trust the docs you happen to have open, and do not let a
bare `try:` decide for you either — ask the running release:

```python
import keysight.ads.de as de
import keysight.ads.de.experimental as experimental

print("release           :", de.version())
print("product           :", de.product_version().strip())
print("DesignBuilder here:", hasattr(experimental, "DesignBuilder"))
```

Measured: ADS 2027 prints `650` and `True`; ADS 2026 Update 2.1 prints `641` and `False` — same
script, same block, different answer. So a script that must run on more than one release checks
with `hasattr` (or catches `AttributeError`) and says which release it wanted, and a guide page
names the release the same way. When `search_docs` cannot find something your interpreter
clearly has — or the reverse — compare `de.version()` against the corpus stamp you are being
served from before believing either side.

## 7. When it still fails

| symptom | what it actually is | where to go |
|---|---|---|
| `ModuleNotFoundError: No module named 'keysight'` | not the ADS interpreter (section 6.1) | `docs:troubleshooting/import-errors` |
| `ImportError: libael_python.so: cannot open shared object file` | right interpreter, `<install>/lib/linux_x86_64` not on `LD_LIBRARY_PATH` at process start (section 6.1) | section 2 |
| `RuntimeError: HPEESOF_DIR must be set.` | the launch environment has no install to load | section 2 |
| `RuntimeError: DISPLAY must be set.` | automation still needs a display; use `xvfb-run` (section 5) | `docs:troubleshooting/app-mode-errors` |
| `ImportError: cannot import name 'WorkspaceItemType' from '_pde_app.ui'` | `keysight.ads.de.app` in a session with no application (section 5) | `docs:troubleshooting/app-mode-errors` |
| `NameError: name 'de' is not defined` right after `start_local_session` | the worker was started with a non-ADS interpreter | `docs:getting-started/execution-modes` |
| `AttributeError` for a documented member | release mismatch (section 6.2) | `de.version()`, `search_docs` |

Related: `docs:getting-started/execution-modes` (attached vs headless, and what each needs),
`docs:troubleshooting/import-errors` (every import error string measured),
`docs:design/workspace-and-library` (the first thing that fails *after* the environment works).
