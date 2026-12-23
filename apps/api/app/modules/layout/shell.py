"""Shell-first building (spec 1.6.0 `shell`, S1, decision 25, docs/3d-engine.md §16.27).

A picture shows the outside of a house: its boxes, their roofs, the bands and skins on their
faces. `build_shell` turns that shell into a BuildingModel deterministically:

1. volumes -> one outline per storey (the union of the boxes standing on it; wall axes), the
   positions snapped to `shell_grid`; boxes on one storey may touch but not overlap, a box above
   the ground rests on (or projects beyond) the storey below, an outline has no courtyard;
2. exterior walls along each outline, split at every box corner so that each wall belongs to
   one box and carries either the slab above it or the roof piece of its box;
3. slabs: the ground slab and one floor slab per upper storey (outer wall faces);
4. roofs: one per box, over the part of its top that no storey above covers (a box partly
   under another one gets a roof on each exposed rectangle). A side over a wall overhangs, a
   side against a taller wall meets it (`abutting`, as `layout/roofs.py`), a side that meets
   another roof of the same height is a join (the smaller pitched roof runs into the larger
   one, flat roofs of one height become one roof). A roof that cannot form as asked (a hip
   against the house) is built as the closest that can and the difference is reported;
5. roof bands (`roof.properties.role: band`): lean-to strips hung on the walls at the top of a
   storey, where the storey above continues the facade;
6. openings: the entrance door, a garage door per garage box, windows per face pattern;
7. the inside, until S3 fits the rooms: one open room per storey (a garage box is its own
   room behind an interior wall) and a straight flight per storey, so the shell is a valid,
   reachable model;
8. the existing post-steps for parts the spec already describes: the porch, frames
   (`treatments`), the base band and gable cladding (`details`), each kept only if valid.

Every part that is not built as asked is reported (`LAYOUT_SHELL_PART_SKIPPED`), never dropped
silently. Pure: same spec + profile + config + namespace = same model.
"""

import itertools
import math
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from shapely import Point as ShapelyPoint
from shapely import Polygon as ShapelyPolygon
from shapely import box, set_precision, unary_union
from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient
from shapely.ops import split

from app.modules.building.appearance import resolve_color
from app.modules.building.design import DesignRecord
from app.modules.building.elements import (
    Chimney,
    ChimneyDimensions,
    ChimneyProperties,
    Door,
    DoorDimensions,
    DoorProperties,
    Element,
    Relationship,
    Roof,
    RoofDimensions,
    RoofProperties,
    Room,
    RoomDimensions,
    RoomProperties,
    Slab,
    SlabDimensions,
    SlabProperties,
    Stair,
    StairDimensions,
    StairProperties,
    Wall,
    WallDimensions,
    WallProperties,
    Window,
    WindowDimensions,
    WindowProperties,
)
from app.modules.building.enums import (
    DoorKind,
    DoorSwing,
    Layer,
    Origin,
    RelationshipKind,
    RoofType,
    RoomType,
    SlabKind,
    StairType,
    WallKind,
    WindowKind,
    Zone,
)
from app.modules.building.geometry import Point
from app.modules.building.hosting import free_intervals, junction_zones
from app.modules.building.issues import Issue
from app.modules.building.model import (
    SCHEMA_VERSION,
    BuildingInfo,
    BuildingModel,
    Level,
    ModelMetadata,
)
from app.modules.building.primitives import EPS, Rotation, Vec2, Vec3
from app.modules.building.specification import (
    BuildingSpecification,
    Composition,
    CrossGable,
    FacadeFinish,
    FacadeSide,
    OpeningPattern,
    RoofBand,
    Shell,
    ShellChimney,
    ShellFace,
    ShellOpening,
    ShellRoof,
    WindowStyle,
)
from app.modules.building.validation import error_keys, errors, validate_model
from app.modules.layout.build import Ids, door_sizes
from app.modules.layout.config import LayoutConfig
from app.modules.layout.details import apply_details
from app.modules.layout.plan import StairDesign
from app.modules.layout.planner import PlanningError, design_stair
from app.modules.layout.treatments import apply_treatments
from app.modules.rules.profile import BuildingRulesProfile

SHELL_VERSION = "shell@1"
# Skins a picture's facade colour may tint (painted render, plaster, boards or siding).
PAINTABLE = frozenset({None, FacadeFinish.WHITE_PLASTER, FacadeFinish.TIMBER_CLADDING})

Compass = Literal["south", "north", "west", "east"]
Rect = tuple[float, float, float, float]  # x0, y0, x1, y1 (wall axes)

# Model frame (building/facades.py): front = south (-y), left = west (-x).
FACADE_OF: dict[Compass, FacadeSide] = {
    "south": FacadeSide.FRONT,
    "north": FacadeSide.REAR,
    "west": FacadeSide.LEFT,
    "east": FacadeSide.RIGHT,
}
COMPASS_OF: dict[FacadeSide, Compass] = {v: k for k, v in FACADE_OF.items()}
_LETTER: dict[Compass, Literal["N", "S", "E", "W"]] = {
    "north": "N",
    "south": "S",
    "east": "E",
    "west": "W",
}
_NORMAL: dict[Compass, tuple[float, float]] = {
    "south": (0.0, -1.0),
    "north": (0.0, 1.0),
    "west": (-1.0, 0.0),
    "east": (1.0, 0.0),
}
_STREET_ORDER: dict[Compass, int] = {"south": 0, "east": 1, "west": 2, "north": 3}
_PROBE = 0.05  # how far inside a wall's line its storey is probed (m)


class ShellError(Exception):
    """The shell cannot be built: `code` is LAYOUT_SHELL_INVALID (what was asked is not a
    buildable shell) or LAYOUT_INVALID (the built model failed validation)."""

    def __init__(self, code: str, message: str, issues: list[Issue]) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.issues = issues


@dataclass
class ShellResult:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


def _r(v: float) -> float:
    return round(v, 3)


@dataclass(frozen=True)
class _Box:
    index: int
    key: str
    rect: Rect
    lo: int  # first storey
    hi: int  # one past the last storey
    roof: ShellRoof
    garage: bool

    def on(self, storey: int) -> bool:
        return self.lo <= storey < self.hi

    @property
    def path(self) -> str:
        return f"/shell/volumes/{self.index}"

    @property
    def poly(self) -> ShapelyPolygon:
        return box(*self.rect)


@dataclass
class _Wall:
    key: str
    storey: int
    start: Point
    end: Point
    side: Compass | None  # outward facade of an exterior wall; None = interior
    owner: _Box | None
    carries: str | None = None  # semantic key of the slab or roof it supports
    occupied: list[tuple[float, float]] = field(default_factory=list)
    junctions: list[tuple[float, float]] = field(default_factory=list)

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)

    @property
    def exterior(self) -> bool:
        return self.side is not None

    def point(self, t: float) -> Point:
        (ax, ay), (bx, by) = self.start, self.end
        f = t / self.length
        return (ax + (bx - ax) * f, ay + (by - ay) * f)

    def inward(self, t: float, d: float = _PROBE) -> Point:
        x, y = self.point(t)
        if self.side is None:
            return (x, y)
        nx, ny = _NORMAL[self.side]
        return (x - nx * d, y - ny * d)

    def free(self, width: float, margin: float, gap: float) -> list[tuple[float, float]]:
        spans = free_intervals([(margin, self.length - margin)], self.occupied, gap)
        spans = free_intervals(spans, self.junctions)
        return [(a, b) for a, b in spans if b - a >= width - 1e-6]


@dataclass
class _RoofPiece:
    key: str
    box: _Box
    storey: int
    rect: Rect
    sides: dict[Compass, str] = field(default_factory=dict)  # wall / abut / join


@dataclass
class _Opening:
    key: str
    wall: _Wall
    offset: float
    width: float
    height: float
    sill: float = 0.0
    door: DoorKind | None = None
    swing: DoorSwing = DoorSwing.LEFT
    material: str = "glass"
    window_kind: WindowKind = WindowKind.CASEMENT
    mullions: int = 0
    size_class: WindowStyle | None = None
    guard: Literal["glass"] | None = None


# --- geometry helpers -----------------------------------------------------------------------


def _snap(v: float, grid: float) -> float:
    return _r(round(v / grid) * grid)


def _clean(geom: BaseGeometry) -> BaseGeometry:
    return set_precision(geom, 0.001)


def _ring(poly: ShapelyPolygon) -> list[Point]:
    """CCW boundary without collinear vertices, starting at its lowest-left vertex."""
    shape = orient(poly, sign=1.0)
    pts = [(_r(x), _r(y)) for x, y in list(shape.exterior.coords)[:-1]]
    clean: list[Point] = []
    n = len(pts)
    for i in range(n):
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-9:
            clean.append(b)
    start = min(range(len(clean)), key=lambda i: (clean[i][1], clean[i][0]))
    return clean[start:] + clean[:start]


