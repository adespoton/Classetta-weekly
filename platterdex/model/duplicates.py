"""Duplicate-file detection over verified item fields."""

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from .catalog import CatalogDocument, Node
from .search import UNAVAILABLE, field_value, scope_nodes

DEFAULT_CRITERIA = ("name", "size")
AVAILABLE_CRITERIA = ("name", "size", "kind", "type", "creator",
                      "created", "modified", "depth")


@dataclass
class DuplicateGroup:
    """Items that share the same values for every chosen criterion."""

    key: Tuple
    nodes: List[Node]

    @property
    def label(self) -> str:
        return " / ".join(str(part) for part in self.key)


def find_duplicates(document: CatalogDocument,
                    criteria: Sequence[str] = DEFAULT_CRITERIA,
                    expression: Optional[object] = None,
                    mode: str = "all",
                    selected: Iterable[Node] = ()) -> List[DuplicateGroup]:
    """Group items by the chosen criteria, optionally after a pre-filter.

    ``expression`` uses the M2 evaluator; only items it matches are
    grouped. Items with an unavailable criterion are skipped and never
    reported as duplicates.
    """
    fields = tuple(criteria)
    if not fields:
        raise ValueError("at least one duplicate criterion is required")
    buckets: dict[tuple, List[Node]] = {}
    for node in scope_nodes(document, mode, selected):
        if expression is not None:
            result = expression.matches(node) if hasattr(expression, "matches") else True
            if result is not True:
                continue
        key = tuple(field_value(node, field) for field in fields)
        if any(value is UNAVAILABLE or value is None for value in key):
            continue
        key = tuple(str(v) if isinstance(v, bytes) else v for v in key)
        buckets.setdefault(key, []).append(node)
    return [DuplicateGroup(key, nodes) for key, nodes in buckets.items()
            if len(nodes) > 1]
