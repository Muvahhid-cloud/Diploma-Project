"""DXF (AutoCAD and compatible) → Drawing (docs/plan-import.md, I1c).

- Units from `$INSUNITS`; unitless files are read as millimetres when the drawing is larger than
  a house could be in meters (the usual architectural convention), otherwise meters — the guess
  is reported.
- Model space only; block references (doors and windows are often blocks) and polylines are
  exploded into lines and arcs, nested blocks up to a fixed depth.
- Layer names give hints (wall / window / door / other) in English and Russian; geometry decides
  where there is no hint. Dimension, hatch, furniture and annotation layers are ignored as
  geometry (their texts still name rooms).
- The plan is moved so its lower-left corner is at the origin (CAD plans often sit far away).
"""

import io
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from ezdxf import recover
from ezdxf.document import Drawing as DxfDocument
from ezdxf.entities.dxfentity import DXFEntity
from ezdxf.lldxf.const import DXFStructureError

from app.modules.plan_import.domain.drawing import Arc, Drawing, Hint, Segment, Text

#: $INSUNITS code → meters per drawing unit.
UNITS: dict[int, tuple[str, float]] = {
    1: ("in", 0.0254),
    2: ("ft", 0.3048),
    4: ("mm", 0.001),
    5: ("cm", 0.01),
    6: ("m", 1.0),
}
MAX_ENTITIES = 200_000
MAX_BLOCK_DEPTH = 4
#: A unitless drawing wider than this many units is read as millimetres.
UNITLESS_MM_THRESHOLD = 200.0

_LAYER_WORDS: list[tuple[tuple[str, ...], Hint]] = [
    (("glaz", "window", "wind", "окн", "остекл"), "window"),
    (("door", "двер"), "door"),
    (("wall", "стен", "перегор", "partition"), "wall"),
    (
        (
            "furn",
            "мебел",
            "dim",
            "размер",
            "hatch",
            "штрих",
            "grid",
            "axis",
            "ось",
            "оси",
            "equip",
            "plumb",
            "сантех",
            "elec",
            "электр",
            "anno",
            "defpoints",
            "viewport",
        ),
        "other",
    ),
]


class DxfReadError(Exception):
    code = "IMPORT_FILE_UNREADABLE"


@dataclass(frozen=True)
class DxfReadResult:
    drawing: Drawing
    unit: str
    meters_per_unit: float
    #: Offset subtracted from every point (meters), so the plan starts at the origin.
    origin: tuple[float, float]
    notes: list[str] = field(default_factory=list)


def layer_hint(layer: str) -> Hint | None:
    low = layer.lower()
    for words, hint in _LAYER_WORDS:
        if any(w in low for w in words):
            return hint
    return None


def _flatten(entities: Iterable[DXFEntity], depth: int = 0) -> Iterator[tuple[DXFEntity, str]]:
    """Model-space entities with block references and polylines exploded; with each entity's
    effective layer (an entity on layer "0" inside a block takes the reference's layer)."""
    for e in entities:
        kind = e.dxftype()
        layer = e.dxf.get("layer", "0")
        if kind == "INSERT":
            if depth >= MAX_BLOCK_DEPTH:
                continue
            for sub in _flatten(e.virtual_entities(), depth + 1):  # type: ignore[attr-defined]
                yield sub[0], layer if sub[1] == "0" else sub[1]
        elif kind in ("LWPOLYLINE", "POLYLINE"):
            for sub in e.virtual_entities():  # type: ignore[attr-defined]
                yield sub, layer
        else:
            yield e, layer


def _load(data: bytes) -> DxfDocument:
    try:
        doc, auditor = recover.read(io.BytesIO(data))
    except (OSError, DXFStructureError) as exc:
        raise DxfReadError("The file is not a readable DXF drawing.") from exc
    if auditor.has_errors:
        raise DxfReadError("The DXF file is damaged and could not be repaired.")
    return doc


def read_dxf(data: bytes, *, unit: str | None = None) -> DxfReadResult:
    """`unit` overrides the file's unit ("mm", "cm", "m", "in", "ft")."""
    doc = _load(data)
    notes: list[str] = []
    raw: list[tuple[str, Hint | None, tuple[float, ...] | str]] = []
    for count, (e, layer) in enumerate(_flatten(doc.modelspace()), start=1):
        if count > MAX_ENTITIES:
            raise DxfReadError(f"The drawing has more than {MAX_ENTITIES} entities.")
        hint = layer_hint(layer)
        kind = e.dxftype()
        if kind == "LINE":
            s, t = e.dxf.start, e.dxf.end
            raw.append(("line", hint, (s.x, s.y, t.x, t.y)))
        elif kind == "ARC":
            c = e.dxf.center
            raw.append(
                (
                    "arc",
                    hint,
                    (
                        c.x,
                        c.y,
                        e.dxf.radius,
                        math.radians(e.dxf.start_angle),
                        math.radians(e.dxf.end_angle),
                    ),
                )
            )
        elif kind == "TEXT":
            p = e.dxf.insert
            raw.append(("text", None, (p.x, p.y)))
            raw.append(("label", None, str(e.dxf.text)))
        elif kind == "MTEXT":
            p = e.dxf.insert
            raw.append(("text", None, (p.x, p.y)))
            raw.append(("label", None, e.plain_text()))  # type: ignore[attr-defined]

    xs = [v for k, _, g in raw if k == "line" and isinstance(g, tuple) for v in (g[0], g[2])]
    ys = [v for k, _, g in raw if k == "line" and isinstance(g, tuple) for v in (g[1], g[3])]
    if not xs:
        raise DxfReadError("The drawing contains no lines in model space.")
    span = max(max(xs) - min(xs), max(ys) - min(ys))

    if unit is not None:
        if unit not in {name for name, _ in UNITS.values()}:
            raise DxfReadError(f"Unknown unit {unit!r}.")
        name, scale = next(v for v in UNITS.values() if v[0] == unit)
    else:
        code = int(doc.header.get("$INSUNITS", 0) or 0)
        if code in UNITS:
            name, scale = UNITS[code]
        else:
            name, scale = ("mm", 0.001) if span > UNITLESS_MM_THRESHOLD else ("m", 1.0)
            notes.append(
                f"The file does not state its units; read as {name} "
                f"(the drawing is {span:.0f} units wide)."
            )

    ox, oy = min(xs) * scale, min(ys) * scale
    drawing = Drawing()
    pending: tuple[float, float] | None = None
    for kind, hint, geom in raw:
        if kind == "line" and isinstance(geom, tuple):
            x0, y0, x1, y1 = (v * scale for v in geom)
            drawing.segments.append(
                Segment(_m(x0 - ox), _m(y0 - oy), _m(x1 - ox), _m(y1 - oy), hint)
            )
        elif kind == "arc" and isinstance(geom, tuple):
            cx, cy, r, a0, a1 = geom
            drawing.arcs.append(
                Arc(_m(cx * scale - ox), _m(cy * scale - oy), _m(r * scale), a0, a1, hint)
            )
        elif kind == "text" and isinstance(geom, tuple):
            pending = (geom[0] * scale - ox, geom[1] * scale - oy)
        elif kind == "label" and isinstance(geom, str) and pending is not None:
            text = " ".join(geom.split())
            if text:
                drawing.texts.append(Text(_m(pending[0]), _m(pending[1]), text))
            pending = None
    return DxfReadResult(drawing, name, scale, (_m(ox), _m(oy)), notes)


def _m(v: float) -> float:
    """Meters on the 1 mm grid (model precision)."""
    return round(v, 3) + 0.0