def _side_of(a: Point, b: Point) -> Compass:
    """Outward facade of a CCW outline edge a -> b (its right-hand side)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if abs(dy) < 1e-9:
        return "south" if dx > 0 else "north"
    return "east" if dy > 0 else "west"


def _rectangles(geom: BaseGeometry) -> list[Rect]:
    """A rectilinear (multi)polygon as rectangles: vertical strips at every vertex x, then
    neighbouring strips with the same y-interval merged. Deterministic (sorted)."""
    if geom.is_empty:
        return []
    polys = [geom] if isinstance(geom, ShapelyPolygon) else list(getattr(geom, "geoms", []))
    xs: set[float] = set()
    for p in polys:
        if not isinstance(p, ShapelyPolygon):
            continue
        xs |= {_r(x) for x, _ in p.exterior.coords}
        for hole in p.interiors:
            xs |= {_r(x) for x, _ in hole.coords}
    cuts = sorted(xs)
    _, miny, _, maxy = geom.bounds
    strips: list[Rect] = []
    for x0, x1 in itertools.pairwise(cuts):
        if x1 - x0 < 1e-6:
            continue
        part = _clean(geom.intersection(box(x0, miny - 1, x1, maxy + 1)))
        pieces = [part] if isinstance(part, ShapelyPolygon) else list(getattr(part, "geoms", []))
        for q in pieces:
            if isinstance(q, ShapelyPolygon) and q.area > 1e-6:
                _, qy0, _, qy1 = q.bounds
                strips.append((x0, _r(qy0), x1, _r(qy1)))
    strips.sort(key=lambda r: (r[1], r[3], r[0]))
    merged: list[Rect] = []
    for r in strips:
        if merged:
            m = merged[-1]
            if abs(m[1] - r[1]) < 1e-6 and abs(m[3] - r[3]) < 1e-6 and abs(m[2] - r[0]) < 1e-6:
                merged[-1] = (m[0], m[1], r[2], m[3])
                continue
        merged.append(r)
    return sorted(merged, key=lambda r: (r[1], r[0], r[3], r[2]))


def _edge(rect: Rect, side: Compass) -> LineString:
    x0, y0, x1, y1 = rect
    return {
        "south": LineString([(x0, y0), (x1, y0)]),
        "north": LineString([(x0, y1), (x1, y1)]),
        "west": LineString([(x0, y0), (x0, y1)]),
        "east": LineString([(x1, y0), (x1, y1)]),
    }[side]


def _on_boundary(line: LineString, poly: BaseGeometry | None) -> float:
    """Length of `line` that runs along the boundary of `poly`."""
    if poly is None or poly.is_empty:
        return 0.0
    return float(line.intersection(poly.boundary.buffer(0.005)).length)


# --- the builder ----------------------------------------------------------------------------


class _Builder:
    def __init__(
        self,
        spec: BuildingSpecification,
        shell: Shell,
        profile: BuildingRulesProfile,
        config: LayoutConfig,
        ids: Ids,
    ) -> None:
        self.spec = spec
        self.shell = shell
        self.profile = profile
        self.cfg = config
        self.ids = ids
        self.notes: list[str] = []
        self.warnings: list[Issue] = []
        self.half = config.exterior_wall_thickness / 2
        self.f2f = spec.targets.floor_to_floor_height_m
        self.wall_h = _r(self.f2f - config.floor_slab_thickness)
        self.storeys = shell.storeys
        self.counters: dict[str, int] = {}
        self.boxes = self._boxes()
        self.outlines = self._outlines()
        self.walls: list[_Wall] = []
        self.roofs: list[_RoofPiece] = []
        self.openings: list[_Opening] = []
        self.voids: dict[int, Rect] = {}  # storey -> stair opening region (to the wall axis)
        self.stairs: list[tuple[int, Point, float]] = []  # storey, start, yaw
        self.alias: dict[str, str] = {}  # merged flat roof piece -> the roof that holds it
        self.gable_spans = self._gable_spans()
        self.chimney_spots: list[_Spot] = []

    # --- 1. volumes and outlines ------------------------------------------------------------

    def _skip(self, path: str, message: str) -> None:
        self.warnings.append(
            Issue(severity="warning", code="LAYOUT_SHELL_PART_SKIPPED", path=path, message=message)
        )

    def _boxes(self) -> list[_Box]:
        g = self.cfg.shell_grid
        out = []
        snapped = False
        for i, v in enumerate(self.shell.volumes):
            x0, y0 = _snap(v.x_m, g), _snap(v.y_m, g)
            x1, y1 = _snap(v.x_m + v.width_m, g), _snap(v.y_m + v.depth_m, g)
            snapped |= any(
                abs(a - b) > 1e-6
                for a, b in ((x0, v.x_m), (y0, v.y_m), (x1 - x0, v.width_m), (y1 - y0, v.depth_m))
            )
            out.append(
                _Box(
                    i,
                    v.key,
                    (x0, y0, x1, y1),
                    v.base_storey,
                    v.base_storey + v.storeys,
                    v.roof,
                    v.garage,
                )
            )
        out, aligned = self._align(out)
        if snapped:
            self.notes.append(f"Shell positions and sizes were rounded to {g * 100:.0f} cm.")
        if aligned:
            self.notes.append(
                "Volume edges closer than a wall's thickness to another volume's edge were "
                f"aligned with it ({', '.join(aligned)})."
            )
        problems: list[Issue] = []

        def bad(path: str, message: str) -> None:
            problems.append(
                Issue(severity="error", code="LAYOUT_SHELL_INVALID", path=path, message=message)
            )

        for a in out:
            for b in out:
                if b.index <= a.index or not (a.lo < b.hi and b.lo < a.hi):
                    continue
                shared = a.poly.intersection(b.poly).area
                if shared > 0.01:
                    bad(
                        b.path,
                        f"Volumes {a.key} and {b.key} overlap by {shared:.1f} m² on the same "
                        "storey; volumes may touch but not overlap",
                    )
            if a.garage and a.lo > 0:
                bad(a.path, f"The garage volume {a.key} must stand on the ground")
        if not any(b.lo == 0 for b in out):
            bad("/shell/volumes", "No volume stands on the ground")
        if problems:
            raise ShellError("LAYOUT_SHELL_INVALID", "The shell cannot be built", problems)
        return out

    def _align(self, boxes: list[_Box]) -> tuple[list[_Box], list[str]]:
        """Edges of different volumes closer than the exterior wall thickness are one line
        (an estimate from a picture is not a 10 cm set-back): each takes the value of the
        earliest volume's edge in its group."""
        tol = self.cfg.exterior_wall_thickness
        moved: set[str] = set()
        rects = [list(b.rect) for b in boxes]
        for axis in (0, 1):
            coords = sorted(
                (rects[i][axis + side], i) for i in range(len(boxes)) for side in (0, 2)
            )
            groups: list[list[tuple[float, int]]] = []
            for c in coords:
                if groups and c[0] - groups[-1][-1][0] < tol - 1e-9:
                    groups[-1].append(c)
                else:
                    groups.append([c])
            for group in groups:
                keep = min(group, key=lambda c: (c[1], c[0]))[0]
                for value, i in group:
                    if abs(value - keep) < 1e-9:
                        continue
                    for side in (0, 2):
                        if abs(rects[i][axis + side] - value) < 1e-9:
                            rects[i][axis + side] = keep
                            moved.add(boxes[i].key)
        out = [
            _Box(b.index, b.key, (r[0], r[1], r[2], r[3]), b.lo, b.hi, b.roof, b.garage)
            for b, r in zip(boxes, rects, strict=True)
        ]
        return out, sorted(moved)

    def _outlines(self) -> list[ShapelyPolygon]:
        problems: list[Issue] = []
        outlines: list[ShapelyPolygon] = []
        for s in range(self.storeys):
            boxes = [b.poly for b in self.boxes if b.on(s)]
            shape = _clean(unary_union(boxes)) if boxes else None
            path = "/shell/volumes"
            if shape is None or shape.is_empty:
                problems.append(_invalid(path, f"Storey {s + 1} has no volume"))
                continue
            if not isinstance(shape, ShapelyPolygon):
                problems.append(
                    _invalid(path, f"The volumes of storey {s + 1} do not join into one building")
                )
                continue
            if shape.interiors:
                problems.append(
                    _invalid(
                        path, f"The volumes of storey {s + 1} enclose a courtyard (not built yet)"
                    )
                )
                continue
            if s > 0 and outlines and shape.intersection(outlines[-1]).area < 1.0:
                problems.append(_invalid(path, f"Storey {s + 1} does not rest on the storey below"))
                continue
            outlines.append(shape)
        if problems:
            raise ShellError("LAYOUT_SHELL_INVALID", "The shell cannot be built", problems)
        return outlines

    def outline(self, storey: int) -> ShapelyPolygon | None:
        return self.outlines[storey] if 0 <= storey < len(self.outlines) else None

    def covered_above(self, storey: int, p: Point) -> bool:
        above = self.outline(storey + 1)
        return above is not None and above.contains(ShapelyPoint(p))

    # --- 2. walls ---------------------------------------------------------------------------

    def build_walls(self) -> None:
        xs = sorted({c for b in self.boxes for c in (b.rect[0], b.rect[2])})
        ys = sorted({c for b in self.boxes for c in (b.rect[1], b.rect[3])})
        for s, outline in enumerate(self.outlines):
            ring = _ring(outline)
            seen: dict[str, int] = {}
            for i, a in enumerate(ring):
                b = ring[(i + 1) % len(ring)]
                side = _side_of(a, b)
                horizontal = abs(a[1] - b[1]) < 1e-9
                lo, hi = (a[0], b[0]) if horizontal else (a[1], b[1])
                line = a[1] if horizontal else a[0]
                # A cross gable splits only the wall of its own facade and storey.
                own = [
                    c
                    for g in self.gable_spans
                    if g.side == side and abs(g.line - line) < 1e-6 and s == g.box.hi - 1
                    for c in (g.a, g.b)
                ]
                cuts = sorted(
                    {
                        c
                        for c in [*(xs if horizontal else ys), *own]
                        if min(lo, hi) + 1e-6 < c < max(lo, hi) - 1e-6
                    }
                )
                cuts.sort(reverse=hi < lo)
                stops = [lo, *cuts, hi]
                for p, q in itertools.pairwise(stops):
                    start = (p, a[1]) if horizontal else (a[0], p)
                    end = (q, a[1]) if horizontal else (a[0], q)
                    wall = _Wall("", s, start, end, side, None)
                    probe = wall.inward(wall.length / 2)
                    owner = next(
                        (
                            bx
                            for bx in self.boxes
                            if bx.on(s) and bx.poly.contains(ShapelyPoint(probe))
                        ),
                        None,
                    )
                    if owner is None:  # cannot happen: every outline edge bounds a box
                        raise ShellError("LAYOUT_INVALID", "A shell wall belongs to no volume", [])
                    base = f"wall:shell:L{s}:{owner.key}:{side}"
                    seen[base] = seen.get(base, 0) + 1
                    wall.key = base if seen[base] == 1 else f"{base}:{seen[base]}"
                    wall.owner = owner
                    self.walls.append(wall)
        self._garage_walls()

    def _garage_walls(self) -> None:
        """Interior walls between a garage box and the house beside it (storey 0): the parts
        of each side of the garage that run along the house."""
        house = [b.poly for b in self.boxes if b.on(0) and not b.garage]
        if not house:
            return
        boundary = unary_union(house).boundary
        for g in self.boxes:
            if not g.garage:
                continue
            n = 0
            for side in ("south", "east", "north", "west"):
                shared = _clean(_edge(g.rect, side).intersection(boundary))
                parts = (
                    [shared]
                    if isinstance(shared, LineString)
                    else [ln for ln in getattr(shared, "geoms", []) if isinstance(ln, LineString)]
                )
                for ln in sorted(parts, key=lambda ln: ln.bounds):
                    if ln.length < 0.3:
                        continue
                    (ax, ay), (bx, by) = ln.coords[0], ln.coords[-1]
                    start, end = sorted([(_r(ax), _r(ay)), (_r(bx), _r(by))])
                    n += 1
                    key = f"wall:shell:L0:{g.key}:house" + (f":{n}" if n > 1 else "")
                    self.walls.append(_Wall(key, 0, start, end, None, g))

    # --- 3/4. slabs and roofs ---------------------------------------------------------------

    def plan_roofs(self) -> None:
        for s, outline in enumerate(self.outlines):
            above = self.outline(s + 1)
            exposed = _clean(outline.difference(above)) if above is not None else outline
            for b in self.boxes:
                if not b.on(s):
                    continue
                part = _clean(exposed.intersection(b.poly))
                rects = [r for r in _rectangles(part) if (r[2] - r[0]) * (r[3] - r[1]) > 0.05]
                for n, rect in enumerate(rects):
                    key = f"roof:shell:{b.key}" + (f":L{s}" if s != b.hi - 1 else "")
                    key += f":{n + 1}" if len(rects) > 1 else ""
                    self.roofs.append(_RoofPiece(key, b, s, rect))
        for piece in self.roofs:
            outline = self.outlines[piece.storey]
            above = self.outline(piece.storey + 1)
            for side in ("south", "north", "west", "east"):
                line = _edge(piece.rect, side)
                if _on_boundary(line, outline) > 0.05:
                    piece.sides[side] = "wall"
                elif _on_boundary(line, above) >= 0.5 * line.length:
                    piece.sides[side] = "abut"
                else:
                    piece.sides[side] = "join"
        # Which wall carries what: the slab above where a storey continues over it, else the
        # roof piece of its box.
        for w in self.walls:
            if not w.exterior:
                continue
            probe = w.inward(w.length / 2)
            if self.covered_above(w.storey, probe):
                w.carries = f"slab:L{w.storey + 1}"
                continue
            carrier = next(
                (
                    p
                    for p in self.roofs
                    if p.storey == w.storey
                    and box(*p.rect).buffer(1e-4).contains(ShapelyPoint(probe))
                ),
                None,
            )
            w.carries = carrier.key if carrier is not None else None

    def slabs(self, levels: list[Level]) -> list[Element]:
        out: list[Element] = []
        for s, outline in enumerate(self.outlines):
            outer = _clean(outline.buffer(self.half, join_style="mitre"))
            ring = _ring(outer)  # type: ignore[arg-type]
            ox, oy = min(p[0] for p in ring), min(p[1] for p in ring)
            holes = []
            if s in self.voids:
                holes.append(self._hole(s))
            hole_rel = [[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in h] for h in holes]
            key, name = (
                ("slab:ground", "Ground slab") if s == 0 else (f"slab:L{s}", f"Floor {s + 1} slab")
            )
            out.append(
                Slab(
                    id=self.ids(key),
                    name=name,
                    layer=Layer.STRUCTURE,
                    level_id=levels[s].id,
                    position=Vec3(x=ox, y=oy, z=0),
                    rotation=Rotation(),
                    material_id="concrete",
                    relationships=[],
                    origin=Origin.GENERATED,
                    semantic_key=key,
                    dimensions=SlabDimensions(
                        thickness=self.cfg.ground_slab_thickness
                        if s == 0
                        else self.cfg.floor_slab_thickness,
                        area=ShapelyPolygon(ring, holes).area,
                    ),
                    properties=SlabProperties(
                        slab_kind=SlabKind.GROUND if s == 0 else SlabKind.FLOOR,
                        outline=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in ring],
                        holes=hole_rel,
                    ),
                )
            )
        return out

    def _hole(self, storey: int) -> list[Point]:
        """The slab opening of a stair void: the void region shrunk to the wall's inner face."""
        x0, y0, x1, y1 = self.voids[storey]
        outline = self.outlines[storey]
        h = self.half
        sides = {
            "west": _on_boundary(LineString([(x0, y0), (x0, y1)]), outline) > 0.05,
            "east": _on_boundary(LineString([(x1, y0), (x1, y1)]), outline) > 0.05,
            "south": _on_boundary(LineString([(x0, y0), (x1, y0)]), outline) > 0.05,
            "north": _on_boundary(LineString([(x0, y1), (x1, y1)]), outline) > 0.05,
        }
        x0 += h if sides["west"] else 0.0
        x1 -= h if sides["east"] else 0.0
        y0 += h if sides["south"] else 0.0
        y1 -= h if sides["north"] else 0.0
        return [(_r(x0), _r(y0)), (_r(x1), _r(y0)), (_r(x1), _r(y1)), (_r(x0), _r(y1))]

    def roof_elements(self, levels: list[Level]) -> list[Element]:
        built: list[tuple[_RoofPiece, Roof]] = []
        for piece in self.roofs:
            built.append((piece, self._roof(piece, levels)))
        return self._merge_flat(built)

    def _material(self, roof: ShellRoof, roof_type: RoofType) -> str:
        cfg, style = self.cfg, self.spec.style.roof
        if roof_type == RoofType.FLAT:
            return cfg.roof_materials[roof_type]
        if roof.covering is not None:
            return cfg.roof_coverings[roof.covering]
        if style.covering is not None:
            return cfg.roof_coverings[style.covering]
        return cfg.roof_materials[roof_type]

    def _roof(self, piece: _RoofPiece, levels: list[Level]) -> Roof:
        cfg = self.cfg
        b = piece.box
        req = b.roof
        what = f"The {req.type.value} roof of {b.key}"
        x0, y0, x1, y1 = piece.rect
        abut: list[Compass] = sorted(s for s, kind in piece.sides.items() if kind == "abut")
        roof_type = req.type
        # The span the slopes cover: across a requested ridge (a shallow gabled bay is narrow
        # along its ridge but wide across it), else the shorter side.
        span = min(x1 - x0, y1 - y0)
        if roof_type == RoofType.GABLE and req.ridge is not None:
            span = (y1 - y0) if req.ridge == "along_street" else (x1 - x0)
        elif roof_type == RoofType.SHED and req.high_side is not None:
            span = (y1 - y0) if req.high_side in (FacadeSide.FRONT, FacadeSide.REAR) else (x1 - x0)
        leans_on = [s for s, kind in piece.sides.items() if kind in ("join", "abut")]
        if roof_type in (RoofType.GABLE, RoofType.HIP) and span < cfg.shell_min_pitched_span:
            if leans_on:
                # A shallow bay or strip against the house: a lean-to rising toward it.
                self._skip(
                    b.path + "/roof",
                    f"{what} is built as a lean-to: {span:.1f} m is too narrow for slopes on "
                    "both sides",
                )
                roof_type = RoofType.SHED
                span = min(x1 - x0, y1 - y0)
            else:
                self._skip(
                    b.path + "/roof",
                    f"{what} is built flat over a {span:.1f} m strip (too narrow for a pitched "
                    "roof)",
                )
                roof_type = RoofType.FLAT
        if roof_type == RoofType.SHED and span < cfg.shell_min_shed_span:
            self._skip(
                b.path + "/roof",
                f"{what} is built flat over a {span:.1f} m strip (too narrow for a pitched roof)",
            )
            roof_type = RoofType.FLAT
        axes = {"x" if s in ("west", "east") else "y" for s in abut}
        if roof_type != RoofType.FLAT and len(axes) > 1:
            self._skip(
                b.path + "/roof",
                f"{what} is built flat: the volume stands against the house on two sides",
            )
            roof_type = RoofType.FLAT

        t = cfg.roof_thickness
        material = self._material(req, roof_type)
        if roof_type == RoofType.FLAT:
            return self._flat_roof(piece, levels)
        shed = roof_type == RoofType.SHED
        style = self.spec.style.roof
        default_pitch = cfg.shed_pitch_deg if shed else cfg.roof_pitch_deg
        style_pitch = style.pitch_deg if style.type == roof_type else None
        pitch = req.pitch_deg or style_pitch or default_pitch
        over = (
            req.overhang_m
            if req.overhang_m is not None
            else (style.overhang_m or cfg.roof_overhang)
        )
        wanted: Literal["x", "y"] | None = (
            None if req.ridge is None else ("x" if req.ridge == "along_street" else "y")
        )
        high: Literal["N", "S", "E", "W"] | None = None
        gable_end: Literal["N", "S", "E", "W"] | None = None
        if abut:
            across: Literal["x", "y"] = "x" if axes.pop() == "x" else "y"
            along: Literal["x", "y"] = "y" if across == "x" else "x"
            ridge: Literal["x", "y"] = along if shed else across
            if wanted is not None and wanted != ridge:
                self._skip(
                    b.path + "/roof/ridge",
                    f"{what} keeps its ridge "
                    f"{'along' if ridge == 'x' else 'across'} the street: it stands "
                    "against the house wall",
                )
            if roof_type == RoofType.HIP:
                # Hipped on its free sides, a gable end against the wall (a hipped garage).
                gable_end = _LETTER[abut[0]]
            if shed:
                high = _LETTER[abut[0]]
                if req.high_side is not None and _LETTER[COMPASS_OF[req.high_side]] != high:
                    self._skip(
                        b.path + "/roof/high_side",
                        f"{what} rises toward the house wall it stands against (a lean-to)",
                    )
        else:
            ridge = wanted or ("x" if x1 - x0 >= y1 - y0 else "y")
            if shed:
                high = self._shed_high(piece, req, ridge, what)
                if high is None:
                    self._skip(
                        b.path + "/roof",
                        f"{what} is built flat: no side of it can carry its low eaves",
                    )
                    return self._flat_roof(piece, levels)
                ridge = "x" if high in ("N", "S") else "y"
            elif roof_type == RoofType.GABLE and not self._eaves_on_wall(piece, ridge):
                other: Literal["x", "y"] = "y" if ridge == "x" else "x"
                if not self._eaves_on_wall(piece, other):
                    self._skip(
                        b.path + "/roof",
                        f"{what} is built flat: neither pair of its eaves stands on a wall",
                    )
                    return self._flat_roof(piece, levels)
                if wanted is not None:
                    self._skip(
                        b.path + "/roof/ridge",
                        f"{what} turns its ridge: its eaves must stand on a wall",
                    )
                ridge = other
        eaves = self._eave_sides(roof_type, ridge, high, gable_end)
        if not any(piece.sides[e] == "wall" for e in eaves):
            self._skip(
                b.path + "/roof", f"{what} is built flat: none of its eaves stands on a wall"
            )
            return self._flat_roof(piece, levels)
        joins = self._join_extensions(piece, eaves, over)
        outline = self._outline(piece, {"wall": self.half + over, "abut": 0.0}, joins)
        eave_z = _r(self.wall_h - over * math.tan(math.radians(pitch)) + t)
        return self._roof_element(
            piece,
            levels,
            outline,
            eave_z,
            roof_type,
            float(pitch),
            over,
            ridge,
            0.0,
            high,
            material,
            t,
            gable_end=gable_end,
        )

    def _flat_roof(self, piece: _RoofPiece, levels: list[Level]) -> Roof:
        cfg, b = self.cfg, piece.box
        over = (b.roof.overhang_m or 0.0) if b.roof.type == RoofType.FLAT else 0.0
        edge = over > 0
        parapet = 0.0 if edge else cfg.parapet_height * (0.7 if b.garage else 1.0)
        thickness = cfg.fascia_depth if edge else cfg.roof_thickness
        outline = self._outline(piece, {"wall": self.half + over, "abut": 0.0, "join": 0.0})
        return self._roof_element(
            piece,
            levels,
            outline,
            _r(self.wall_h + thickness),
            RoofType.FLAT,
            0.0,
            over,
            "x",
            parapet,
            None,
            self._material(b.roof, RoofType.FLAT),
            thickness,
        )

    def _shed_high(
        self, piece: _RoofPiece, req: ShellRoof, ridge: Literal["x", "y"], what: str
    ) -> Literal["N", "S", "E", "W"] | None:
        """The side a shed rises toward: its low eaves must lie over a wall (that is where the
        roof bears). The requested side, else toward the roof beside it (a lean-to), else the
        engine's default (the garden, or the right), else any side whose opposite is a wall."""

        def low_on_wall(side: Compass) -> bool:
            return piece.sides[_OPPOSITE[side]] == "wall"

        if req.high_side is not None:
            side = COMPASS_OF[req.high_side]
            if low_on_wall(side):
                return _LETTER[side]
            self._skip(
                piece.box.path + "/roof/high_side",
                f"{what} cannot rise to the {req.high_side.value}: its low eaves would not be "
                "over a wall",
            )
        joins = sorted((s for s, k in piece.sides.items() if k == "join"), key=_order)
        default: Compass = "north" if ridge == "x" else "east"
        for side in [*joins, default, "north", "east", "south", "west"]:
            if low_on_wall(side):
                return _LETTER[side]
        return None

    def _eaves_on_wall(self, piece: _RoofPiece, ridge: Literal["x", "y"]) -> bool:
        return any(piece.sides[e] == "wall" for e in self._eave_sides(RoofType.GABLE, ridge))

    @staticmethod
    def _eave_sides(
        roof_type: RoofType,
        ridge: Literal["x", "y"],
        high: Literal["N", "S", "E", "W"] | None = None,
        gable_end: Literal["N", "S", "E", "W"] | None = None,
    ) -> list[Compass]:
        """Sides whose edge is an eave (the roof's lowest edge): a gable's two sides along the
        ridge, a shed's low side, a hip's sides but its gable end."""
        letters = {v: k for k, v in _LETTER.items()}
        if roof_type == RoofType.SHED and high is not None:
            return [_OPPOSITE[letters[high]]]
        if roof_type == RoofType.HIP:
            sides: list[Compass] = ["south", "north", "west", "east"]
            return [s for s in sides if gable_end is None or s != letters[gable_end]]
        return ["south", "north"] if ridge == "x" else ["west", "east"]

    def _join_extensions(
        self, piece: _RoofPiece, eaves: list[Compass], over: float
    ) -> dict[Compass, float]:
        """How far a pitched roof runs past a join line into the roof beside it. An eave keeps
        its overhang (the eaves set the roof's height); against a flat roof it stops at the line;
        otherwise the smaller roof runs in until its ridge end is under the larger one's slope
        (half its span plus the overhang, at most half the neighbour's depth) and the larger one
        keeps its overhang."""
        out: dict[Compass, float] = {}
        x0, y0, x1, y1 = piece.rect
        area = (x1 - x0) * (y1 - y0)
        for side, kind in piece.sides.items():
            if kind != "join":
                continue
            line = _edge(piece.rect, side)
            nbrs = [
                p
                for p in self.roofs
                if p is not piece
                and p.storey == piece.storey
                and float(line.intersection(box(*p.rect).boundary).length) > 0.05
            ]
            if not nbrs:
                out[side] = over
                continue
            n = max(
                nbrs,
                key=lambda p: ((p.rect[2] - p.rect[0]) * (p.rect[3] - p.rect[1]), -p.box.index),
            )
            if side in eaves:
                out[side] = over
                continue
            if n.box.roof.type == RoofType.FLAT:
                out[side] = 0.0
                continue
            n_area = (n.rect[2] - n.rect[0]) * (n.rect[3] - n.rect[1])
            smaller = (area, -piece.box.index) < (n_area, -n.box.index)
            if not smaller:
                out[side] = over
                continue
            depth = (
                (n.rect[3] - n.rect[1]) if side in ("south", "north") else (n.rect[2] - n.rect[0])
            )
            span = (x1 - x0) if side in ("south", "north") else (y1 - y0)
            out[side] = _r(min(depth / 2, span / 2 + over))
        return out

    def _outline(
        self,
        piece: _RoofPiece,
        offsets: Mapping[str, float],
        joins: Mapping[Compass, float] | None = None,
    ) -> list[Point]:
        x0, y0, x1, y1 = piece.rect

        def off(side: Compass) -> float:
            kind = piece.sides[side]
            if kind == "join" and joins is not None:
                return joins.get(side, 0.0)
            return offsets.get(kind, 0.0)

        w, e = x0 - off("west"), x1 + off("east")
        s, n = y0 - off("south"), y1 + off("north")
        return [(_r(w), _r(s)), (_r(e), _r(s)), (_r(e), _r(n)), (_r(w), _r(n))]

    def _roof_element(
        self,
        piece: _RoofPiece,
        levels: list[Level],
        outline: list[Point],
        z: float,
        roof_type: RoofType,
        pitch: float,
        overhang: float,
        ridge: Literal["x", "y"],
        parapet: float,
        high: Literal["N", "S", "E", "W"] | None,
        material: str,
        thickness: float,
        *,
        gable_end: Literal["N", "S", "E", "W"] | None = None,
    ) -> Roof:
        ox, oy = min(p[0] for p in outline), min(p[1] for p in outline)
        return Roof(
            id=self.ids(piece.key),
            name=f"Roof {piece.box.key}"
            if piece.storey == piece.box.hi - 1
            else f"Roof {piece.box.key} (floor {piece.storey + 1})",
            layer=Layer.ARCHITECTURE,
            level_id=levels[piece.storey].id,
            position=Vec3(x=ox, y=oy, z=z),
            rotation=Rotation(),
            material_id=material,
            relationships=[],
            origin=Origin.GENERATED,
            semantic_key=piece.key,
            dimensions=RoofDimensions(thickness=thickness, overhang=_r(overhang)),
            properties=RoofProperties(
                roof_type=roof_type,
                outline=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in outline],
                pitch_deg=pitch,
                ridge_axis=ridge,
                parapet_height=_r(parapet),
                high_side=high,
                fascia_material_id=None,
                gable_end=gable_end,
            ),
        )

    def _merge_flat(self, built: list[tuple[_RoofPiece, Roof]]) -> list[Element]:
        """Flat roofs of one storey and one make that touch become one roof (no parapet
        between them); the merged roof keeps the first piece's key."""
        out: list[Element] = []
        used: set[str] = set()
        for i, (piece, roof) in enumerate(built):
            if piece.key in used:
                continue
            used.add(piece.key)
            if roof.properties.roof_type != RoofType.FLAT:
                out.append(roof)
                continue
            group = [(piece, roof)]
            shape = _abs_poly(roof)
            grown = True
            while grown:
                grown = False
                for other, o_roof in built[i + 1 :]:
                    if other.key in used or not _same_flat(roof, o_roof):
                        continue
                    if other.storey != piece.storey:
                        continue
                    o_shape = _abs_poly(o_roof)
                    if (
                        shape.buffer(1e-4).intersection(o_shape).area < 1e-3
                        and float(
                            shape.boundary.intersection(o_shape.boundary.buffer(0.005)).length
                        )
                        < 0.05
                    ):
                        continue
                    candidate = _clean(unary_union([shape, o_shape]))
                    if not isinstance(candidate, ShapelyPolygon) or candidate.interiors:
                        continue
                    shape = candidate
                    group.append((other, o_roof))
                    used.add(other.key)
                    grown = True
            if len(group) == 1:
                out.append(roof)
                continue
            ring = _ring(shape)
            ox, oy = min(p[0] for p in ring), min(p[1] for p in ring)
            for other, _ in group[1:]:
                self.alias[other.key] = piece.key
            out.append(
                roof.model_copy(
                    update={
                        "position": roof.position.model_copy(update={"x": ox, "y": oy}),
                        "properties": roof.properties.model_copy(
                            update={"outline": [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in ring]}
                        ),
                    }
                )
            )
        return out

    # --- 5. roof bands ----------------------------------------------------------------------

    def bands(self, levels: list[Level]) -> list[Element]:
        out: list[Element] = []
        for i, band in enumerate(self.shell.bands):
            out += self._band(i, band, levels)
        return out

    def _band(self, i: int, band: RoofBand, levels: list[Level]) -> list[Element]:
        path = f"/shell/bands/{i}"
        b = next(x for x in self.boxes if x.key == band.volume)
        s = band.storey
        if not b.on(s) or s + 1 >= self.storeys:
            self._skip(
                path,
                f"The roof band on {b.key} was not built: it runs at the top of "
                f"storey {s + 1}, and {b.key} has no storey above it there",
            )
            return []
        sides = [COMPASS_OF[f] for f in band.facades] or ["south", "east", "north", "west"]
        cfg = self.cfg
        pitch = band.pitch_deg or cfg.band_pitch_deg
        depth = band.depth_m
        material = (
            cfg.roof_coverings[band.covering]
            if band.covering is not None
            else cfg.roof_coverings[self.spec.style.roof.covering]
            if self.spec.style.roof.covering is not None
            else cfg.roof_materials[RoofType.GABLE]
        )
        top = _r(self.f2f + cfg.band_rise)
        z = _r(top - depth * math.tan(math.radians(pitch)))
        out: list[Element] = []
        built_sides: set[Compass] = set()
        for side in sorted(sides, key=lambda c: _STREET_ORDER[c]):
            runs = self._band_runs(b, s, side, depth)
            if not runs:
                continue
            built_sides.add(side)
            for n, (lo, hi, line) in enumerate(runs):
                h = self.half
                nx, ny = _NORMAL[side]
                if side in ("south", "north"):
                    ya = line + ny * h
                    yb = line + ny * (h + depth)
                    rect = (lo, min(ya, yb), hi, max(ya, yb))
                else:
                    xa = line + nx * h
                    xb = line + nx * (h + depth)
                    rect = (min(xa, xb), lo, max(xa, xb), hi)
                key = f"roof:band:{b.key}:L{s}:{side}" + (f":{n + 1}" if n else "")
                ox, oy = rect[0], rect[1]
                pts = [
                    (rect[0], rect[1]),
                    (rect[2], rect[1]),
                    (rect[2], rect[3]),
                    (rect[0], rect[3]),
                ]
                high = _LETTER[_OPPOSITE[side]]  # the band rises toward its wall
                out.append(
                    Roof(
                        id=self.ids(key),
                        name=f"Roof band {b.key} {FACADE_OF[side].value}",
                        layer=Layer.ARCHITECTURE,
                        level_id=levels[s].id,
                        position=Vec3(x=_r(ox), y=_r(oy), z=z),
                        rotation=Rotation(),
                        material_id=material,
                        relationships=[],
                        origin=Origin.GENERATED,
                        semantic_key=key,
                        dimensions=RoofDimensions(thickness=cfg.roof_thickness, overhang=0.0),
                        properties=RoofProperties(
                            roof_type=RoofType.SHED,
                            outline=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in pts],
                            pitch_deg=float(pitch),
                            ridge_axis="x" if side in ("south", "north") else "y",
                            parapet_height=0.0,
                            high_side=high,
                            role="band",
                        ),
                    )
                )
        missing = [FACADE_OF[c].value for c in sides if c not in built_sides]
        if missing and band.facades:
            self._skip(
                path,
                f"The roof band on {b.key} was not built on the "
                f"{', '.join(missing)} facade: the storey above does not continue that "
                "wall",
            )
        if not out:
            self._skip(
                path,
                f"The roof band on {b.key} was not built: no wall of storey "
                f"{s + 1} has the storey above continuing it",
            )
        else:
            self.notes.append(
                f"A roof band {depth:.1f} m deep runs along {b.key} at the top of storey {s + 1} "
                f"({', '.join(FACADE_OF[c].value for c in sorted(built_sides, key=_order))})."
            )
        return out

    def _band_runs(
        self, b: _Box, s: int, side: Compass, depth: float
    ) -> list[tuple[float, float, float]]:
        """Contiguous stretches (lo, hi along the facade, the wall line) of `b`'s storey-`s`
        walls on `side` that carry the slab of a storey continuing the facade above."""
        above = self.outline(s + 1)
        pieces = [
            w
            for w in self.walls
            if w.storey == s
            and w.owner is b
            and w.side == side
            and w.carries == f"slab:L{s + 1}"
            and above is not None
            and _on_boundary(LineString([w.start, w.end]), above) >= w.length - 0.01
        ]
        horizontal = side in ("south", "north")
        spans = sorted(
            (min(w.start[0], w.end[0]), max(w.start[0], w.end[0]), w.start[1])
            if horizontal
            else (min(w.start[1], w.end[1]), max(w.start[1], w.end[1]), w.start[0])
            for w in pieces
        )
        runs: list[tuple[float, float, float]] = []
        for lo, hi, line in spans:
            if runs and abs(runs[-1][2] - line) < 1e-6 and abs(runs[-1][1] - lo) < 1e-6:
                runs[-1] = (runs[-1][0], hi, line)
            else:
                runs.append((lo, hi, line))
        outline = self.outlines[s]
        out = []
        for lo, hi, line in runs:
            first = _r(self._run_end(outline, side, line, lo, -1.0, depth))
            last = _r(self._run_end(outline, side, line, hi, 1.0, depth))
            if min(last, hi) - max(first, lo) < self.cfg.band_min_run:
                continue  # a stub between corners: no band
            out.append((first, last, line))
        return out

    def _run_end(
        self,
        outline: ShapelyPolygon,
        side: Compass,
        line: float,
        at: float,
        outward: float,
        depth: float,
    ) -> float:
        """Where a band ends: past a convex corner out to the outer face of the wall round it
        (street and garden bands also by their depth, so that they close the corner over the
        side bands), at a concave corner back to the outer face of the wall that comes out
        there, else at the run's end."""
        nx, ny = _NORMAL[side]
        horizontal = side in ("south", "north")

        def probe(along: float, out: float) -> ShapelyPoint:
            x, y = (at + along, line) if horizontal else (line, at + along)
            return ShapelyPoint(x + nx * out, y + ny * out)

        if not outline.contains(probe(outward * 0.01, -0.01)):  # convex corner
            return at + outward * (self.half + (depth if horizontal else 0.0))
        if outline.contains(probe(outward * 0.01, 0.01)):  # concave corner
            return at - outward * self.half
        return at

    # --- cross gables and chimneys (1.6.0) -------------------------------------------------

    def _facade_span(
        self, b: _Box, side: Compass, center: float, width: float
    ) -> tuple[float, float, float] | None:
        """(a, b, line) of a stretch `width` wide centred at `center` along `side` of `b` as
        seen from outside (0 = its left end), kept 0.3 m from the box's corners; None if it
        does not fit."""
        x0, y0, x1, y1 = b.rect
        g = self.cfg.shell_grid
        if side == "south":
            lo, hi, line, pos = x0, x1, y0, x0 + center * (x1 - x0)
        elif side == "north":
            lo, hi, line, pos = x0, x1, y1, x1 - center * (x1 - x0)
        elif side == "west":
            lo, hi, line, pos = y0, y1, x0, y1 - center * (y1 - y0)
        else:
            lo, hi, line, pos = y0, y1, x1, y0 + center * (y1 - y0)
        a = max(lo + 0.3, _snap(pos - width / 2, g))
        e = min(hi - 0.3, _snap(pos + width / 2, g))
        if e - a < min(width, 1.5) - 1e-6:
            return None
        return (_r(a), _r(e), line)

    def _gable_spans(self) -> list["_GableSpan"]:
        out: list[_GableSpan] = []
        for i, gable in enumerate(self.shell.gables):
            path = f"/shell/gables/{i}"
            b = next(x for x in self.boxes if x.key == gable.volume)
            if b.roof.type not in (RoofType.GABLE, RoofType.HIP):
                self._skip(
                    path,
                    f"The cross gable on {b.key} was not built: its roof is "
                    f"{b.roof.type.value} (a cross gable meets a gable or hip roof)",
                )
                continue
            side = COMPASS_OF[gable.facade]
            span = self._facade_span(b, side, gable.center, gable.width_m)
            if span is None:
                self._skip(
                    path,
                    f"The cross gable on {b.key} was not built: it does not fit "
                    f"its {gable.facade.value} facade",
                )
                continue
            a, e, line = span
            if any(o.box is b and o.side == side and o.a < e and a < o.b for o in out):
                self._skip(
                    path, f"The cross gable on {b.key} was not built: it overlaps another one"
                )
                continue
            n = sum(1 for o in out if o.box is b and o.side == side) + 1
            key = f"roof:gable:{b.key}:{side}" + (f":{n}" if n > 1 else "")
            out.append(_GableSpan(i, gable, b, side, line, a, e, key))
        return out

    def gable_elements(self, levels: list[Level], roofs: list[Element]) -> list[Element]:
        """Each cross gable: the facade walls under it carry its roof instead of the main one;
        a gable roof with the main roof's eaves and overhang, its ridge running back from the
        facade into the main roof until it is under the main slope."""
        out: list[Element] = []
        by_key = {r.semantic_key: r for r in roofs if isinstance(r, Roof)}
        for g in self.gable_spans:
            path = f"/shell/gables/{g.index}"
            s = g.box.hi - 1
            under = [
                w
                for w in self.walls
                if w.storey == s
                and w.owner is g.box
                and w.side == g.side
                and _along(w, g.side) >= g.a - 1e-6
                and _along_end(w, g.side) <= g.b + 1e-6
            ]
            main_key = {self.alias.get(w.carries or "", w.carries or "") for w in under}
            main = by_key.get(next(iter(main_key))) if len(main_key) == 1 else None
            if not under or main is None or main.properties.roof_type == RoofType.FLAT:
                self._skip(
                    path,
                    f"The cross gable on {g.box.key} was not built: the "
                    f"{FACADE_OF[g.side].value} wall under it does not carry a pitched roof",
                )
                continue
            across = "x" if g.side in ("west", "east") else "y"  # the gable's ridge axis
            if main.properties.roof_type == RoofType.GABLE and main.properties.ridge_axis == across:
                self._skip(
                    path,
                    f"The cross gable on {g.box.key} was not built: that facade is "
                    "already a gable end of its roof",
                )
                continue
            over = main.dimensions.overhang
            pm = main.properties.pitch_deg
            pg = g.gable.pitch_deg or pm
            mo = _abs_poly(main).bounds
            depth_main = (mo[3] - mo[1]) if across == "y" else (mo[2] - mo[0])
            width = g.b - g.a
            reach = (width / 2 + over) * math.tan(math.radians(pg)) / math.tan(
                math.radians(pm)
            ) + 0.5
            reach = min(reach, depth_main / 2)
            nx, ny = _NORMAL[g.side]
            outer = g.line + (nx + ny) * (self.half + over)  # the gable's eave line outside
            inner = outer - (nx + ny) * reach
            lo_n, hi_n = sorted((outer, inner))
            if across == "y":
                rect = (g.a - over, lo_n, g.b + over, hi_n)
            else:
                rect = (lo_n, g.a - over, hi_n, g.b + over)
            t = self.cfg.roof_thickness
            pts = [(rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])]
            ox, oy = rect[0], rect[1]
            skin = self.cfg.facade_zone_finishes[g.gable.skin] if g.gable.skin is not None else None
            out.append(
                Roof(
                    id=self.ids(g.key),
                    name=f"Cross gable {g.box.key} {FACADE_OF[g.side].value}",
                    layer=Layer.ARCHITECTURE,
                    level_id=levels[s].id,
                    position=Vec3(
                        x=_r(ox),
                        y=_r(oy),
                        z=_r(self.wall_h - over * math.tan(math.radians(pg)) + t),
                    ),
                    rotation=Rotation(),
                    material_id=main.material_id,
                    relationships=[],
                    origin=Origin.GENERATED,
                    semantic_key=g.key,
                    dimensions=RoofDimensions(thickness=t, overhang=_r(over)),
                    properties=RoofProperties(
                        roof_type=RoofType.GABLE,
                        outline=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in pts],
                        pitch_deg=float(pg),
                        ridge_axis=across,
                        parapet_height=0.0,
                        gable_material_id=skin,
                    ),
                )
            )
            for w in under:
                w.carries = g.key
            self.notes.append(
                f"A cross gable {width:.1f} m wide rises from the {FACADE_OF[g.side].value} "
                f"facade of {g.box.key}."
            )
        return out

    def reserve_chimneys(self) -> None:
        """Before doors and windows: each chimney's stretch of the facade is kept free on every
        storey of its volume."""
        for i, c in enumerate(self.shell.chimneys):
            path = f"/shell/chimneys/{i}"
            b = next(x for x in self.boxes if x.key == c.volume)
            side = COMPASS_OF[c.facade]
            span = self._facade_span(b, side, c.center, 1.0)
            if span is None:
                self._skip(
                    path,
                    f"The chimney on {b.key} was not built: it does not fit its "
                    f"{c.facade.value} facade",
                )
                continue
            a, e, line = span
            nx, ny = _NORMAL[side]
            depth = 0.6
            mid = (a + e) / 2
            cx, cy = (mid, line) if side in ("south", "north") else (line, mid)
            cx, cy = cx + nx * (self.half + depth / 2), cy + ny * (self.half + depth / 2)
            body = (
                box(cx - 0.5, cy - 0.3, cx + 0.5, cy + 0.3)
                if side in ("south", "north")
                else box(cx - 0.3, cy - 0.5, cx + 0.3, cy + 0.5)
            )
            if any(o.poly.intersection(body).area > 1e-6 for o in self.boxes if o.lo == 0):
                self._skip(
                    path, f"The chimney on {b.key} was not built: another volume stands there"
                )
                continue
            walls = [w for w in self.walls if w.owner is b and w.side == side]
            for w in walls:
                lo, hi = _along(w, side), _along_end(w, side)
                if hi < a or lo > e:
                    continue
                p0, p1 = sorted((_param(w, a), _param(w, e)))
                w.occupied.append((_r(max(0.0, p0 - 0.1)), _r(min(w.length, p1 + 0.1))))
            self.chimney_spots.append(_Spot(i, c, b, side, (cx, cy)))

    def chimney_elements(self, levels: list[Level], roofs: list[Element]) -> list[Element]:
        tops = [
            r.position.z
            + math.tan(math.radians(r.properties.pitch_deg))
            * min(
                _abs_poly(r).bounds[2] - _abs_poly(r).bounds[0],
                _abs_poly(r).bounds[3] - _abs_poly(r).bounds[1],
            )
            / 2
            + r.properties.parapet_height
            + next(lv.elevation for lv in levels if lv.id == r.level_id)
            for r in roofs
            if isinstance(r, Roof) and r.properties.role is None
        ]
        ridge = max(tops) if tops else self.f2f * self.storeys
        out: list[Element] = []
        for spot in self.chimney_spots:
            yaw = {"south": 0.0, "east": math.pi / 2, "north": math.pi, "west": -math.pi / 2}[
                spot.side
            ]
            key = f"chimney:shell:{spot.box.key}:{spot.side}"
            skin = spot.chimney.skin
            out.append(
                Chimney(
                    id=self.ids(key),
                    name=f"Chimney {spot.box.key}",
                    layer=Layer.ARCHITECTURE,
                    level_id=levels[0].id,
                    position=Vec3(x=_r(spot.at[0]), y=_r(spot.at[1]), z=0),
                    rotation=Rotation(z=yaw),
                    material_id=self.cfg.facade_zone_finishes[skin]
                    if skin is not None
                    else "cladding_stone",
                    relationships=[],
                    origin=Origin.GENERATED,
                    semantic_key=key,
                    dimensions=ChimneyDimensions(width=1.0, depth=0.6, height=_r(ridge + 0.6)),
                    properties=ChimneyProperties(),
                )
            )
        return out

    # --- 6. openings ------------------------------------------------------------------------

    def junctions(self) -> None:
        for w in self.walls:
            thickness = (
                self.cfg.exterior_wall_thickness if w.exterior else self.cfg.interior_wall_thickness
            )
            w.junctions = junction_zones(
                (w.start, w.end),
                (-thickness / 2, thickness / 2),
                [
                    (
                        (o.start, o.end),
                        self.cfg.exterior_wall_thickness
                        if o.exterior
                        else self.cfg.interior_wall_thickness,
                    )
                    for o in self.walls
                    if o.storey == w.storey and o is not w
                ],
            )

    @property
    def margin(self) -> float:
        return max(self.cfg.window_margin, self.clearance)

    @property
    def clearance(self) -> float:
        rules = self.profile.openings
        return rules.min_clearance_m if rules is not None else 0.0

    def _place(self, w: _Wall, width: float, centre: float | None = None) -> float | None:
        gap = max(self.clearance, 0.15)
        fits = w.free(width, self.margin, gap)
        if not fits:
            return None
        want = (w.length - width) / 2 if centre is None else centre - width / 2
        best = min(
            (min(max(want, a), b - width) for a, b in fits), key=lambda v: (abs(v - want), v)
        )
        start = _r(best)
        w.occupied.append((start, start + width))
        return start

    def _listed_spot(self, o: ShellOpening) -> tuple[_Wall, float] | None:
        """The wall and the centre offset along it of a listed opening; None if its volume has
        no exterior wall on that facade and storey at that point."""
        b = next((x for x in self.boxes if x.key == o.volume), None)
        if b is None or not b.on(o.storey):
            return None
        side = COMPASS_OF[o.facade]
        x0, y0, x1, y1 = b.rect
        if side == "south":
            coord = x0 + o.center * (x1 - x0)
        elif side == "north":
            coord = x1 - o.center * (x1 - x0)
        elif side == "west":
            coord = y1 - o.center * (y1 - y0)
        else:
            coord = y0 + o.center * (y1 - y0)
        for w in self.walls:
            if (
                w.owner is b
                and w.side == side
                and w.storey == o.storey
                and _along(w, side) - 1e-6 <= coord <= _along_end(w, side) + 1e-6
            ):
                return w, _param(w, coord)
        return None

    def _listed(self, w: _Wall) -> bool:
        """True when the picture lists openings on this wall's volume, facade and storey."""
        return any(
            w.owner is not None
            and o.kind != "entrance"
            and o.volume == w.owner.key
            and COMPASS_OF[o.facade] == w.side
            and o.storey == w.storey
            for o in self.shell.openings
        )

    def listed_windows(self) -> None:
        """S4: the windows and glass doors the picture shows, where it shows them."""
        cfg = self.cfg
        preset = cfg.window_presets[self.spec.style.window_style]
        guard = self.profile.windows.guard_required_below_sill_m
        for i, o in enumerate(self.shell.openings):
            if o.kind == "entrance":
                continue
            path = f"/shell/openings/{i}"
            spot = self._listed_spot(o)
            if spot is None:
                self._skip(
                    path,
                    f"The {o.kind.replace('_', ' ')} on {o.volume} was not built: "
                    f"no wall of storey {o.storey + 1} on its {o.facade.value} facade there",
                )
                continue
            w, centre = spot
            upper = w.storey > 0
            if o.kind == "glass_door":
                sill = 0.0
                height = o.height_m or (self.wall_h - cfg.glazing_head_margin)
            else:
                sill = o.sill_m if o.sill_m is not None else preset.sill
                height = o.height_m or preset.height
            height = min(height, self.wall_h - sill - cfg.glazing_head_margin)
            width = max(o.width_m, self.profile.windows.min_width_m)
            if height < self.profile.windows.min_height_m:
                self._skip(
                    path,
                    f"The window on {o.volume} was not built: no height left "
                    "under the storey's head",
                )
                continue
            offset = self._place(w, width, centre)
            if offset is None:
                self._skip(
                    path,
                    f"The window on {o.volume} was not built: its place on the "
                    f"{o.facade.value} facade is taken or too close to a corner",
                )
                continue
            low = upper and sill < guard
            tall = o.kind == "glass_door" or height >= self.wall_h - cfg.glazing_head_margin - 0.3
            self.openings.append(
                _Opening(
                    f"window:{w.key}:listed:{i}",
                    w,
                    offset,
                    _r(width),
                    _r(height),
                    _r(sill),
                    window_kind=WindowKind.PANORAMIC if tall else WindowKind.CASEMENT,
                    mullions=max(0, math.ceil(width / preset.mullion_spacing) - 1),
                    size_class=WindowStyle.PANORAMIC if tall else self.spec.style.window_style,
                    guard="glass" if low else None,
                )
            )

    def doors(self) -> None:
        sizes = door_sizes(self.cfg, self.profile)
        # The spec guarantees a house box on the ground (Shell validator); never a bare next().
        ground = [b for b in self.boxes if not b.garage and b.lo == 0]
        named = [b for b in self.boxes if b.key == self.shell.entrance]
        entrance_box = named[0] if named else ground[0]
        width, height = sizes["door.entrance"]
        placed = False
        shown = next((o for o in self.shell.openings if o.kind == "entrance"), None)
        spot = self._listed_spot(shown) if shown is not None and shown.storey == 0 else None
        if spot is not None:
            offset = self._place(spot[0], width, spot[1])
            if offset is not None:
                self.openings.append(
                    _Opening(
                        "door:front",
                        spot[0],
                        offset,
                        width,
                        height,
                        door=DoorKind.ENTRANCE,
                        material="wood_dark",
                    )
                )
                placed = True
        if shown is not None and not placed:
            self._skip(
                f"/shell/openings/{self.shell.openings.index(shown)}",
                "The entrance door was not built where the picture shows it; it was placed on "
                "the street side instead",
            )
        for w in [] if placed else self._street_walls(entrance_box):
            offset = self._place(w, width)
            if offset is not None:
                self.openings.append(
                    _Opening(
                        "door:front",
                        w,
                        offset,
                        width,
                        height,
                        door=DoorKind.ENTRANCE,
                        material="wood_dark",
                    )
                )
                placed = True
                break
        if not placed:
            raise ShellError(
                "LAYOUT_SHELL_INVALID",
                "The shell has no wall for the entrance door",
                [
                    _invalid(
                        entrance_box.path,
                        f"No ground-floor wall of {entrance_box.key} is long "
                        "enough for the entrance door",
                    )
                ],
            )
        per_car, g_height = sizes["door.garage"]
        cars_wanted = self.spec.features.garage.cars if self.spec.features.garage else None
        for g in self.boxes:
            if not g.garage:
                continue
            done = False
            for w in self._street_walls(g):
                room = w.length - 2 * self.margin
                cars = cars_wanted or max(1, min(3, int(room // per_car)))
                g_width = _r(per_car * cars)
                if g_width > room:
                    continue
                offset = self._place(w, g_width)
                if offset is not None:
                    self.openings.append(
                        _Opening(
                            f"door:garage:{g.key}",
                            w,
                            offset,
                            g_width,
                            min(g_height, self.wall_h - 0.2),
                            door=DoorKind.GARAGE,
                            swing=DoorSwing.SLIDING,
                            material="metal",
                        )
                    )
                    done = True
                    break
            if not done:
                self._skip(
                    g.path, f"The garage door of {g.key} was not built: no free wall is wide enough"
                )
        # A door from each garage into the house (until S3 plans the rooms behind it).
        d_width, d_height = sizes["door.interior"]
        for w in self.walls:
            if w.exterior or w.owner is None or not w.owner.garage:
                continue
            offset = self._place(w, d_width)
            if offset is not None:
                self.openings.append(
                    _Opening(
                        f"door:{w.key}",
                        w,
                        offset,
                        d_width,
                        d_height,
                        door=DoorKind.INTERIOR,
                        material="wood",
                    )
                )

    def _street_walls(self, b: _Box) -> list[_Wall]:
        """Ground-floor exterior walls of `b`, the street side first, then the longest."""
        return sorted(
            (w for w in self.walls if w.storey == 0 and w.owner is b and w.exterior),
            key=lambda w: (_STREET_ORDER[w.side or "north"], -w.length, w.key),
        )

    def _face(self, w: _Wall) -> ShellFace | None:
        found: ShellFace | None = None
        for f in self.shell.faces:
            if f.volume is not None and (w.owner is None or f.volume != w.owner.key):
                continue
            if f.facades and (w.side is None or FACADE_OF[w.side] not in f.facades):
                continue
            if (f.storeys == "ground" and w.storey != 0) or (
                f.storeys == "upper" and w.storey == 0
            ):
                continue
            found = (
                f
                if found is None
                else found.model_copy(
                    update={
                        k: v
                        for k, v in (("skin", f.skin), ("openings", f.openings), ("color", f.color))
                        if v is not None
                    }
                )
            )
        return found

    def windows(self) -> None:
        cfg = self.cfg
        preset = cfg.window_presets[self.spec.style.window_style]
        guard = self.profile.windows.guard_required_below_sill_m
        for w in self.walls:
            if not w.exterior or w.owner is None:
                continue
            face = self._face(w)
            # A garage's own storey is blank; rooms above an integrated garage have windows.
            garage_storey = w.owner.garage and w.storey == 0
            default = OpeningPattern.SOLID if garage_storey else OpeningPattern.PUNCHED
            pattern = face.openings if face is not None and face.openings else default
            if self._listed(w):
                continue  # S4: the picture's own windows (listed_windows)
            upper = w.storey > 0
            n_before = len(self.openings)
            if pattern == OpeningPattern.SOLID:
                continue
            if pattern == OpeningPattern.PUNCHED:
                width = cfg.shell_window_width
                sill = max(preset.sill, guard if upper else 0.0)
                height = min(preset.height, self.wall_h - sill - cfg.glazing_head_margin)
                usable = w.length - 2 * self.margin
                if usable < width or height < self.profile.windows.min_height_m:
                    continue
                count = max(1, round(w.length / cfg.shell_window_spacing))
                for k in range(count):
                    centre = (k + 0.5) * w.length / count
                    offset = self._place(w, width, centre)
                    if offset is None:
                        continue
                    self.openings.append(
                        _Opening(
                            f"window:{w.key}:{k}",
                            w,
                            offset,
                            width,
                            _r(height),
                            _r(sill),
                            window_kind=WindowKind.CASEMENT,
                            mullions=max(0, math.ceil(width / preset.mullion_spacing) - 1),
                            size_class=self.spec.style.window_style,
                        )
                    )
                continue
            ribbon = pattern == OpeningPattern.RIBBON
            if ribbon:
                sill = max(cfg.ribbon_sill, guard if upper else 0.0)
                height = min(cfg.ribbon_height, self.wall_h - sill - cfg.glazing_head_margin)
            else:
                sill = 0.0
                height = self.wall_h - cfg.glazing_head_margin
            if height < self.profile.windows.min_height_m:
                continue
            gap = max(self.clearance, 0.15)
            for n, (a, b) in enumerate(w.free(self.profile.windows.min_width_m, self.margin, gap)):
                pieces = max(1, math.ceil((b - a) / cfg.glazing_max_width))
                step = (b - a) / pieces
                for p in range(pieces):
                    x0 = a + p * step + (gap / 2 if p else 0.0)
                    x1 = a + (p + 1) * step - (gap / 2 if p < pieces - 1 else 0.0)
                    width = _r(x1 - x0)
                    self.openings.append(
                        _Opening(
                            f"window:{w.key}:{pattern.value}:{n}:{p}",
                            w,
                            _r(x0),
                            width,
                            _r(height),
                            _r(sill),
                            window_kind=WindowKind.CASEMENT if ribbon else WindowKind.PANORAMIC,
                            mullions=max(0, math.ceil(width / cfg.glazing_pane) - 1),
                            size_class=None if ribbon else WindowStyle.PANORAMIC,
                            guard="glass" if upper and not ribbon and sill < guard else None,
                        )
                    )
            for o in self.openings[n_before:]:
                o.wall.occupied.append((o.offset, o.offset + o.width))

    # --- 7. inside: stairs and open rooms ---------------------------------------------------

    def stairs_plan(self) -> StairDesign | None:
        if self.storeys < 2:
            return None
        try:
            design = design_stair(self.f2f, self.profile, self.cfg)
        except PlanningError as exc:
            raise ShellError("LAYOUT_SHELL_INVALID", str(exc), []) from exc
        needed = design.run + 2 * max(self.profile.stairs.landing_min_depth_m, design.width)
        for k in range(self.storeys - 1):
            if not self._place_flight(k, design):
                raise ShellError(
                    "LAYOUT_SHELL_INVALID",
                    "The shell has no place for a stair",
                    [
                        _invalid(
                            "/shell/volumes",
                            f"No straight flight from storey {k + 1} to {k + 2} fits: it needs "
                            f"about {needed:.1f} x {design.width + 0.4:.1f} m free inside both "
                            "storeys (with a landing at each end)",
                        )
                    ],
                )
        return design

    def _place_flight(self, k: int, d: StairDesign) -> bool:
        """A straight flight along the inside of an exterior wall of storey `k` whose storey
        above continues over it, with a landing's depth free before and after it on both
        storeys, clear of doors, low windows, garages and the stair void below. The flight runs
        along the wall's own (CCW) direction, so its width (local +y, to the left) points in."""
        inner_lo = self.outlines[k].buffer(-self.half - 0.02, join_style="mitre")
        inner_hi = self.outlines[k + 1].buffer(-self.half - 0.02, join_style="mitre")
        garage_boxes = [b.poly for b in self.boxes if b.garage and k == 0]
        garages = unary_union(garage_boxes) if garage_boxes else None
        landing = max(self.profile.stairs.landing_min_depth_m, d.width)
        inset = self.half + 0.03
        walls = sorted(
            (
                w
                for w in self.walls
                if w.storey == k
                and w.exterior
                and w.carries == f"slab:L{k + 1}"
                and w.owner is not None
                and not w.owner.garage
            ),
            key=lambda w: (-_STREET_ORDER[w.side or "south"], -w.length, w.key),
        )
        for w in walls:
            if w.length < d.run + 2 * (landing + inset):
                continue
            (ax, ay), (bx, by) = w.start, w.end
            ux, uy = (bx - ax) / w.length, (by - ay) / w.length
            vx, vy = -uy, ux  # inward (left of the wall's direction)
            for t0 in (landing + inset, w.length - landing - inset - d.run):
                p0 = (ax + ux * t0 + vx * inset, ay + uy * t0 + vy * inset)
                p1 = (p0[0] + ux * d.run + vx * d.width, p0[1] + uy * d.run + vy * d.width)
                rect = (min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1]))
                body = box(*rect)
                if not self._flight_fits(k, rect, (ux, uy), landing, inner_lo, inner_hi, garages):
                    continue
                if any(
                    self._behind_window(o, body)
                    for o in self.openings
                    if o.door is None and o.wall is w
                ):
                    continue
                # Void on the storey above: the flight's rectangle out to the wall axis.
                vx0, vy0, vx1, vy1 = rect
                if w.side == "south":
                    vy0 = w.start[1]
                elif w.side == "north":
                    vy1 = w.start[1]
                elif w.side == "west":
                    vx0 = w.start[0]
                else:
                    vx1 = w.start[0]
                self.voids[k + 1] = (_r(vx0), _r(vy0), _r(vx1), _r(vy1))
                self.stairs.append((k, (_r(p0[0]), _r(p0[1])), math.atan2(uy, ux)))
                w.occupied.append((_r(t0), _r(t0 + d.run)))  # no window behind the flight
                return True
        return self._place_free_flight(k, d, inner_lo, inner_hi, garages, landing)

    def _place_free_flight(
        self,
        k: int,
        d: StairDesign,
        inner_lo: BaseGeometry,
        inner_hi: BaseGeometry,
        garages: BaseGeometry | None,
        landing: float,
    ) -> bool:
        """No wall takes the flight: it stands free inside both storeys (on a grid, in each of
        the four directions), as near the middle of the storey above as fits; its opening
        is then inside the upper floor, which the rooms split around (`rooms`)."""
        both = inner_lo.intersection(inner_hi)
        if both.is_empty:
            return False
        bx0, by0, bx1, by1 = both.bounds
        cx, cy = both.centroid.x, both.centroid.y
        step = self.cfg.shell_stair_grid
        best: tuple[float, float, float, int, Point, float, Rect] | None = None
        directions = [(1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0)]
        nx = int((bx1 - bx0) / step) + 1
        ny = int((by1 - by0) / step) + 1
        for i in range(nx):
            for j in range(ny):
                px, py = _r(bx0 + i * step), _r(by0 + j * step)
                for n, (ux, uy) in enumerate(directions):
                    vx, vy = -uy, ux
                    p1 = (px + ux * d.run + vx * d.width, py + uy * d.run + vy * d.width)
                    rect = (min(px, p1[0]), min(py, p1[1]), max(px, p1[0]), max(py, p1[1]))
                    if not self._flight_fits(
                        k, rect, (ux, uy), landing, inner_lo, inner_hi, garages
                    ):
                        continue
                    mx, my = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
                    key = (
                        _r(math.hypot(mx - cx, my - cy)),
                        py,
                        px,
                        n,
                        (px, py),
                        math.atan2(uy, ux),
                        rect,
                    )
                    if best is None or key[:4] < best[:4]:
                        best = key
        if best is None:
            return False
        _, _, _, _, start, yaw, rect = best
        self.voids[k + 1] = tuple(_r(v) for v in rect)  # type: ignore[assignment]
        self.stairs.append((k, (_r(start[0]), _r(start[1])), yaw))
        return True

    def _flight_fits(
        self,
        k: int,
        rect: Rect,
        run: tuple[float, float],
        landing: float,
        inner_lo: BaseGeometry,
        inner_hi: BaseGeometry,
        garages: BaseGeometry | None,
    ) -> bool:
        """The flight inside both storeys, a landing's depth free before its first step on
        storey `k` and after its last on storey `k + 1`; clear of garages, doors and the
        opening of the flight below."""
        ux, uy = run
        x0, y0, x1, y1 = rect
        dx, dy = ux * landing, uy * landing
        body = box(*rect)
        # The zones before the start (against the run) and after the end (with it).
        start = box(*_extent((x0, y0, x1, y1), (-dx, -dy), before=True, along=(ux, uy)))
        end = box(*_extent((x0, y0, x1, y1), (dx, dy), before=False, along=(ux, uy)))
        below = unary_union([body, start])
        if not (inner_lo.contains(below) and inner_hi.contains(body) and inner_hi.contains(end)):
            return False
        if garages is not None and garages.intersection(below).area > 1e-6:
            return False
        if k in self.voids and box(*self.voids[k]).intersection(below).area > 1e-6:
            return False
        return not any(self._near_door(o, below) for o in self.openings if o.door is not None)

    def _near_door(self, o: _Opening, area: BaseGeometry) -> bool:
        w = o.wall
        a, b = w.point(o.offset), w.point(o.offset + o.width)
        zone = LineString([a, b]).buffer(1.2, cap_style="flat")
        return bool(zone.intersection(area).area > 1e-6)

    def _behind_window(self, o: _Opening, body: ShapelyPolygon) -> bool:
        a, b = o.wall.point(o.offset), o.wall.point(o.offset + o.width)
        return bool(LineString([a, b]).buffer(1.0, cap_style="flat").intersection(body).area > 1e-6)

    def stair_elements(
        self, d: StairDesign | None, levels: list[Level], rooms: dict[int, list[Room]]
    ) -> list[Element]:
        out: list[Element] = []
        if d is None:
            return out
        for k, start, yaw in self.stairs:
            host = next(
                (
                    r
                    for r in rooms.get(k, [])
                    if _room_poly(r).buffer(EPS).contains(ShapelyPoint(start))
                ),
                None,
            )
            out.append(
                Stair(
                    id=self.ids(f"stair:flight_{k}"),
                    name=f"Stair {k + 1}-{k + 2}",
                    layer=Layer.STRUCTURE,
                    level_id=levels[k].id,
                    position=Vec3(x=start[0], y=start[1], z=0),
                    rotation=Rotation(z=yaw),  # exact: the flight runs along x or y
                    material_id="wood",
                    relationships=[
                        Relationship(kind=RelationshipKind.LOCATED_IN, target_id=host.id)
                    ]
                    if host
                    else [],
                    origin=Origin.GENERATED,
                    semantic_key=f"stair:flight_{k}",
                    dimensions=StairDimensions(
                        width=d.width, run_length=d.run, rise_total=self.f2f
                    ),
                    properties=StairProperties(
                        stair_type=StairType.STRAIGHT,
                        risers=d.risers,
                        riser_height=d.riser,
                        tread_depth=d.tread,
                        from_level_id=levels[k].id,
                        to_level_id=levels[k + 1].id,
                    ),
                )
            )
        return out

    def rooms(self, levels: list[Level]) -> tuple[list[Element], dict[int, list[Room]]]:
        out: list[Element] = []
        open_rooms: dict[int, list[Room]] = {}
        names = {0: "Ground floor (open)", 1: "First floor (open)", 2: "Second floor (open)"}
        for s, outline in enumerate(self.outlines):
            shape: BaseGeometry = outline
            if s == 0:
                garages = [b for b in self.boxes if b.garage]
                for g in garages:
                    out.append(
                        self._room(
                            f"room:shell:{g.key}",
                            f"Garage {g.key}",
                            s,
                            g.poly,
                            RoomType.GARAGE,
                            Zone.SERVICE,
                            levels,
                        )
                    )
                if garages:
                    shape = _clean(shape.difference(unary_union([g.poly for g in garages])))
            if s in self.voids:
                shape = _clean(shape.difference(box(*self.voids[s])))
                if isinstance(shape, ShapelyPolygon) and shape.interiors:
                    # A stair opening inside the floor: the floor is two open rooms, west and
                    # east of the opening's middle (an open boundary between them).
                    vx0, _, vx1, _ = self.voids[s]
                    _, miny, _, maxy = shape.bounds
                    cut = LineString([((vx0 + vx1) / 2, miny - 1), ((vx0 + vx1) / 2, maxy + 1)])
                    parts = sorted(
                        (g for g in split(shape, cut).geoms if isinstance(g, ShapelyPolygon)),
                        key=lambda g: (g.bounds[0], g.bounds[1]),
                    )
                    sides = (
                        ["west", "east"]
                        if len(parts) == 2
                        else [str(n + 1) for n in range(len(parts))]
                    )
                    for part, tag in zip(parts, sides, strict=True):
                        room = self._room(
                            f"room:shell:L{s}:{tag}",
                            f"{names.get(s, f'Floor {s + 1} (open)')[:-1]}, {tag})",
                            s,
                            _clean(part),  # type: ignore[arg-type]
                            RoomType.HALL,
                            Zone.CIRCULATION,
                            levels,
                        )
                        open_rooms.setdefault(s, []).append(room)
                        out.append(room)
                    continue
            if not isinstance(shape, ShapelyPolygon) or shape.interiors:
                raise ShellError(
                    "LAYOUT_SHELL_INVALID",
                    "The shell cannot be built",
                    [
                        _invalid(
                            "/shell/volumes",
                            f"Storey {s + 1} falls apart into separate parts "
                            "(a garage or the stair splits it)",
                        )
                    ],
                )
            room = self._room(
                f"room:shell:L{s}",
                names.get(s, f"Floor {s + 1} (open)"),
                s,
                shape,
                RoomType.HALL,
                Zone.CIRCULATION,
                levels,
            )
            open_rooms.setdefault(s, []).append(room)
            out.append(room)
        return out, open_rooms

    def _room(
        self,
        key: str,
        name: str,
        s: int,
        poly: ShapelyPolygon,
        room_type: RoomType,
        zone: Zone,
        levels: list[Level],
    ) -> Room:
        ring = _ring(poly)
        ox, oy = min(p[0] for p in ring), min(p[1] for p in ring)
        shape = ShapelyPolygon(ring)
        return Room(
            id=self.ids(key),
            name=name,
            layer=Layer.ARCHITECTURE,
            level_id=levels[s].id,
            position=Vec3(x=ox, y=oy, z=0),
            rotation=Rotation(),
            material_id="floor",
            relationships=[],
            origin=Origin.GENERATED,
            semantic_key=key,
            dimensions=RoomDimensions(area=shape.area, perimeter=shape.length, height=self.wall_h),
            properties=RoomProperties(
                room_type=room_type,
                zone=zone,
                boundary=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in ring],
                floor_material_id="floor",
            ),
        )

    # --- assembling -------------------------------------------------------------------------

    def name(self, prefix: str, storey: int) -> str:
        key = f"{prefix}{storey + 1}"
        self.counters[key] = self.counters.get(key, 0) + 1
        return f"{prefix}{storey + 1}-{self.counters[key]:02d}"

    def wall_elements(self, levels: list[Level], rooms: list[Element]) -> list[Element]:
        cfg = self.cfg
        facade = cfg.facade_materials[self.spec.style.facade_material]
        default_finish = cfg.facade_finishes[self.spec.style.facade_material]
        by_storey: dict[int, list[Room]] = {}
        for r in rooms:
            if isinstance(r, Room):
                index = next(i for i, lvl in enumerate(levels) if lvl.id == r.level_id)
                by_storey.setdefault(index, []).append(r)
        out: list[Element] = []
        for w in self.walls:
            face = self._face(w) if w.exterior else None
            skin = face.skin if face is not None else None
            right = cfg.facade_zone_finishes[skin] if skin is not None else default_finish
            color = self._color(face, skin) if w.exterior else None
            carries = self.alias.get(w.carries, w.carries) if w.carries else None
            bounds = [r for r in by_storey.get(w.storey, []) if _bounds(r, w)]
            out.append(
                Wall(
                    id=self.ids(w.key),
                    name=self.name("W", w.storey),
                    layer=Layer.ARCHITECTURE,
                    level_id=levels[w.storey].id,
                    position=Vec3(x=w.start[0], y=w.start[1], z=0),
                    rotation=Rotation(z=math.atan2(w.end[1] - w.start[1], w.end[0] - w.start[0])),
                    material_id=facade if w.exterior else "interior_wall",
                    relationships=[
                        Relationship(kind=RelationshipKind.BOUNDS, target_id=r.id)
                        for r in sorted(bounds, key=lambda r: r.semantic_key)
                    ]
                    + (
                        [Relationship(kind=RelationshipKind.SUPPORTS, target_id=self.ids(carries))]
                        if carries
                        else []
                    ),
                    origin=Origin.GENERATED,
                    semantic_key=w.key,
                    dimensions=WallDimensions(
                        length=_r(w.length),
                        thickness=cfg.exterior_wall_thickness
                        if w.exterior
                        else cfg.interior_wall_thickness,
                        height=self.wall_h,
                    ),
                    properties=WallProperties(
                        wall_kind=WallKind.EXTERIOR if w.exterior else WallKind.INTERIOR,
                        load_bearing=w.exterior,
                        finish_left_id="interior_wall",
                        finish_right_id=right if w.exterior else "interior_wall",
                        finish_right_color=color,
                    ),
                )
            )
        return out

    def _color(self, face: ShellFace | None, skin: FacadeFinish | None) -> str | None:
        """A face's display colour: its own, else the house's facade colour on a paintable
        skin (render, plaster, siding), never on stone, brick, concrete or metal."""
        value = face.color if face is not None and face.color is not None else None
        if value is None and skin in PAINTABLE:
            value = self.spec.design.facade_color
        resolved = resolve_color(value) if value is not None else None
        return resolved.hex if resolved is not None else None

    def opening_elements(self, levels: list[Level], rooms: list[Element]) -> list[Element]:
        out: list[Element] = []
        frame = (
            self.cfg.frame_finishes[self.spec.design.frame_finish]
            if (self.spec.design.frame_finish is not None)
            else "window_frame"
        )
        for o in self.openings:
            level = levels[o.wall.storey]
            if o.door is not None:
                mid = o.wall.point(o.offset + o.width / 2)
                connects = sorted(
                    (
                        r
                        for r in rooms
                        if isinstance(r, Room)
                        and r.level_id == level.id
                        and _room_poly(r).exterior.distance(ShapelyPoint(mid)) < EPS
                    ),
                    key=lambda r: r.semantic_key,
                )
                out.append(
                    Door(
                        id=self.ids(o.key),
                        name=self.name("D", o.wall.storey),
                        layer=Layer.ARCHITECTURE,
                        level_id=level.id,
                        position=Vec3(x=o.offset, y=0, z=0),
                        rotation=Rotation(),
                        material_id=o.material,
                        relationships=[
                            Relationship(
                                kind=RelationshipKind.HOSTED_BY, target_id=self.ids(o.wall.key)
                            )
                        ]
                        + [
                            Relationship(kind=RelationshipKind.CONNECTS, target_id=r.id)
                            for r in connects
                        ],
                        origin=Origin.GENERATED,
                        semantic_key=o.key,
                        dimensions=DoorDimensions(
                            width=o.width, height=o.height, thickness=self.cfg.door_thickness
                        ),
                        properties=DoorProperties(
                            door_kind=o.door, swing=o.swing, frame_material_id=frame
                        ),
                    )
                )
                continue
            out.append(
                Window(
                    id=self.ids(o.key),
                    name=self.name("WN", o.wall.storey),
                    layer=Layer.ARCHITECTURE,
                    level_id=level.id,
                    position=Vec3(x=o.offset, y=0, z=o.sill),
                    rotation=Rotation(),
                    material_id="glass",
                    relationships=[
                        Relationship(
                            kind=RelationshipKind.HOSTED_BY, target_id=self.ids(o.wall.key)
                        )
                    ],
                    origin=Origin.GENERATED,
                    semantic_key=o.key,
                    dimensions=WindowDimensions(width=o.width, height=o.height),
                    properties=WindowProperties(
                        window_kind=o.window_kind,
                        frame_material_id=frame,
                        mullions=o.mullions,
                        size_class=o.size_class,
                        guard=o.guard,
                    ),
                )
            )
        return out


