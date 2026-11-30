# Layers, layer numbers and layer tables

A layer in the design environment is a **layer/purpose pair**, not a name. Almost every geometry
call takes a `LayerId`, and getting that object right is most of what layer scripting involves.

## The two objects you need

```python
import keysight.ads.de as de
from keysight.ads.de import db_uu as db

layer = db.LayerId(layer=21, purpose=0)             # __init__(layer=None, purpose=None)
region = de.BoxF(x1=0.0, y1=0.0, x2=100.0, y2=50.0) # keyword-only corners
print(repr(layer), repr(region))
```

* `keysight.ads.de.db_uu.LayerId` — `__init__(layer: int | None = None, purpose: int | None = None)`.
* `keysight.ads.de.BoxF` — `__init__(*, lower_left=None, upper_right=None, x1=None, y1=None,
  x2=None, y2=None)`. Every argument is keyword-only; passing corners positionally is a `TypeError`.

Geometry methods take these directly, e.g. `Design.add_line(layer_id, outline, ...)` on
`keysight.ads.de.db_uu.Design` takes a `LayerId` as its first argument.

## Where the layer table comes from

Layers belong to the technology of a library. The documented entry points in the corpora we ship:

```python manual
import keysight.ads.de as de
import keysight.ads.de.tech as tech

lib = de.get_open_library("pcb_lib")                # get_open_library(name) → Library
t = tech.create_tech(lib)                           # create_tech(lib: Library) → Tech
```

`create_tech` creates the technology for a library that has none; if one already exists, work with
the existing technology rather than creating a second one. `keysight.ads.de.tech.delete_tech(lib)`
is the counterpart. Derived layers are built from existing ones with the static helpers on
`keysight.ads.de.tech.DerivedLayer`:

* `create_boolean_layer(tech, layer_name, layer_num, operation, layer1, layer2)`
* `create_sizing_layer(tech, layer_name, layer_num, operation, layer1, distance)`

`operation` accepts a `LayerOp` or its string name.

## Names that are not in the corpora we ship

Two spellings come up often in layer code written against other ADS documentation:
`tech.find_layer(...)` and `tech.layers`. Neither has a row in any corpus we ship, and neither is
documented there — the shipped `keysight.ads.de.tech` module documents `create_tech`,
`delete_tech`, and the `Layer` / `PhysicalLayer` / `DerivedLayer` / `LayerSlice` / `Purpose`
classes, and nothing that looks a layer up by name. Likewise `db.BBox` **does not exist**; the box
type in this API family is `keysight.ads.de.BoxF`. If you need name → number, use the substrate
layer table instead (`Substrate.find_layer_number_from_name`, see
`docs:technology/substrates`) or read it from your technology object in a session.

## Practical notes

* **Purpose matters.** Two `LayerId`s with the same number and different purposes are different
  layers; display, selection and DRC all treat them separately.
* **Numbers are technology-specific.** Hard-coding `21` in a script that must run against more than
  one technology is the usual way a script silently draws onto the wrong layer. Read the number
  from the technology or from the substrate instead.
* **Check, then draw.** After adding geometry, read it back (iterate the design) rather than
  trusting that the call returned. A figure drawn on a layer the technology does not know about is
  invisible, not an error.

Related: `docs:technology/substrates`, `docs:design/design-builder`, `docs:design/geometry`.
