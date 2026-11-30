# Programmatic use (no mouse or screenshots)

Everything in Platterdex is reachable through code. Agents should not
need clicks, pixel coordinates or screenshots.

## Discover features

```sh
python -m platterdex.capabilities
```

Prints JSON listing every action name, search field/operator/scope, export
format, catalog format and model API.

## Drive the UI by name

Every `QAction` gets a stable `objectName` derived from its attribute name:

```python
from PyQt6.QtWidgets import QApplication, QAction
from platterdex.ui.main_window import MainWindow

app = QApplication([])
w = MainWindow("dt2/system 6 8.dtx")
w.findChild(QAction, "find_action").trigger()
```

Action names are those in `ui_actions` from the capabilities inventory.

## Work without the UI

```python
from platterdex.model.catalog import CatalogDocument
from platterdex.model.search import Criterion, search

doc = CatalogDocument.load("dt2/1989 Catalog.dtc")
hits, unavailable = search(doc, Criterion("name", "contains", "Virus Rx"))
doc.save("copy.dtx")
```

Nested filters use `And`, `Or` and `Xor`; `expression_to_dict` /
`expression_from_dict` persist them in `Preferences.saved_filters`.

Scans, updates, comparison, archive expansion, serial assignment and
exports are all plain Python modules under `platterdex/scan/` and
`platterdex/export/`. They take a `CatalogDocument` and return structured
results; no widget is required.
