# Working with ADS 2024 and 2025

Connect to the intended ADS installation before looking up APIs. Its complete build number
selects the local documentation index; installing this MCP does not add newer APIs to ADS.

## Interpreter and display

Use the selected installation's bundled Python. ADS 2024 uses Python 3.10 and requires a
working X display with the `xcb` Qt platform; forcing `offscreen` crashes its design extension.
ADS 2025 uses Python 3.12. Both use the private Unix/token transport because their Python
versions do not implement TLS-PSK. RPyC and Plumbum can live outside the ADS installation.

The installer and documentation builder need Python with SQLite FTS5. This is separate from
the ADS worker: a system Python can build the index while ADS operations run in bundled Python.

## Imports and API differences

Initialization attempts the modern convenience imports. Optional failures are available through
`--diagnostics`; check which names actually exist before using a snippet.

```python
import keysight.ads.de as de

print(de.version())
print(sorted(name for name in ("de", "db", "tech", "ael", "subst", "util", "dataset")
             if name in globals()))
```

For ADS 2024, search `keysight.ads.de.experimental_uu.db.Design.add_instance`; for ADS 2025,
search `keysight.ads.de.db_uu.Design.add_instance`. Read the returned method before constructing
arguments. Do not alias a missing package into `sys.modules` or infer support from another version.

Both versions can save a design and close its workspace before reopening it. Do not depend on
`Design.close_design()` in these versions. The older circuit toolbox also lacks `dataset_name`;
use an explicit `netlist_file` and inspect the dataset produced in an owned output directory.
Creating and simulating a circuit consumes the ADS API/simulator licences normally.

The save/reopen recipe at `docs:getting-started/first-script` and the numeric circuit check at
`docs:skills/simulate-and-plot` now select tested sources for ADS 2024 and ADS 2025. Other detailed
guides remain scoped to their verified releases. The installed software manuals remain available
through `search_docs` and `get_docs`.