@dataclass(frozen=True)
class _GableSpan:
    index: int
    gable: CrossGable
    box: _Box
    side: Compass
    line: float
    a: float
    b: float
    key: str


@dataclass(frozen=True)
class _Spot:
    index: int
    chimney: ShellChimney
    box: _Box
    side: Compass
    at: Point


def _along(w: "_Wall", side: Compass) -> float:
    """Low end of a facade wall along its facade's axis (x for south/north, y for west/east)."""
    i = 0 if side in ("south", "north") else 1
    return min(w.start[i], w.end[i])


def _along_end(w: "_Wall", side: Compass) -> float:
    i = 0 if side in ("south", "north") else 1
    return max(w.start[i], w.end[i])


def _param(w: "_Wall", coord: float) -> float:
    """Distance from the wall's start of the point at `coord` along its line."""
    i = 0 if abs(w.end[1] - w.start[1]) < 1e-9 else 1
    return abs(coord - w.start[i])


def _order(side: Compass) -> int:
    return _STREET_ORDER[side]


_OPPOSITE: dict[Compass, Compass] = {
    "south": "north",
    "north": "south",
    "west": "east",
    "east": "west",
}


def _invalid(path: str, message: str) -> Issue:
    return Issue(severity="error", code="LAYOUT_SHELL_INVALID", path=path, message=message)


