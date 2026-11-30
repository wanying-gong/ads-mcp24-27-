# Substrates: stacks, materials and layer numbers

A substrate is the layer stack a layout sits on — dielectrics, conductors, vias. It belongs to a
**library**, and every `keysight.ads.subst` function takes the `Library` object, not a library name.
That single fact is the most common cause of failures in substrate scripts.

## Create, save, close, reopen

```python
import tempfile

SCRATCH = tempfile.mkdtemp(prefix="ads_mcp_example_")
import shutil
import keysight.ads.de as de
import keysight.ads.subst as subst

WRK = f"{SCRATCH}/subst_wrk"                              # workspace paths end in _wrk
LIB = f"{SCRATCH}/subst_lib"
shutil.rmtree(WRK, ignore_errors=True)              # paths are inside the newly allocated SCRATCH directory
shutil.rmtree(LIB, ignore_errors=True)

de.create_workspace(WRK)
ws = de.open_workspace(WRK)
lib = de.create_new_library("pcb_lib", LIB)         # → Library, not a str
if not de.library_is_open("pcb_lib"):
    ws.open_library("pcb_lib")

sub = subst.create_substrate(lib, "stack_a")        # create_substrate(library, subst_name)
print("materials:", sub.all_material_names)
print("layers:", sub.all_layer_numbers)

subst.save_substrate(lib, "stack_a")                # save is explicit; nothing autosaves
subst.close_substrate(lib, "stack_a")
print("exists:", subst.substrate_exists(lib, "stack_a"))

again = subst.open_substrate(lib, "stack_a", mode="r")   # open_substrate(library, name, mode='r')
print("reopened layers:", again.all_layer_numbers)
```

The documented signatures, as the corpora we ship give them:

* `create_substrate(library: Library, subst_name: str) → Substrate`
* `open_substrate(library: Library, subst_name: str, mode: str = 'r') → Substrate`
* `save_substrate(library: Library, subst_name: str) → None`
* `close_substrate(library: Library, subst_name: str) → None`
* `substrate_exists(library: Library, subst_name: str) → bool`

Note `mode='r'` is the default: for edits, open with a writable mode, and remember that
`save_substrate` is what persists it.

## Reading a stack

`keysight.ads.subst.Substrate` is indexed rather than named — you ask for an item by index and ask
the item what it is:

* `all_layer_numbers`, `all_material_names` — the two inventories.
* `find_layer_number_from_name(name)` / `find_layer_name_from_number(number)` — the name/number
  bridge that the DE technology module does not offer (see `docs:technology/layers`).
* `get_interface(index)`, `get_interface_above(material)`, `get_interface_below(material)`
* `get_layers_on_interface(interface)`, `get_layers_on_interface_matching_role(interface, role)`
* `delete_layer_indexed(index)`, `delete_material_and_interface_indexed(...)`,
  `delete_substrate_indexed(index)`, `delete_via_indexed(index)`

The `..._indexed` deletion methods take positions in those lists, not names — deleting shifts the
indices, so delete from the end.

## `ProcessRole`

`get_layers_on_interface_matching_role` takes a `ProcessRole`, and other ADS documentation writes it
as `de.ProcessRole.CONDUCTOR`. That spelling has **no row in any corpus we ship**: the corpora
document `ProcessRole` as a parameter type on `keysight.ads.de.tech` / `keysight.ads.subst` members,
not as an enumerable `de.ProcessRole` you can reach directly. Do not copy that spelling into a
script; get the role objects from the substrate itself (from the items `get_layers_on_interface`
returns) rather than constructing them by name.

## Practical notes

* **Library objects, not names.** `open_substrate("pcb_lib", ...)` is wrong; pass the `Library`
  returned by `keysight.ads.de.create_new_library` or `keysight.ads.de.get_open_library`.
* **Open the library first.** A substrate lives inside a library that must be open in the active
  workspace; `keysight.ads.de.active_workspace` tells you which one that is, and
  `keysight.ads.de.library_is_open` tells you whether the library is.
* **Save before you read from another session.** Nothing here autosaves; a substrate you created
  and never saved exists only in the current session.

Related: `docs:technology/layers`, `docs:design/workspace-and-library`,
`docs:troubleshooting/component-discovery`.
