"""Pure plan-geometry helpers shared by validation, the geometric checks (K2.5) and the layout
engine.

Tolerances (docs/building-model.md §4.1). `EPS` (0.1 mm, primitives.py) compares stored
coordinates: every stored length is rounded to 1 mm, so a real violation is at least 1 mm while
float noise stays far below EPS. Values *derived* from several rounded numbers (a roof underside
computed through tan(pitch), a sum of elevations) may be off by up to half a millimetre per
operand, hence DERIVED_TOLERANCE (1.5 mm). Polygon intersections smaller than
OVERLAP_AREA_TOLERANCE are contact, not overlap.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from shapely import LineString
from shapely.geometry.base import BaseGeometry

from app.modules.building.elements import Railing, Roof, Slab, Stair, Wall
from app.modules.building.enums import RoofType, StairType, WallAlignment
from app.modules.building.primitives import EPS, Rotation, Vec2, Vec3

Point = tuple[float, float]

DERIVED_TOLERANCE = 0.0015  # m
OVERLAP_AREA_TOLERANCE = 1e-3  # m²
ANGLE_TOLERANCE = 1e-5  # rad; stored angles are rounded to 1e-6 rad


def to_absolute(points: Sequence[Vec2], position: Vec3, rotation: Rotation) -> list[Point]:
    """Level-plan coordinates of an element-relative polygon (rotation.z about position)."""
    c, s = math.cos(rotation.z), math.sin(rotation.z)
    return [(position.x + p.x * c - p.y * s, position.y + p.x * s + p.y * c) for p in points]


def signed_area(points: Sequence[Point]) -> float:
    """Shoelace formula; positive for counter-clockwise polygons."""
    n = len(points)
    return 0.5 * sum(
        points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1]
        for i in range(n)
    )


def perimeter(points: Sequence[Point]) -> float:
    n = len(points)
    return sum(math.dist(points[i], points[(i + 1) % n]) for i in range(n))


def is_rectilinear(points: Sequence[Point]) -> bool:
    n = len(points)
    for i in range(n):
        (x0, y0), (x1, y1) = points[i], points[(i + 1) % n]
        if abs(x0 - x1) > EPS and abs(y0 - y1) > EPS:
            return False
    return True


def is_axis_aligned_rectangle(points: Sequence[Point]) -> bool:
    return len(points) == 4 and is_rectilinear(points)


def wall_axis(wall: Wall) -> tuple[Point, Point]:
    """Start and end of a wall's axis in level-plan coordinates."""
    start = (wall.position.x, wall.position.y)
    angle = wall.rotation.z
    end = (
        start[0] + wall.dimensions.length * math.cos(angle),
        start[1] + wall.dimensions.length * math.sin(angle),
    )
    return start, end


def segment_overlap_length(a: tuple[Point, Point], b: tuple[Point, Point]) -> float:
    """Length of the collinear overlap of two segments (0 if not collinear)."""
    (ax0, ay0), (ax1, ay1) = a
    dx, dy = ax1 - ax0, ay1 - ay0
    length = math.hypot(dx, dy)
    if length < EPS:
        return 0.0
    ux, uy = dx / length, dy / length
    for px, py in b:  # both endpoints of b must lie on a's supporting line
        if abs((px - ax0) * uy - (py - ay0) * ux) > EPS:
            return 0.0
    t0 = (b[0][0] - ax0) * ux + (b[0][1] - ay0) * uy
    t1 = (b[1][0] - ax0) * ux + (b[1][1] - ay0) * uy
    lo, hi = max(0.0, min(t0, t1)), min(length, max(t0, t1))
    return max(0.0, hi - lo)


def polygon_edges(points: Sequence[Point]) -> list[tuple[Point, Point]]:
    n = len(points)
    return [(points[i], points[(i + 1) % n]) for i in range(n)]


def is_axis_aligned(angle: float) -> bool:
    """True if `angle` (radians) is a multiple of 90 degrees (rectilinear v1 geometry)."""
    quarter = math.pi / 2
    return abs(angle / quarter - round(angle / quarter)) * quarter < ANGLE_TOLERANCE