def _extent(
    rect: Rect, shift: tuple[float, float], *, before: bool, along: tuple[float, float]
) -> Rect:
    """The strip `|shift|` deep just before (`before`) or after `rect` along the run `along`."""
    x0, y0, x1, y1 = rect
    ux, uy = along
    d = abs(shift[0]) + abs(shift[1])
    if abs(uy) < 1e-9:  # runs along x
        forward = ux > 0
        lo_side = before == forward  # the strip is on the low-x side
        return (x0 - d, y0, x0, y1) if lo_side else (x1, y0, x1 + d, y1)
    forward = uy > 0
    lo_side = before == forward
    return (x0, y0 - d, x1, y0) if lo_side else (x0, y1, x1, y1 + d)


def _abs_poly(roof: Roof) -> ShapelyPolygon:
    ox, oy = roof.position.x, roof.position.y
    return ShapelyPolygon([(ox + p.x, oy + p.y) for p in roof.properties.outline])


def _same_flat(a: Roof, b: Roof) -> bool:
    pa, pb = a.properties, b.properties
    return (
        pa.roof_type == pb.roof_type == RoofType.FLAT
        and abs(a.position.z - b.position.z) < 1e-6
        and abs(pa.parapet_height - pb.parapet_height) < 1e-6
        and abs(a.dimensions.thickness - b.dimensions.thickness) < 1e-6
        and abs(a.dimensions.overhang - b.dimensions.overhang) < 1e-6
        and a.material_id == b.material_id
    )


