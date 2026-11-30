"""Edit menu clipboard and selection commands."""

import pytest

from disktracker import Item
from disktracker.disktracker import HEADER_SIZE
from platterdex.model.catalog import CatalogDocument


_app = None


def _window(tmp_path):
    global _app
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication
    from platterdex.ui.main_window import MainWindow
    _app = QApplication.instance() or QApplication([])

    items = [Item(kind='disk', name='D', offset=HEADER_SIZE, items=2),
             Item(kind='file', name='one.txt', depth=1, size=10,
                  type=b'TEXT', creator=b'ttxt'),
             Item(kind='file', name='two.txt', depth=1, size=20,
                  type=b'TEXT', creator=b'ttxt')]
    doc = CatalogDocument.from_scan(items)
    path = doc.save(tmp_path / 'clip.dtx')
    window = MainWindow(path)
    return window


def test_copy_and_paste_append_items(tmp_path):
    window = _window(tmp_path)
    root = window._model.index(0, 0)
    index = window._model.index(0, 0, root)
    window.tree.setCurrentIndex(index)
    window.tree.selectionModel().select(
        index, window.tree.selectionModel().SelectionFlag.Rows
        | window.tree.selectionModel().SelectionFlag.Select)
    window.copy_selected()
    assert len(window._clipboard) == 1
    before = len(window._document.items)
    window.paste_items()
    assert len(window._document.items) == before + 1
    assert any(item.name == 'one.txt' for item in window._document.items)
    window.close()


def test_clear_marks_deleted(tmp_path):
    window = _window(tmp_path)
    root = window._model.index(0, 0)
    index = window._model.index(0, 0, root)
    window.tree.setCurrentIndex(index)
    window.tree.selectionModel().select(
        index, window.tree.selectionModel().SelectionFlag.Rows
        | window.tree.selectionModel().SelectionFlag.Select)
    node = window._model.node_at(index)
    window.clear_selected()
    assert window._document.items[node.index].deleted
    window.close()