def is_untilted(rotation: Rotation) -> bool:
    """Only yaw (rotation.z) is used by walls, openings, stairs, slabs and roofs."""
    return abs(rotation.x) < ANGLE_TOLERANCE and abs(rotation.y) < ANGLE_TOLERANCE


# --- Walls ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class WallFrame:
    """Wall-local frame (docs/3d-engine.md §4): u along the axis from the start (0..length),
    v across it (+v = left face = +normal). [v0, v1] is the body's extent across the axis."""

    start: Point
    ux: float
    uy: float
    length: float
    v0: float
    v1: float

    def at(self, u: float, v: float = 0.0) -> Point:
        return (
            self.start[0] + u * self.ux - v * self.uy,
            self.start[1] + u * self.uy + v * self.ux,
        )

    def local(self, p: Point) -> tuple[float, float]:
        """(u, v) of a plan point."""
        dx, dy = p[0] - self.start[0], p[1] - self.start[1]
        return dx * self.ux + dy * self.uy, -dx * self.uy + dy * self.ux

    @property
    def axis(self) -> tuple[Point, Point]:
        return self.start, self.at(self.length)

    def footprint(self, u0: float = 0.0, u1: float | None = None) -> list[Point]:
        """CCW plan rectangle of the wall body between u0 and u1 (default: the whole axis;
        corner joins are not modelled)."""
        end = self.length if u1 is None else u1
        return [
            self.at(u0, self.v0),
            self.at(end, self.v0),
            self.at(end, self.v1),
            self.at(u0, self.v1),
        ]


def wall_frame(wall: Wall) -> WallFrame:
    t = wall.dimensions.thickness
    v0, v1 = {
        WallAlignment.CENTER: (-t / 2, t / 2),
        WallAlignment.LEFT: (0.0, t),
        WallAlignment.RIGHT: (-t, 0.0),
    }[wall.properties.alignment]
    return WallFrame(
        start=(wall.position.x, wall.position.y),
        ux=math.cos(wall.rotation.z),
        uy=math.sin(wall.rotation.z),
        length=wall.dimensions.length,
        v0=v0,
        v1=v1,
    )


# --- Stairs -----------------------------------------------------------------------------------


def is_half_turn(stair: Stair) -> bool:
    return stair.properties.stair_type == StairType.HALF_TURN