def _room_poly(room: Room) -> ShapelyPolygon:
    ox, oy = room.position.x, room.position.y
    return ShapelyPolygon([(ox + p.x, oy + p.y) for p in room.properties.boundary])


def _bounds(room: Room, w: _Wall) -> bool:
    line = LineString([w.start, w.end])
    return float(line.intersection(_room_poly(room).boundary.buffer(0.005)).length) > 0.05


def _post_spec(spec: BuildingSpecification) -> BuildingSpecification:
    """The spec the existing post-steps see on a shell: the shell's own faces replace the
    composition's (no rooms carry glazing, entrances or fireplaces until S3)."""
    composition = spec.design.composition
    if spec.shell is not None and spec.shell.plinth is not None:
        # The shell's base course goes through the existing facade-details step.
        composition = (composition or Composition()).model_copy(
            update={"plinth": spec.shell.plinth}
        )
    design = spec.design.model_copy(
        update={
            "composition": composition.model_copy(
                update={"faces": [], "projections": [], "upper": [], "roofs": []}
            )
            if composition is not None
            else None,
            "massing": None,
        }
    )
    rooms = [
        r.model_copy(update={"own_entrance": False, "fireplace": False, "glazing": None})
        for r in spec.rooms
    ]
    features = spec.features.model_copy(update={"balconies": [], "terrace": None})
    return spec.model_copy(update={"design": design, "rooms": rooms, "features": features})


