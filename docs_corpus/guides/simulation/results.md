# Reading simulation results

Results are datasets. The module that reads them in every version we support is
`keysight.ads.dataset`, which is documented in both corpora we ship and needs no GUI and no
simulator license — only a dataset file.

## Open a dataset and walk it

Create something real first — a dataset with no varblocks has no valid VM header and cannot be
reopened, which is the first thing that bites people writing this example themselves:

```python
import gc
import pathlib
import tempfile
import pandas
import keysight.ads.dataset as dataset

DS = pathlib.Path(tempfile.mkdtemp(prefix="ads_mcp_results_")) / "sweep.ds_dir"

ds = dataset.create_dataset(DS)                 # create_dataset(path) → Dataset
ds.create_varblock_from_dataframe(              # (block_name, df) → VariableBlock
    "sweep", pandas.DataFrame({"freq": [1.0e9, 2.0e9], "S21": [0.9, 0.8]}))
print("varblocks:", list(ds.varblocks), "read-only:", ds.is_read_only)

# ADS keeps the dataset open until the Python object is really collected: `del` alone is not
# enough (measured — the reopen below fails with "The header of the VM file is dirty" without
# the gc.collect()).
del ds
gc.collect()

again = dataset.open(DS)                        # open(path, mode='r') → Dataset
print("reopened:", list(again.varblocks), again.is_read_only)
```

The pieces you will actually use, with the signatures as the corpora document them:

| Member | Signature |
| --- | --- |
| `keysight.ads.dataset.open` | `open(path, mode='r') → Dataset` |
| `keysight.ads.dataset.open_dataset_for_reading` | `open_dataset_for_reading(path) → Dataset` |
| `keysight.ads.dataset.open_dataset_for_read_write` | `open_dataset_for_read_write(path) → Dataset` |
| `keysight.ads.dataset.create_dataset` | `create_dataset(path) → Dataset` |
| `keysight.ads.dataset.create_dataset_in_memory` | `create_dataset_in_memory() → Dataset` |
| `keysight.ads.dataset.Dataset.varblocks` | `varblocks: Mapping[str, VariableBlock]` |
| `keysight.ads.dataset.Dataset.varblock_names` | `varblock_names: Sequence[str]` |
| `keysight.ads.dataset.Dataset.find_varblocks_with_var_name` | `find_varblocks_with_var_name(var_name) → Iterable[VariableBlock]` |
| `keysight.ads.dataset.VariableBlock.to_dataframe` | `to_dataframe(dvar_names=None) → DataFrame` |
| `keysight.ads.dataset.VariableBlock.ivars` / `.dvars` | independent / dependent variables |

A dataset is a container of *varblocks*; a varblock has independent variables (`ivars`, the sweep)
and dependent variables (`dvars`, the results). Asking a dataset for "the data" without naming a
varblock is the usual source of confusion.

## Into a DataFrame

pandas ships with the ADS Python (measured: pandas 2.3.3 on ADS 2027), so this is a runnable
round-trip rather than a sketch:

```python
block = again.varblocks["sweep"]
df = block.to_dataframe()                       # to_dataframe(dvar_names=None) → DataFrame
print(df.columns.tolist())
print(df)
```

If `import pandas` fails in your environment, use `Dataset.create_varblock_from_dataframe` in the
other direction only where pandas really is available, and otherwise read `ivars`/`dvars` directly:
each `Variable` documents `name`, `data_type`, `is_indep`.

## The Nexus route, again

Nexus is the other documented route into results (`keysight.nexus.datastore`,
`keysight.nexus.dataframe`). It is **not importable** in the installation these pages were built
and gated against, and neither the corpora we ship nor the official corpus documents it as an API:

```python failing
from keysight.nexus.datastore import DataSetWriter
```

Measured: `ModuleNotFoundError: No module named 'keysight.nexus'`. Confirm it imports in your own
installation before depending on it; `keysight.ads.dataset` is the portable choice.

Related: `docs:simulation/run`, `docs:simulation/nexus-handoff`, `docs:troubleshooting/simulation-errors`.
