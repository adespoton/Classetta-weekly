"""Archive loader registry returns callables, not classes."""

from pathlib import Path

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE
from disktracker.lazy import (
    DTCArchiveLoader, HFSArchiveLoader, MFSArchiveLoader,
    _detect_format, _get_archive_loader,
)


def test_builtin_loaders_are_callable(tmp_path):
    for fmt in ("hfs", "iso9660", "dtc", "machfs", "mfs"):
        loader = _get_archive_loader(fmt)
        assert callable(loader)
        # A class would also be callable, but none of these accept
        # (path, offset) as constructor arguments.
        assert not isinstance(loader, type), fmt


def test_dtc_loader_loads_a_real_catalog(tmp_path):
    path = tmp_path / "inside.dtc"
    path.write_bytes(write_dtc([
        Item(kind="disk", name="inner", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="x.txt", depth=1, size=1, type=b"TEXT"),
    ]))
    loader = _get_archive_loader(_detect_format(path))
    assert loader is DTCArchiveLoader.load
    assert [item.name for item in loader(path, 0)] == ["inner", "x.txt"]