def _ignored_parts(spec: BuildingSpecification) -> list[Issue]:
    """Parts of the spec a shell does not use yet (S1): reported, never silently dropped."""
    out: list[Issue] = []
    composition: Composition | None = spec.design.composition
    for name, present in (
        ("/design/composition/upper", bool(composition and composition.upper)),
        ("/design/composition/projections", bool(composition and composition.projections)),
        ("/design/composition/roofs", bool(composition and composition.roofs)),
        ("/design/composition/faces", bool(composition and composition.faces)),
        ("/design/composition/main", bool(composition and composition.main)),
        ("/design/massing", spec.design.massing is not None),
        ("/features/balconies", bool(spec.features.balconies)),
        ("/features/terrace", spec.features.terrace is not None),
    ):
        if present:
            out.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_SHELL_PART_SKIPPED",
                    path=name,
                    message=f"{name.rsplit('/', 1)[-1].replace('_', ' ').capitalize()} is not "
                    "built on a shell yet: the shell's volumes, bands and faces describe the "
                    "outside (balconies and terraces follow with the rooms, S3)",
                )
            )
    return out


def _assemble(
    spec: BuildingSpecification,
    shell: Shell,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    ids: Ids,
    seed: int,
    materials: list[str] | None,
    design: DesignRecord | None,
) -> tuple["_Builder", BuildingModel]:
    b = _Builder(spec, shell, profile, config, ids)
    levels = [
        Level(
            id=ids(f"level:L{i}"),
            name=f"Floor {i + 1}",
            index=i,
            elevation=_r(i * b.f2f),
            height=b.f2f,
            semantic_key=f"level:L{i}",
        )
        for i in range(b.storeys)
    ]
    b.build_walls()
    b.plan_roofs()
    b.junctions()
    b.reserve_chimneys()
    b.doors()
    b.listed_windows()
    stair = b.stairs_plan()
    b.windows()
    rooms, open_rooms = b.rooms(levels)
    elements: list[Element] = [*rooms]
    roofs = b.roof_elements(levels)
    roofs += b.gable_elements(levels, roofs)
    elements += b.wall_elements(levels, rooms)
    elements += b.opening_elements(levels, rooms)
    elements += b.slabs(levels)
    elements += b.stair_elements(stair, levels, open_rooms)
    elements += roofs
    elements += b.bands(levels)
    elements += b.chimney_elements(levels, roofs)
    want = design.facade_color.hex if design is not None and design.facade_color else None
    used = sorted(
        {
            e.properties.finish_right_color
            for e in elements
            if isinstance(e, Wall) and e.properties.finish_right_color not in (None, want)
        }
    )
    if used:
        # Colours asked face by face are part of the design (checked by design_checks).
        design = design or DesignRecord(design_system=None, facade_color=None, windows=None)
        design = design.model_copy(update={"face_colors": used})
    model = BuildingModel(
        schema_version=SCHEMA_VERSION,
        id=ids("model"),
        building=BuildingInfo(
            name=spec.name,
            building_type="single_family_house",
            description=spec.description
            or f"Built shell-first by {SHELL_VERSION} from a building specification.",
        ),
        units="m",
        engine_version=config.engine_version,
        seed=seed,
        levels=levels,
        elements=elements,
        metadata=ModelMetadata(
            source="layout",
            generator=f"{SHELL_VERSION} · {config.engine_version} · rules {profile.ref}",
        ),
        design=design,
    )
    bad = errors(validate_model(model, material_ids=materials))
    if bad:
        raise ShellError("LAYOUT_INVALID", "The shell failed validation", bad)
    return b, model


