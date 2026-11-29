"""Label template model with a JSON persistence format."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .fields import FIELDS

FORMAT_VERSION = 1


@dataclass
class TemplateElement:
    """One drawn element. Coordinates and sizes are millimetres."""

    kind: str  # text | field | rect | line
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    text: str = ""
    field: str = ""
    font_size: float = 9.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TemplateElement":
        return cls(
            kind=data.get("kind", "text"),
            x=float(data.get("x", 0)),
            y=float(data.get("y", 0)),
            w=float(data.get("w", 0)),
            h=float(data.get("h", 0)),
            text=str(data.get("text", "")),
            field=str(data.get("field", "")),
            font_size=float(data.get("font_size", 9)),
        )


@dataclass
class LabelTemplate:
    name: str = "Untitled"
    width_mm: float = 70.0
    height_mm: float = 15.0
    elements: List[TemplateElement] = field(default_factory=list)
    watermark_path: str = ""
    watermark_opacity: float = 0.25

    def add_text(self, text: str, x: float = 2, y: float = 2,
                 font_size: float = 9.0) -> TemplateElement:
        element = TemplateElement("text", x=x, y=y, text=text,
                                  font_size=font_size)
        self.elements.append(element)
        return element

    def add_field(self, field_name: str, x: float = 2, y: float = 8,
                  font_size: float = 9.0) -> TemplateElement:
        if field_name not in FIELDS:
            raise ValueError(f"unknown label field {field_name!r}")
        element = TemplateElement("field", x=x, y=y, field=field_name,
                                  font_size=font_size)
        self.elements.append(element)
        return element

    def add_rect(self, x: float, y: float, w: float, h: float) -> TemplateElement:
        element = TemplateElement("rect", x=x, y=y, w=w, h=h)
        self.elements.append(element)
        return element

    def to_dict(self) -> Dict[str, Any]:
        return {
            "format": FORMAT_VERSION,
            "name": self.name,
            "width_mm": self.width_mm,
            "height_mm": self.height_mm,
            "elements": [e.to_dict() for e in self.elements],
            "watermark_path": self.watermark_path,
            "watermark_opacity": self.watermark_opacity,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LabelTemplate":
        template = cls(data.get("name", "Untitled"),
                       float(data.get("width_mm", 70)),
                       float(data.get("height_mm", 15)))
        template.elements = [TemplateElement.from_dict(e)
                             for e in data.get("elements", [])]
        template.watermark_path = data.get("watermark_path", "")
        template.watermark_opacity = float(data.get("watermark_opacity", 0.25))
        return template

    def save(self, path) -> Path:
        p = Path(path)
        p.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path) -> "LabelTemplate":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def text_elements(self, values: Dict[str, str]) -> List[Tuple[str, float, float, float]]:
        """Resolve text/field elements to ``(text, x, y, font_size)``."""
        out = []
        for element in self.elements:
            if element.kind == "text":
                out.append((element.text, element.x, element.y, element.font_size))
            elif element.kind == "field":
                out.append((values.get(element.field, ""), element.x, element.y,
                            element.font_size))
        return out
