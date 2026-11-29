"""Injection into and dumping of the boot volume."""

from pathlib import Path

from disktracker.index import index_image

from macrt.dump_volume import inject_files, write_volume
from macrt.macfile import MacFile
from macrt.toolbox.files import FileSystem, Store, _file_from


def test_inject_and_dump_round_trip(tmp_path):
    fs = FileSystem.__new__(FileSystem)   # no System needed for a bare volume
    vol = fs.boot if hasattr(fs, "boot") else None
    from macrt.toolbox.files import Volume

    vol = Volume("Macintosh HD", -1, 3, Store())
    source = tmp_path / "note.txt"
    source.write_bytes(b"hello platterdex")

    names = inject_files(vol, [f"{source}:Note.txt"])
    assert names == ["Note.txt"]
    assert any(node.name == "Note.txt" for node in vol.root.children.values())

    image = write_volume(vol, tmp_path / "boot.dsk")
    items = index_image(image)
    note = next(i for i in items if i.name == "Note.txt")
    assert note.kind == "file"