def flight_risers(stair: Stair) -> tuple[int, ...]:
    """Risers per flight: (n,) for a straight stair; (ceil(n/2), floor(n/2)) for a half turn."""
    n = stair.properties.risers
    return (math.ceil(n / 2), n // 2) if is_half_turn(stair) else (n,)


def stair_breadth(stair: Stair) -> float:
    """Plan size across the run (local y): one flight wide, or two for a half turn."""
    w = stair.dimensions.width
    return 2 * w if is_half_turn(stair) else w


def _local_rect(stair: Stair, x0: float, y0: float, x1: float, y1: float) -> list[Point]:
    return to_absolute(
        [Vec2(x=x0, y=y0), Vec2(x=x1, y=y0), Vec2(x=x1, y=y1), Vec2(x=x0, y=y1)],
        stair.position,
        stair.rotation,
    )


def _local_point(stair: Stair, x: float, y: float) -> Point:
    c, s = math.cos(stair.rotation.z), math.sin(stair.rotation.z)
    return (stair.position.x + x * c - y * s, stair.position.y + x * s + y * c)


def stair_region(stair: Stair, x0: float = 0.0, x1: float | None = None) -> list[Point]:
    """CCW plan rectangle of the stair between local x0..x1 along its run (default: all of
    it), across its whole breadth. A flight runs along local +x from the first riser and spans
    local +y by its width; a half turn spans two flights (docs/building-model.md)."""
    end = stair.dimensions.run_length if x1 is None else x1
    return _local_rect(stair, x0, 0.0, end, stair_breadth(stair))


def stair_point(stair: Stair, along: float) -> Point:
    """Plan point on the first flight's centre line at local x = `along` (may lie beyond it)."""
    return _local_point(stair, along, stair.dimensions.width / 2)


def stair_start(stair: Stair, probe: float) -> Point:
    """Where the stair is entered: `probe` before its first riser, on the first flight's axis."""
    return stair_point(stair, -probe)


def stair_arrival(stair: Stair, probe: float) -> Point:
    """Where the stair arrives on the upper floor, `probe` beyond its last riser: past the end
    of a straight flight; beside the start (on the second flight's axis) for a half turn."""
    p, w = stair.properties, stair.dimensions.width
    if not is_half_turn(stair):
        return stair_point(stair, stair.dimensions.run_length + probe)
    n1, n2 = flight_risers(stair)
    end = (n1 - 1) * p.tread_depth - (n2 - 1) * p.tread_depth
    return _local_point(stair, end - probe, 1.5 * w)


def stair_high_regions(stair: Stair, height: float) -> list[list[Point]]:
    """Plan rectangles of the stair whose treads or landing are higher than `height` above its
    base (docs/3d-engine.md §9). Tread j (1-based) of a flight is j risers above the flight's
    start; a half turn's landing is ceil(n/2) risers up, its second flight continues from it."""
    p, w = stair.properties, stair.dimensions.width
    r, t = p.riser_height, p.tread_depth
    first = math.floor((height + DERIVED_TOLERANCE) / r) + 1  # first riser count above height
    if not is_half_turn(stair):
        if first > p.risers - 1:
            return []
        return [stair_region(stair, (first - 1) * t)]
    n1, n2 = flight_risers(stair)
    f = (n1 - 1) * t  # the first flight's run; the landing follows it
    out: list[list[Point]] = []
    if first <= n1 - 1:  # treads of the first flight
        out.append(_local_rect(stair, (first - 1) * t, 0.0, f, w))
    if first <= n1:  # the landing
        out.append(_local_rect(stair, f, 0.0, stair.dimensions.run_length, 2 * w))
    j = max(1, first - n1)  # first tread of the second flight above `height`
    if j <= n2 - 1:
        out.append(_local_rect(stair, f - (n2 - 1) * t, w, f - (j - 1) * t, 2 * w))
    return out


def stair_flight_run(stair: Stair) -> float:
    """Plan length of the (first) flight: run_length, less the landing of a half turn."""
    if not is_half_turn(stair):
        return stair.dimensions.run_length
    return (flight_risers(stair)[0] - 1) * stair.properties.tread_depth


# --- Roofs ------------------------------------------------------------------------------------


def roof_underside(roof: Roof, p: Point) -> float:
    """Height of the roof's underside above its level at plan point `p` (docs/3d-engine.md §8):
    `position.z` is the top of the covering at the eaves, `thickness` is vertical, and pitched
    planes rise from the eaves (gable: the two eaves parallel to the ridge; hip: all four)."""
    base = roof.position.z - roof.dimensions.thickness
    if roof.properties.roof_type == RoofType.FLAT:
        return base
    pts = to_absolute(roof.properties.outline, roof.position, roof.rotation)
    x0, x1 = min(q[0] for q in pts), max(q[0] for q in pts)
    y0, y1 = min(q[1] for q in pts), max(q[1] for q in pts)
    to_x_eaves = min(p[1] - y0, y1 - p[1])  # distance to the eaves running along x
    to_y_eaves = min(p[0] - x0, x1 - p[0])
    if roof.properties.roof_type == RoofType.SHED:
        # One plane rising from the low eaves to the high side.
        d = {
            "N": p[1] - y0,
            "S": y1 - p[1],
            "E": p[0] - x0,
            "W": x1 - p[0],
        }[roof.properties.high_side or "N"]
    elif roof.properties.roof_type == RoofType.HIP:
        # A gable end (1.6.0) has no eaves: the hip planes rise from the other three sides.
        end = roof.properties.gable_end
        if end == "E":
            to_y_eaves = p[0] - x0
        elif end == "W":
            to_y_eaves = x1 - p[0]
        elif end == "N":
            to_x_eaves = p[1] - y0
        elif end == "S":
            to_x_eaves = y1 - p[1]
        d = min(to_x_eaves, to_y_eaves)
    else:
        d = to_x_eaves if roof.properties.ridge_axis == "x" else to_y_eaves
    return base + math.tan(math.radians(roof.properties.pitch_deg)) * d


def abutting_sides(
    bounds: tuple[float, float, float, float], walls: Sequence[BaseGeometry]
) -> set[str]:
    """Sides ("west", "east", "south", "north") of an axis-aligned roof outline `bounds`
    (x0, y0, x1, y1) that run along the outer face of `walls` — exterior walls that do not
    support the roof (a lean-to, a garage or wing roof against the house) — over at least half
    their length: there the roof meets the wall instead of overhanging it (1.4.0). Shared by
    the geometric check (`roof.overhang`) and the layout engine's per-volume roofs (1.5.0)."""
    x0, y0, x1, y1 = bounds
    edges = {
        "west": LineString([(x0, y0), (x0, y1)]),
        "east": LineString([(x1, y0), (x1, y1)]),
        "south": LineString([(x0, y0), (x1, y0)]),
        "north": LineString([(x0, y1), (x1, y1)]),
    }
    out = set()
    for side, edge in edges.items():
        band = edge.buffer(0.01)
        touching = sum(w.intersection(band).area / 0.01 for w in walls)  # one-sided: length
        if touching >= 0.5 * edge.length:
            out.add(side)
    return out


def shared_boundary_length(a: Sequence[Point], b: Sequence[Point]) -> float:
    """Total collinear overlap of the edges of two closed rings."""
    return sum(segment_overlap_length(ea, eb) for ea in polygon_edges(a) for eb in polygon_edges(b))


def railing_line(railing: Railing) -> tuple[Point, Point]:
    """Plan base line of a railing (it runs along local +x from `position`)."""
    c, s = math.cos(railing.rotation.z), math.sin(railing.rotation.z)
    start = (railing.position.x, railing.position.y)
    length = railing.dimensions.length
    return start, (start[0] + length * c, start[1] + length * s)


@dataclass(frozen=True)
class GableEnd:
    """One end of a gable roof seen from outside: its left corner on the outline, the direction
    along it (as an exterior wall runs, outside on its right) and its length."""

    corner: Point
    direction: Point
    length: float
    slope: float
    thickness: float
    overhang: float

    def headroom(self, u: float) -> float:
        """The roof's underside at offset `u`, above the roof's `position.z`."""
        return min(u, self.length - u) * self.slope - self.thickness


def gable_end(roof: Roof, end: str) -> GableEnd | None:
    """The end `end` (N/S/E/W) of a gable roof; None where the roof has no gable."""
    p = roof.properties
    if p.roof_type != RoofType.GABLE or (end in ("E", "W")) != (p.ridge_axis == "x"):
        return None
    pts = to_absolute(p.outline, roof.position, roof.rotation)
    x0, x1 = min(q[0] for q in pts), max(q[0] for q in pts)
    y0, y1 = min(q[1] for q in pts), max(q[1] for q in pts)
    corner, direction = {
        "S": ((x0, y0), (1.0, 0.0)),
        "E": ((x1, y0), (0.0, 1.0)),
        "N": ((x1, y1), (-1.0, 0.0)),
        "W": ((x0, y1), (0.0, -1.0)),
    }[end]
    return GableEnd(
        corner,
        direction,
        x1 - x0 if direction[0] else y1 - y0,
        math.tan(math.radians(p.pitch_deg)),
        roof.dimensions.thickness,
        roof.dimensions.overhang,
    )


def ground_depth(elements: Iterable[object]) -> float:
    """How far the ground lies below the ground storey's floor (0 for a house on the ground)."""
    return max(
        (
            e.properties.base.height
            for e in elements
            if isinstance(e, Slab) and e.properties.base is not None
        ),
        default=0.0,
    )