def build_shell(
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    id_namespace: uuid.UUID,
    seed: int = 0,
    previous_ids: Mapping[str, uuid.UUID] | None = None,
    material_ids: Iterable[str] | None = None,
    design: DesignRecord | None = None,
) -> ShellResult:
    shell = spec.shell
    if shell is None:
        raise ValueError("build_shell needs a spec with a shell")
    materials = list(material_ids) if material_ids is not None else None
    ids = Ids(id_namespace, previous_ids)
    try:
        b, model = _assemble(spec, shell, profile, config, ids, seed, materials, design)
    except ShellError as exc:
        details = bool(shell.gables or shell.chimneys or shell.openings)
        if exc.code not in ("LAYOUT_INVALID", "LAYOUT_SHELL_INVALID") or not details:
            raise
        # Cross gables, chimneys and the picture's own openings are details: the shell is kept
        # without them, and why (the volumes themselves are never changed).
        bare = shell.model_copy(update={"gables": [], "chimneys": [], "openings": []})
        b, model = _assemble(spec, bare, profile, config, ids, seed, materials, design)
        why = exc.issues[0].message if exc.issues else exc.message
        for path, n in (
            ("/shell/gables", len(shell.gables)),
            ("/shell/chimneys", len(shell.chimneys)),
            ("/shell/openings", len(shell.openings)),
        ):
            if n:
                b.warnings.append(
                    Issue(
                        severity="warning",
                        code="LAYOUT_SHELL_PART_SKIPPED",
                        path=path,
                        message=f"The {path.rsplit('/', 1)[-1]} were left out: with them the "
                        f"house is not valid ({why})",
                    )
                )
    result = ShellResult(model, b.notes, [*_ignored_parts(spec), *b.warnings])
    post = _post_spec(spec)
    treated = apply_treatments(
        result.model, post, profile, config, materials=materials, id_namespace=id_namespace
    )
    detailed = apply_details(treated.model, post, profile, config, materials=materials)
    known = error_keys(validate_model(result.model, material_ids=materials))
    if not (set(error_keys(validate_model(detailed.model, material_ids=materials))) - set(known)):
        result.model = detailed.model
        result.notes += treated.notes + detailed.notes
        result.warnings += treated.warnings + detailed.warnings
    footprint = b.outlines[0].area
    result.notes.insert(
        0,
        f"Built shell-first ({SHELL_VERSION}): {len(b.boxes)} volume"
        f"{'s' if len(b.boxes) != 1 else ''}, {b.storeys} storey"
        f"{'s' if b.storeys != 1 else ''}, footprint {footprint:.0f} m². "
        + (
            "The storeys are open floors joined by a stair; "
            if b.storeys > 1
            else "The storey is one open floor; "
        )
        + "the rooms are fitted into the shell in the next step (S3).",
    )
    return result
