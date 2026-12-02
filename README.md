# Classetta

Classetta is a runtime for classic Mac OS (System 1–7) applications that brings them to modern desktops as native windows. It runs an application's original 68k code on an emulated CPU, intercepts its system calls, and handles them using a Python-based Toolbox while Qt renders the windows, menus, and controls.

No disassembly or manual translation is needed: programs run as they did on a Macintosh, allowing classic apps, disk images, and offline catalogs to sit comfortably alongside your regular desktop apps.

---

## Key Capabilities

- **Classic Mac Application Execution:** Run 68000-family Mac applications (from early classics like TeachText and MacWrite to later titles) directly on Linux, macOS, or Windows.
- **Unified Filer & Disk Management:** Browse host filesystems, mount and explore disk images (CDs, floppies, hard disk images in various formats), and extract or launch files seamlessly.
- **DiskTracker Catalog Browser (Platterdex):** Browse offline media indices (`.dtc`, `.dt1`, `.dtx`), search with complex criteria, manage custom labels, and inspect rich-text notes or 32-bit icons.
- **Flexible Display Modes:** Run applications inside an emulated 1-bit Mac screen, with standard global menu bars, or as individual host windows with separate title bars.

---

## Quick Start

```sh
# Install dependencies and package in editable mode
python -m pip install -e .

# Run a test application to verify your setup
python -m macrt tests/apps/Hello.bin
```

To run your own classic Mac software or disk images:

```sh
python -m macrt App.bin             # Run a MacBinary or BinHex application
python -m macrt "System 6.0.8.dsk"  # Mount a disk image in a Filer window
python -m macrt Catalog.dtc         # Open an offline DiskTracker catalog
python -m macrt App.bin --dump-volume out.dsk   # Save the virtual drive to an HFS image on quit
```

---

## Documentation

For comprehensive guides, see the [documentation index](docs/README.md):
- **[Running Mac Applications](docs/running-apps.md):** Installation, disk preparation, command-line options, and troubleshooting.
- **[Titles Tried So Far](docs/titles.md):** Compatibility list of classic software tested with Classetta.
- **[Disk Images & Archives](docs/disk-images.md):** Supported file formats and filesystem handling.
- **[What Works](docs/toolbox.md):** Overview of implemented Toolbox and Operating System managers.
- **[Agent & Programmatic Guide](docs/agent-api.md):** Headless and programmatic operation for automated agents.
- **[Technical Architecture & Dev Log](docs/architecture.md):** Deep dive into the emulator, trap dispatcher, and internal design.
