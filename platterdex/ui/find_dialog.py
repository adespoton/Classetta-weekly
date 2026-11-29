"""Simple Find dialog: up to six criteria, AND/OR, manual scopes."""

from typing import List

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QVBoxLayout,
    QWidget,
)

from ..model.catalog import CatalogDocument, Node
from ..model.search import (
    AVAILABLE_FIELDS,
    UNAVAILABLE_FIELDS,
    And,
    Criterion,
    Or,
    scope_nodes,
    search,
)

OPS = ("contains", "equals", "starts_with", "ends_with", "pcre",
       "gt", "lt", "gte", "lte")
SCOPES = (
    ("all", "All disks"),
    ("hierarchy", "Current hierarchy"),
    ("inside_selection", "Inside selection"),
    ("selection_only", "Selection only"),
)


class _Row(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.field = QComboBox(self)
        self.field.addItems(sorted(AVAILABLE_FIELDS | UNAVAILABLE_FIELDS))
        self.op = QComboBox(self)
        self.op.addItems(OPS)
        self.value = QLineEdit(self)
        self.value.setPlaceholderText("Text, or a PCRE pattern with op pcre")
        self.case = QCheckBox("Match case", self)
        layout = QHBoxLayout(self)
        layout.addWidget(self.field)
        layout.addWidget(self.op)
        layout.addWidget(self.value, 1)
        layout.addWidget(self.case)
        layout.setContentsMargins(0, 0, 0, 0)

    def criterion(self) -> Criterion:
        return Criterion(self.field.currentText(), self.op.currentText(),
                         self.value.text(), self.case.isChecked())


class FindDialog(QDialog):
    node_selected = pyqtSignal(object)

    def __init__(self, document: CatalogDocument, selected: List[Node],
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("Find")
        self.document = document
        self.selected = selected
        self.results: List[Node] = []

        self._rows_layout = QVBoxLayout()
        self._rows: List[_Row] = []
        self._combine = QComboBox(self)
        self._combine.addItems(("AND", "OR"))
        combo_layout = QHBoxLayout()
        combo_layout.addWidget(QLabel("Combine criteria with"))
        combo_layout.addWidget(self._combine)
        combo_layout.addStretch(1)

        self._scope = QComboBox(self)
        for key, label in SCOPES:
            self._scope.addItem(label, key)
        self._list = QListWidget(self)
        self._list.itemDoubleClicked.connect(self._activate)
        self._message = QLabel(self)

        buttons = QDialogButtonBox(self)
        self._more = buttons.addButton("More Choices", QDialogButtonBox.ButtonRole.ActionRole)
        self._fewer = buttons.addButton("Fewer Choices", QDialogButtonBox.ButtonRole.ActionRole)
        self._find = buttons.addButton("Find", QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        self._more.clicked.connect(self.add_row)
        self._fewer.clicked.connect(self.remove_row)
        self._find.clicked.connect(self.run)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(combo_layout)
        layout.addLayout(self._rows_layout)
        layout.addWidget(QLabel("Search in"))
        layout.addWidget(self._scope)
        layout.addWidget(buttons)
        layout.addWidget(self._message)
        layout.addWidget(self._list, 1)
        self.add_row()

    def add_row(self) -> None:
        if len(self._rows) >= 6:
            return
        row = _Row(self)
        self._rows.append(row)
        self._rows_layout.addWidget(row)

    def remove_row(self) -> None:
        if len(self._rows) <= 1:
            return
        row = self._rows.pop()
        self._rows_layout.removeWidget(row)
        row.deleteLater()

    def run(self) -> None:
        criteria = [row.criterion() for row in self._rows]
        combine = And if self._combine.currentText() == "AND" else Or
        expression = combine(criteria)
        scope = self._scope.currentData()
        self.results, unavailable = search(
            self.document, expression, mode=scope, selected=self.selected)
        self._list.clear()
        for node in self.results:
            self._list.addItem(node.label)
        if unavailable:
            names = ", ".join(sorted(unavailable))
            self._message.setText(f"Not stored in this catalog: {names}")
        else:
            self._message.setText(f"{len(self.results)} match(es)")

    def _activate(self, item) -> None:
        index = self._list.row(item)
        if 0 <= index < len(self.results):
            self.node_selected.emit(self.results[index])
