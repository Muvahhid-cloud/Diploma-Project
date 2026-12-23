"""Synthetic CAD-style floor plans for the plan-import tests (drawn like an architect would).

Walls are two face lines (exterior 0.30 m, interior 0.12 m) broken at openings, with short jamb
caps; a door is a gap with its swing arc and leaf line; a window is a gap with three glazing
lines (both faces and the middle). Room names are texts inside the rooms.

    y=8  +---------------- window N (x 2..3.5) ------+
         |   "Living room"   |   "Спальня"            |
         |                   door (y 3..3.8)          window E (y 3..4.5)
         |                   |                        |
    y=0  +-- entrance door (x 1.5..2.4) --------------+
         x=0                 x=6                     x=10
"""

import io
import math

from ezdxf.filemanagement import new as new_dxf

from app.modules.plan_import.domain.drawing import Arc, Drawing, Segment, Text

EXT = 0.3
INT = 0.12


def _h(d: Drawing, y: float, x0: float, x1: float, cuts: list[tuple[float, float]]) -> None:
    """Horizontal line at y from x0 to x1, broken at the cuts."""
    x = x0
    for a, b in sorted(cuts):
        if a > x:
            d.segments.append(Segment(x, y, a, y))
        x = b
    if x1 > x:
        d.segments.append(Segment(x, y, x1, y))


def _v(d: Drawing, x: float, y0: float, y1: float, cuts: list[tuple[float, float]]) -> None:
    y = y0
    for a, b in sorted(cuts):
        if a > y:
            d.segments.append(Segment(x, y, x, a))
        y = b
    if y1 > y:
        d.segments.append(Segment(x, y, x, y1))


def _window_h(d: Drawing, y: float, a: float, b: float, t: float) -> None:
    for dy in (-t / 2, 0.0, t / 2):
        d.segments.append(Segment(a, y + dy, b, y + dy))
    for x in (a, b):
        d.segments.append(Segment(x, y - t / 2, x, y + t / 2))


def _window_v(d: Drawing, x: float, a: float, b: float, t: float) -> None:
    for dx in (-t / 2, 0.0, t / 2):
        d.segments.append(Segment(x + dx, a, x + dx, b))
    for y in (a, b):
        d.segments.append(Segment(x - t / 2, y, x + t / 2, y))


def sample_house() -> Drawing:
    d = Drawing()
    h = EXT / 2
    south_door = (1.5, 2.4)
    north_window = (2.0, 3.5)
    east_window = (3.0, 4.5)
    inner_door = (3.0, 3.8)
    # Exterior: outer and inner face rectangles, broken at the openings.
    _h(d, -h, -h, 10 + h, [south_door])
    _h(d, h, h, 10 - h, [south_door])
    _h(d, 8 + h, -h, 10 + h, [north_window])
    _h(d, 8 - h, h, 10 - h, [north_window])
    _v(d, -h, -h, 8 + h, [])
    _v(d, h, h, 8 - h, [])
    _v(d, 10 + h, -h, 8 + h, [east_window])
    _v(d, 10 - h, h, 8 - h, [east_window])
    # Interior wall x = 6 between the inner faces, with a door.
    _v(d, 6 - INT / 2, h, 8 - h, [inner_door])
    _v(d, 6 + INT / 2, h, 8 - h, [inner_door])
    # Jamb caps of the doors.
    for x in south_door:
        d.segments.append(Segment(x, -h, x, h))
    for y in inner_door:
        d.segments.append(Segment(6 - INT / 2, y, 6 + INT / 2, y))
    # Windows.
    _window_h(d, 8, *north_window, EXT)
    _window_v(d, 10, *east_window, EXT)
    # Door swings: entrance hinged at x = 1.5 opening inwards; interior hinged at y = 3.0.
    d.arcs.append(Arc(1.5, 0.0, 0.9, 0.0, math.pi / 2))
    d.segments.append(Segment(1.5, h, 1.5, 0.9))  # the open leaf
    d.arcs.append(Arc(6.0, 3.0, 0.8, 0.0, math.pi / 2))
    d.segments.append(Segment(6 + INT / 2, 3.0, 6.8, 3.0))
    # Room names (and an area label, which is not a name).
    d.texts += [Text(3.0, 4.0, "Living room"), Text(3.0, 3.4, "24.0 m²"), Text(8.0, 4.0, "Спальня")]
    return d


MM = 1000.0
OFFSET = (50_000.0, 20_000.0)  # CAD plans often sit far from the origin


def to_dxf(
    d: Drawing,
    *,
    units: int = 4,
    scale: float = MM,
    door_block: bool = False,
    wall_layer: str = "A-WALL",
) -> bytes:
    """The drawing as a DXF file (millimetres, far from the origin, on CAD-style layers)."""
    doc = new_dxf("R2018")
    doc.header["$INSUNITS"] = units
    msp = doc.modelspace()
    ox, oy = OFFSET

    def p(x: float, y: float) -> tuple[float, float]:
        return (x * scale + ox, y * scale + oy)

    for s in d.segments:
        msp.add_line(p(s.x0, s.y0), p(s.x1, s.y1), dxfattribs={"layer": wall_layer})
    for i, a in enumerate(d.arcs):
        if door_block:
            # A door symbol as a block (entities on layer 0 take the reference's layer).
            name = f"DOOR_{i}"
            blk = doc.blocks.new(name=name)
            blk.add_arc((0, 0), a.r * scale, math.degrees(a.a0), math.degrees(a.a1))
            msp.add_blockref(name, p(a.cx, a.cy), dxfattribs={"layer": "A-DOOR"})
        else:
            msp.add_arc(
                p(a.cx, a.cy),
                a.r * scale,
                math.degrees(a.a0),
                math.degrees(a.a1),
                dxfattribs={"layer": "A-DOOR"},
            )
    for t in d.texts:
        msp.add_text(t.text, dxfattribs={"layer": "A-ANNO-TEXT", "insert": p(t.x, t.y)})
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode("utf-8")
