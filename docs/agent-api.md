# Programmatic Guide for Agents

Everything in Classetta — macrt and Platterdex — is reachable through code. Agents should not need clicks, pixel coordinates, or screenshots. Drive the emulator headless, inspect catalogs, run searches, or trigger UI commands by name.

---

## macrt: Drive the Emulator

### Guest API — call Toolbox traps directly

```python
from macrt.guest import Guest

g = Guest()
color = g.ptr(bytes(6))
name = g.ptr(bytes(32))
assert g("GetLabel", 1, color, name) == 0
assert g.mem.read(name, 32)[1:10] == b"Project 2"
```

`Guest.__call__(trap_name, *args)` passes arguments through the same signature tables the 68k dispatcher uses. `g.mem` is emulator memory; `g.ptr`/`g.handle` allocate buffers. No video output needed.

### Apple Events — call application handlers remotely

Parse an application's dictionary, list its event handlers, and call them:

```sh
python -m macrt.ae_dictionary App.bin    # suites, events, classes, enums as JSON
```

```python
from macrt.guest import Guest
from macrt.ae_remote import call, installed_handlers

g = Guest()
print(installed_handlers(g))
err, reply = call(g, "misc", "dosc", {"----": ("TEXT", b"hello")})
```

No script editor, GUI, or mouse is involved.

### Launch options for headless runs

```
--no-sound        # suppress audio
--app NAME        # name the launched application
--inject SRC:DST  # copy a host file onto the startup disk
--dump-volume PATH   # write the startup disk image to PATH when the app quits
--dump-all-volumes   # write every volume image
--trace-traps     # log every trap call to stderr
```

---

## Platterdex: Browse and Search Catalogs Programmatically

### Discover capabilities

```sh
python -m platterdex.capabilities
```

Prints JSON listing every action name, search field/operator/scope, export format, catalog format, and model API.

### Drive the UI by name

Every `QAction` has a stable `objectName` matching its entry in the `ui_actions` capabilities inventory:

```python
from PyQt6.QtWidgets import QApplication, QAction
from platterdex.ui.main_window import MainWindow

app = QApplication([])
w = MainWindow("dt2/system 6 8.dtx")
w.findChild(QAction, "find_action").trigger()
w.findChild(QAction, "launch_action").trigger()
w.findChild(QAction, "print_action").trigger()
```

### Work without any UI

```python
from platterdex.model.catalog import CatalogDocument
from platterdex.model.search import Criterion, search

doc = CatalogDocument.load("dt2/1989 Catalog.dtc")
hits, unavailable = search(doc, Criterion("name", "contains", "Virus Rx"))
doc.save("copy.dtx")
```

Nested filters use `And`, `Or`, and `Xor`. `expression_to_dict` / `expression_from_dict` persist them in `Preferences.saved_filters`.

Scans, updates, comparisons, archive expansion, serial assignment, and exports are plain Python modules under `platterdex/scan/` and `platterdex/export/`. They take a `CatalogDocument` and return structured results; no widget is required.

---

## Platform-specific host integration

Launch files with `platterdex.host.launch()` — classic Mac artifacts open with macrt; everything else opens with the host's default application. Reveal files with `platterdex.host.show_in_file_manager()` — `open -R` on macOS, Explorer on Windows, `xdg-open` on Linux.

Page setup and printing use `QtPrintSupport` via `platterdex.ui.print_support`, available on every platform.

---

## Technical Reference

For how macrt works internally (trap dispatcher, memory map, QuickDraw rendering), see [How macrt works](architecture.md). For how to add a Toolbox routine or run the test suite, see [Working on macrt](development.md).
