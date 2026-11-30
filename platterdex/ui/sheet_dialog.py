"""Sheet layout editor, PDF and JSON export dialog."""

import json
from pathlib import Path
from typing import List

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
)

from ..labels.fields import values_for
from ..labels.print import to_pdf
from ..labels.sheet import SheetLayout
from ..labels.store import TemplateStore
from ..model.catalog import Node


class _Number(QSpinBox):
    def __init__(self, value: float, maximum: int = 1000, parent=None):
        super().__init__(parent)
        self.setRange(0, maximum)
        self.setValue(int(value))


class SheetDialog(QDialog):
    def __init__(self, disks: List[Node], store: TemplateStore, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Label Sheet")
        self.disks = disks
        self.store = store

        self.template = QComboBox(self)
        self.template.addItems(store.names() or ["Untitled"])
        self._spins = {}
        layout = QFormLayout()
        layout.addRow("Template", self.template)
        fields = (
            ("columns", 3, 20), ("rows", 7, 50), ("start_cell", 0, 1000),
            ("margin_x_mm", 10, 200), ("margin_y_mm", 10, 300),
            ("gap_x_mm", 0, 100), ("gap_y_mm", 0, 100),
            ("x_offset_mm", 0, 100), ("y_offset_mm", 0, 100),
        )
        for name, value, maximum in fields:
            spin = _Number(value, maximum, self)
            self._spins[name] = spin
            layout.addRow(name, spin)

        self._message = QLabel(self)
        buttons = QDialogButtonBox(self)
        export = buttons.addButton("Export PDF…", QDialogButtonBox.ButtonRole.ActionRole)
        export.clicked.connect(self.export_pdf)
        self._export_json = buttons.addButton(
            "Export JSON…", QDialogButtonBox.ButtonRole.ActionRole)
        self._export_json.clicked.connect(self.export_json)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        outer = QVBoxLayout(self)
        outer.addLayout(layout)
        outer.addWidget(buttons)
        outer.addWidget(self._message)

    def sheet_layout(self) -> SheetLayout:
        return SheetLayout(**{name: spin.value()
                              for name, spin in self._spins.items()})

    def export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export label sheet JSON", "labels.json", "JSON (*.json)")
        if not path:
            return
        data = {
            "template": self.template.currentText(),
            "layout": {name: spin.value() for name, spin in self._spins.items()},
            "disks": [
                {"name": node.item.name, "fields": values_for(node)}
                for node in self.disks
            ],
        }
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8")
        self._message.setText(f"Wrote {path}")

    def export_pdf(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export label sheet PDF", "labels.pdf", "PDF (*.pdf)")
        if not path:
            return
        from ..labels.template import LabelTemplate

        layout = self.sheet_layout()
        # A template name with no saved file falls back to an empty one
        # so the dialog still produces a usable sheet.
        template_path = next((p for p in self.store.paths()
                              if LabelTemplate.load(p).name == self.template.currentText()),
                             None)
        template = (LabelTemplate.load(template_path) if template_path
                    else LabelTemplate(self.template.currentText()))
        values = [values_for(node) for node in self.disks]
        to_pdf(path, layout, template, values, self.disks)
        self._message.setText(f"Wrote {path}")
