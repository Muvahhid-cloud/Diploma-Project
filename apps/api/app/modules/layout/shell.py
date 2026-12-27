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
7. the inside: the rooms planned by `layout/interior.py` (§16.28) or, without a plan that fits,
   one open room per storey (a garage box is its own room behind an interior wall) and a
   straight flight per storey; valid and reachable either way;
8. the existing post-steps for parts the spec already describes: the porch, frames
   (`treatments`), the base band and gable cladding (`details`), each kept only if valid.

Every part that is not built as asked is reported (`LAYOUT_SHELL_PART_SKIPPED`), never dropped
silently. Pure: same spec + profile + config + namespace = same model.
"""

import hashlib
import itertools
import math
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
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
    DormerCheeks,
    Element,
    Railing,
    RailingDimensions,
    RailingProperties,
    Relationship,
    Roof,
    RoofDimensions,
    RoofNotch,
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
    RailingKind,
    RelationshipKind,
    RoofType,
    RoomType,
    SlabKind,
    StairType,
    WallKind,
    WindowKind,
    Zone,
)
from app.modules.building.geometry import Point, gable_end
from app.modules.building.hosting import free_intervals, junction_zones
from app.modules.building.issues import Issue
from app.modules.building.model import (
    SCHEMA_VERSION,
    BuildingInfo,
    BuildingModel,
    Level,
    ModelMetadata,
)
from app.modules.building.operations.rooms import room_zone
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
from app.modules.layout.furnish import FurnishRoom, furnish_rooms
from app.modules.layout.interior import Flight, Hole, InteriorPlan, Storey, Want, plan_interior
from app.modules.layout.plan import Rect as PlanRect
from app.modules.layout.plan import StairDesign
from app.modules.layout.planner import PlanningError, design_stair
from app.modules.layout.program import default_name
from app.modules.layout.raised import GARAGE_SLAB, raise_house
from app.modules.layout.street_gables import with_street_gables
from app.modules.layout.treatments import apply_treatments
from app.modules.rules.profile import BuildingRulesProfile

SHELL_VERSION = "shell@7"  # @6: rooms inside the shell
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
NOTCH_INSET = 0.02  # the main roof starts this far behind the face of a full-height gable (m)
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


#: Height kept of a window the picture shows above the walls of its storey (m).
_LOWER = 0.3  # and may stand this much (m) lower there than marked
_NEAR_PEAK = 0.5  # a gable window marked this close (m) to the middle belongs under the peak
_LOW_WINDOW = 1.2
#: The last room plans by everything they depend on (a cache: the same input gives the same).
_PLANNED: dict[str, list[InteriorPlan]] = {}
#: Where the door from the garage leads, best first.
_GARAGE_DOOR_TO = {
    RoomType.HALL: 0,
    RoomType.UTILITY: 0,
    RoomType.LAUNDRY: 0,
    RoomType.KITCHEN: 1,
    RoomType.STORAGE: 2,
    RoomType.DINING: 3,
    RoomType.LIVING: 4,
    RoomType.OPEN_KITCHEN_LIVING: 4,
}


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


def _under_the_house(a: _Box, b: _Box) -> bool:
    """A one-storey garage may reach into a house box: its ground storey takes that part of the
    house's ground storey, and the house goes on above it."""
    garage, house = (a, b) if a.garage else (b, a)
    return garage.garage and not house.garage and garage.lo == 0 and garage.hi == 1


@dataclass
class _Wall:
    key: str
    storey: int
    start: Point
    end: Point
    side: Compass | None  # outward facade of an exterior wall; None = interior
    owner: _Box | None
    carries: str | None = None  # semantic key of the slab or roof it supports
    # What else stands on parts of it (the front of a garage that reaches under the house).
    carries_too: list[str] = field(default_factory=list)
    occupied: list[tuple[float, float]] = field(default_factory=list)
    junctions: list[tuple[float, float]] = field(default_factory=list)
    height: float = 0.0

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


@dataclass(frozen=True)
class _LowEaves:
    """A volume whose top storey is partly inside its roof (1.7.0): walls `height` high under
    the eaves; its gable-end walls rise to `mid` between points `run` in from both corners."""

    ridge: Literal["x", "y"]
    eaves: tuple[Compass, ...]
    height: float
    slope: float
    mid: float
    run: float  # from the outer face of the eaves wall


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
    shutters: str | None = None


@dataclass
class _HighWindow:
    """A shown window whose middle is above the walls: it belongs in the gable triangle."""

    index: int
    shown: ShellOpening
    wall: _Wall
    centre: float
    key: str
    missed: str | None = None  # why the wall below cannot take it either


# --- geometry helpers -----------------------------------------------------------------------


def _hex(color: str | None) -> str | None:
    found = resolve_color(color) if color else None
    return found.hex if found else None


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
        self.design: StairDesign | None = None
        self.voids: dict[int, Rect] = {}  # storey -> stair opening region (to the wall axis)
        self.stairs: list[tuple[int, Point, float, bool]] = []  # storey, start, yaw, half turn
        self.alias: dict[str, str] = {}  # merged flat roof piece -> the roof that holds it
        self.low = self._low_eaves()
        self.gable_spans = self._gable_spans()
        self.high_windows: list[_HighWindow] = []
        self.raised = _r(shell.raised_m or 0.0)
        self.chimney_spots: list[_Spot] = []
        self.interior: InteriorPlan | None = None  # None: open floors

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
                if shared > 0.01 and not _under_the_house(a, b):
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

    def _pitch(self, req: ShellRoof, roof_type: RoofType) -> float:
        style = self.spec.style.roof
        style_pitch = style.pitch_deg if style.type == roof_type else None
        shed = roof_type == RoofType.SHED
        default = self.cfg.shed_pitch_deg if shed else self.cfg.roof_pitch_deg
        return float(req.pitch_deg or style_pitch or default)

    @property
    def _min_eaves_wall(self) -> float:
        rules = self.profile.walls
        if rules is None:
            return self.cfg.shell_min_knee_wall
        return rules.min_eaves_height_m or rules.min_height_m

    def _low_eaves(self) -> dict[int, _LowEaves]:
        """The volumes whose top storey is partly inside the roof, by box index."""
        out: dict[int, _LowEaves] = {}
        for b in self.boxes:
            want = b.roof.eaves_m
            if want is None or want >= self.wall_h - 0.1:
                continue
            s = b.hi - 1
            above = self.outline(s + 1)
            x0, y0, x1, y1 = b.rect
            ridge: Literal["x", "y"] = "x" if x1 - x0 >= y1 - y0 else "y"
            if b.roof.ridge is not None:
                ridge = "x" if b.roof.ridge == "along_street" else "y"
            eaves = self._eave_sides(b.roof.type, ridge)
            free = all(
                _on_boundary(_edge(b.rect, e), self.outlines[s]) >= _edge(b.rect, e).length - 0.01
                for e in eaves
            )
            span = min(x1 - x0, y1 - y0) if b.roof.type == RoofType.HIP else 0.0
            span = span or ((y1 - y0) if ridge == "x" else (x1 - x0))
            why = (
                f"its roof is {b.roof.type.value}"
                if b.roof.type not in (RoofType.GABLE, RoofType.HIP)
                else "it has no storey below the one in the roof"
                if s == 0
                else "another storey stands on it"
                if above is not None and above.intersection(b.poly).area > 0.05
                else "another volume stands along its eaves"
                if not free
                else "it is too narrow"
                if span < self.cfg.shell_min_pitched_span
                else None
            )
            if why is not None:
                self._skip(
                    b.path + "/roof/eaves_m",
                    f"The low eaves of {b.key} were not built, its walls have full height: {why}",
                )
                continue
            height = _r(max(want, self._min_eaves_wall))
            slope = math.tan(math.radians(self._pitch(b.roof, b.roof.type)))
            outer = span + 2 * self.half
            run, mid = (self.wall_h - height) / slope, self.wall_h
            if run > 0.3 * outer:  # a low roof: the gable walls stop below the ceiling height
                run = 0.3 * outer
                mid = _r(height + run * slope - 0.001)
            g = self.cfg.shell_grid
            run = _r(math.ceil((run - self.half) / g - 1e-6) * g + self.half)
            out[b.index] = _LowEaves(ridge, tuple(eaves), height, slope, mid, run)
            self.notes.append(
                f"The top storey of {b.key} is partly inside the roof: its walls are "
                f"{height:.1f} m high under the eaves, so its ceiling slopes there."
            )
        return out

    def _wall_height(self, w: _Wall) -> float:
        b = w.owner
        low = self.low.get(b.index) if b is not None else None
        if b is None or low is None or w.side is None or w.storey != b.hi - 1:
            return self.wall_h
        a, e = _along(w, w.side), _along_end(w, w.side)
        if w.side in low.eaves:
            for g in self.gable_spans:
                if g.box is b and g.side == w.side and g.a <= a + 1e-6 and e <= g.b + 1e-6:
                    return g.height
            return low.height
        lo, hi = self._gable_wall(b, low)
        return low.mid if lo - 1e-6 <= a and e <= hi + 1e-6 else low.height

    def _gable_wall(self, b: _Box, low: _LowEaves) -> tuple[float, float]:
        """The stretch of a gable end where the roof leaves room for a high wall."""
        lo, hi = (b.rect[1], b.rect[3]) if low.ridge == "x" else (b.rect[0], b.rect[2])
        return _r(lo - self.half + low.run), _r(hi + self.half - low.run)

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
                for bx in self.boxes:  # the high part of a gable end over low eaves
                    low = self.low.get(bx.index)
                    if low is None or s != bx.hi - 1 or side in low.eaves:
                        continue
                    r = bx.rect
                    edge = {"south": r[1], "north": r[3], "west": r[0], "east": r[2]}[side]
                    if abs(edge - line) < 1e-6:
                        own += self._gable_wall(bx, low)
                # The front of a garage that reaches under the house is one wall: its door may
                # stand across the line of the house's side wall above.
                whole = [
                    (g.rect[0], g.rect[2]) if horizontal else (g.rect[1], g.rect[3])
                    for g in self.boxes
                    if s == 0
                    and self._reaches_in(g)
                    and abs(
                        {
                            "south": g.rect[1],
                            "north": g.rect[3],
                            "west": g.rect[0],
                            "east": g.rect[2],
                        }[side]
                        - line
                    )
                    < 1e-6
                ]
                cuts = sorted(
                    {
                        c
                        for c in [*(xs if horizontal else ys), *own]
                        if min(lo, hi) + 1e-6 < c < max(lo, hi) - 1e-6
                        and not any(p + 1e-6 < c < q - 1e-6 for p, q in whole)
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
                            for bx in sorted(self.boxes, key=lambda x: not self._reaches_in(x))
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
                    wall.height = self._wall_height(wall)
                    self.walls.append(wall)
        self._garage_walls()

    def _reaches_in(self, g: _Box) -> bool:
        """The garage stands partly or wholly inside a house box."""
        return g.garage and any(
            not b.garage and b.on(0) and b.poly.intersection(g.poly).area > 0.05 for b in self.boxes
        )

    def _garage_walls(self) -> None:
        """Interior walls between a garage box and the house beside or around it (storey 0):
        the parts of each side of the garage that run along the house's rooms."""
        house = [b.poly for b in self.boxes if b.on(0) and not b.garage]
        if not house:
            return
        garages = unary_union([b.poly for b in self.boxes if b.garage])
        boundary = _clean(unary_union(house).difference(garages)).boundary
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
                    self.walls.append(_Wall(key, 0, start, end, None, g, height=self.wall_h))

    # --- 3/4. slabs and roofs ---------------------------------------------------------------

    def plan_roofs(self) -> None:
        for s, outline in enumerate(self.outlines):
            above = self.outline(s + 1)
            exposed = _clean(outline.difference(above)) if above is not None else outline
            for b in self.boxes:
                if not b.on(s):
                    continue
                part = _clean(exposed.intersection(b.poly))
                if self._reaches_in(b):  # the house's own roof or storey is over the rest
                    part = _clean(
                        part.difference(
                            unary_union([h.poly for h in self.boxes if h.on(s) and not h.garage])
                        )
                    )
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
            if w.storey == 0 and w.owner is not None and self._reaches_in(w.owner):
                over = self._all_over(w)
                w.carries, w.carries_too = (over[0] if over else None), over[1:]
                continue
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

    def _all_over(self, w: _Wall) -> list[str]:
        """Everything that stands on a wall, the longest part first: the storey above where it
        goes on over the wall, and the roof pieces along it."""
        line = LineString([w.start, w.end])
        parts: list[tuple[float, str]] = []
        above = self.outline(w.storey + 1)
        if above is not None:
            parts.append((line.intersection(above).length, f"slab:L{w.storey + 1}"))
        for p in self.roofs:
            if p.storey == w.storey and p.box is w.owner:
                parts.append((line.intersection(box(*p.rect)).length, p.key))
        return [key for n, key in sorted(parts, key=lambda c: (-c[0], c[1])) if n > 0.2]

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
        return self._sunken_garages(out) if self.raised else out

    def _sunken_garages(self, slabs: list[Element]) -> list[Element]:
        """The ground slab without the garages, whose own slabs lie on the ground."""
        ground = slabs[0]
        garages = [b for b in self.boxes if b.garage]
        if not garages or not isinstance(ground, Slab):
            return slabs
        outer = _clean(self.outlines[0].buffer(self.half, join_style="mitre"))
        house = _clean(self.outlines[0].difference(unary_union([g.poly for g in garages])))
        house = _clean(house.buffer(self.half, join_style="mitre").intersection(outer))
        parts: list[tuple[str, str, BaseGeometry, float]] = [
            (ground.semantic_key, ground.name, house, 0.0)
        ]
        for g in garages:
            own = _clean(g.poly.buffer(self.half, join_style="mitre").intersection(outer))
            parts.append(
                (
                    f"{GARAGE_SLAB}{g.key}",
                    f"Garage slab {g.key}",
                    _clean(own.difference(house)),
                    -self.raised,
                )
            )
        made: list[Element] = []
        for key, name, shape, z in parts:
            if not isinstance(shape, ShapelyPolygon) or shape.interiors:
                raise ShellError(
                    "LAYOUT_SHELL_INVALID",
                    "The shell cannot be built",
                    [_invalid("/shell/raised_m", "the garage splits the raised ground floor")],
                )
            ring = _ring(shape)
            ox, oy = min(p[0] for p in ring), min(p[1] for p in ring)
            made.append(
                ground.model_copy(
                    update={
                        "id": self.ids(key),
                        "name": name,
                        "semantic_key": key,
                        "position": Vec3(x=ox, y=oy, z=z),
                        "dimensions": SlabDimensions(
                            thickness=ground.dimensions.thickness, area=shape.area
                        ),
                        "properties": ground.properties.model_copy(
                            update={"outline": [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in ring]}
                        ),
                    }
                )
            )
        return [*made, *slabs[1:]]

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
        # The part of a garage's roof in front of the house it reaches under: the front slope
        # of the roof beside it goes on along the house wall.
        strip = self._reaches_in(b) and roof_type in (RoofType.GABLE, RoofType.HIP)
        strip = strip and abut in (["south"], ["north"])
        if strip:
            roof_type, span = RoofType.SHED, y1 - y0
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
        pitch = self._pitch(req, roof_type)
        low = self.low.get(b.index) if piece.storey == b.hi - 1 else None
        wall_h = low.height if low is not None else self.wall_h
        over = self._overhang(req)
        wanted: Literal["x", "y"] | None = (
            None if req.ridge is None else ("x" if req.ridge == "along_street" else "y")
        )
        if low is not None:
            wanted = low.ridge
        high: Literal["N", "S", "E", "W"] | None = None
        gable_end: Literal["N", "S", "E", "W"] | None = None
        if abut:
            across: Literal["x", "y"] = "x" if axes.pop() == "x" else "y"
            along: Literal["x", "y"] = "y" if across == "x" else "x"
            ridge: Literal["x", "y"] = along if shed else across
            if wanted is not None and wanted != ridge and not strip:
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
        if self._reaches_in(b):  # its pieces lie in one plane and meet at a line
            joins = {side: 0.0 if side not in eaves else j for side, j in joins.items()}
        outline = self._outline(piece, {"wall": self.half + over, "abut": 0.0}, joins)
        eave_z = _r(wall_h - over * math.tan(math.radians(pitch)) + t)
        return self._roof_element(
            piece,
            levels,
            outline,
            eave_z,
            roof_type,
            pitch,
            over,
            ridge,
            0.0,
            high,
            material,
            t,
            gable_end=gable_end,
        )

    def _overhang(self, req: ShellRoof) -> float:
        if req.overhang_m is not None:
            return req.overhang_m
        return self.spec.style.roof.overhang_m or self.cfg.roof_overhang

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
        low = self.low.get(b.index)
        if low is not None and s + 1 == b.hi - 1:
            inside = [c for c in sides if c in low.eaves]
            if inside and band.facades:
                self._skip(
                    path,
                    f"The roof band on {b.key} was not built on the "
                    f"{', '.join(FACADE_OF[c].value for c in inside)} facade: the main roof "
                    "itself comes down there",
                )
            sides = [c for c in sides if c not in low.eaves]
            if not sides:
                return []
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
            # Its eaves stay inside the corners: past them they would stick out of the side wall.
            x0, y0, x1, y1 = b.rect
            lo, hi = (x0, x1) if side in ("south", "north") else (y0, y1)
            keep = self._overhang(b.roof) - self.half + 0.05
            a, e = _r(max(a, lo + keep)), _r(min(e, hi - keep))
            if any(o.box is b and o.side == side and o.a < e and a < o.b for o in out):
                self._skip(
                    path, f"The cross gable on {b.key} was not built: it overlaps another one"
                )
                continue
            low = self.low.get(b.index)
            height = self.wall_h
            if low is not None:
                across = (b.rect[3] - b.rect[1]) if low.ridge == "x" else (b.rect[2] - b.rect[0])
                height = _r(min(height, low.height + 0.85 * (across / 2 + self.half) * low.slope))
                x0, y0, x1, y1 = b.rect
                ends = (x0, x1) if side in ("south", "north") else (y0, y1)
                back = (height - low.height) / low.slope
                corner = min(a - ends[0], ends[1] - e) + self.half
                why = (
                    "that facade is already a gable end of its roof"
                    if side not in low.eaves
                    else "it is too close to the hip of the roof"
                    if b.roof.type == RoofType.HIP and corner < back
                    else None
                )
            else:
                why = (
                    "a lean-to dormer needs low eaves (the roof below the top storey's ceiling)"
                    if gable.type == "shed"
                    else None
                )
            if why is not None:
                self._skip(path, f"The {gable.type} dormer on {b.key} was not built: {why}")
                continue
            n = sum(1 for o in out if o.box is b and o.side == side) + 1
            key = f"roof:gable:{b.key}:{side}" + (f":{n}" if n > 1 else "")
            out.append(_GableSpan(i, gable, b, side, line, a, e, key, height))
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
            shed = g.gable.type == "shed"
            pg = g.gable.pitch_deg or (self.cfg.shell_dormer_pitch_deg if shed else pm)
            mo = _abs_poly(main).bounds
            depth_main = (mo[3] - mo[1]) if across == "y" else (mo[2] - mo[0])
            width = g.b - g.a
            slope_m = math.tan(math.radians(pm))
            low = self.low.get(g.box.index)
            # A dormer's front wall is `up` higher than the main roof's eaves wall; the main
            # roof reaches its top `back` behind the facade's outer face.
            up = g.height - (low.height if low is not None else self.wall_h)
            back = up / slope_m
            if shed:
                # Rises gently until it meets the main slope, at the ridge at the latest.
                slope_g = min(math.tan(math.radians(pg)), slope_m - up / (depth_main / 2 - over))
                pg = math.floor(math.degrees(math.atan(slope_g)) * 100) / 100
                reach = over + up / (slope_m - math.tan(math.radians(pg)))
            else:
                rise = (width / 2) * math.tan(math.radians(pg))
                # An estimated gable a little higher than the main ridge ends at it.
                top = (depth_main / 2 - over) * slope_m - up
                if 0.6 * rise <= top < rise:
                    pg = math.floor(math.degrees(math.atan(top / (width / 2))) * 100) / 100
                    rise = top
                reach = over + back + rise / slope_m + 0.5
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
                        z=_r(g.height - over * math.tan(math.radians(pg)) + t),
                    ),
                    rotation=Rotation(),
                    material_id=main.material_id,
                    relationships=[],
                    origin=Origin.GENERATED,
                    semantic_key=g.key,
                    dimensions=RoofDimensions(thickness=t, overhang=_r(over)),
                    properties=RoofProperties(
                        roof_type=RoofType.SHED if shed else RoofType.GABLE,
                        outline=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in pts],
                        pitch_deg=float(pg),
                        ridge_axis=("x" if across == "y" else "y") if shed else across,
                        parapet_height=0.0,
                        high_side=_LETTER[_OPPOSITE[g.side]] if shed else None,
                        gable_material_id=skin,
                        cheeks=DormerCheeks(front=_LETTER[g.side], height=_r(up), depth=_r(back))
                        if up > 0.05
                        else None,
                    ),
                )
            )
            for w in under:
                w.carries = g.key
            # The main roof is open where the gable or dormer rises through it: a gable of full
            # height interrupts the eaves, a dormer stands behind them.
            face = g.line + (nx + ny) * self.half
            near = outer if up <= 0.05 else face
            far = face - (nx + ny) * max(NOTCH_INSET, back)
            lo_c, hi_c = sorted((near, far))
            mx, my = main.position.x, main.position.y
            cut = (
                (g.a - mx, lo_c - my, g.b - mx, hi_c - my)
                if across == "y"
                else (lo_c - mx, g.a - my, hi_c - mx, g.b - my)
            )
            x_max = max(p.x for p in main.properties.outline)
            y_max = max(p.y for p in main.properties.outline)
            notch = RoofNotch(
                x0=_r(max(0.0, cut[0])),
                y0=_r(max(0.0, cut[1])),
                x1=_r(min(x_max, cut[2])),
                y1=_r(min(y_max, cut[3])),
            )
            opened = main.model_copy(
                update={
                    "properties": main.properties.model_copy(
                        update={"notches": [*main.properties.notches, notch]}
                    )
                }
            )
            roofs[next(i for i, r in enumerate(roofs) if r.id == main.id)] = opened
            by_key[main.semantic_key] = opened
            self.notes.append(
                f"A {'dormer' if up > 0.05 else 'cross gable'} {width:.1f} m wide rises from the "
                f"{FACADE_OF[g.side].value} facade of {g.box.key}."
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
                (w.owner is b or (self._sunken(w) and w.owner.poly.intersects(b.poly)))  # type: ignore[union-attr]
                and w.side == side
                and w.storey == o.storey
                and _along(w, side) - 1e-6 <= coord <= _along_end(w, side) + 1e-6
            ):
                return w, _param(w, coord)
        return None

    def _sunken(self, w: _Wall) -> bool:
        """An outside wall of a garage at ground level under a raised house: it starts at the
        ground, so there may be a window of the house above the garage door."""
        return (
            bool(self.raised)
            and w.exterior
            and w.storey == 0
            and w.owner is not None
            and (w.owner.garage)
        )

    def _above_the_door(self, w: _Wall, width: float, centre: float, sill: float) -> float | None:
        """The offset of a window above the garage door of a sunken wall; None if not above it."""
        doors = [o for o in self.openings if o.wall is w and o.door == DoorKind.GARAGE]
        start = _r(min(max(centre - width / 2, self.margin), w.length - self.margin - width))
        if not self._sunken(w) or start < self.margin - 1e-6:
            return None
        for o in self.openings:
            if o.wall is not w or o.offset >= start + width or start >= o.offset + o.width:
                continue
            if o not in doors or sill < o.height - self.raised + 0.15:
                return None
        return start

    def _listed(self, w: _Wall) -> bool:
        """True when the picture lists openings on this wall's volume, facade and storey."""
        return any(
            w.owner is not None
            and o.kind not in ("entrance", "garage_door")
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
            if o.kind in ("entrance", "garage_door"):
                continue  # doors()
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
            key = f"window:{w.key}:listed:{i}"
            up = None
            middle = (o.sill_m or 0.0) + (o.height_m or 0.0) / 2
            if o.kind == "window" and middle > w.height:
                up = _HighWindow(i, o, w, centre, key)
                self.high_windows.append(up)
            upper = w.storey > 0
            if o.kind == "glass_door":
                sill = 0.0
                height = o.height_m or (w.height - cfg.glazing_head_margin)
            else:
                sill = o.sill_m if o.sill_m is not None else preset.sill
                height = o.height_m or preset.height
            head = w.height - cfg.glazing_head_margin
            least = self.profile.windows.min_height_m
            height = max(height, least)
            if o.kind == "window" and head - sill < min(height, _LOW_WINDOW):
                # Up in the gable, above the walls: as high as the wall goes, never left out.
                height = max(min(height, _LOW_WINDOW), least)
                sill = max(_r(head - height), 0.0)
            height = min(height, head - sill)
            width = max(o.width_m, self.profile.windows.min_width_m)
            if height < self.profile.windows.min_height_m:
                why = (
                    f"The window on {o.volume} was not built: no height left "
                    "under the storey's head"
                )
                if up is not None:
                    up.missed = why
                else:
                    self._skip(path, why)
                continue
            offset = self._above_the_door(w, width, centre, sill)
            if offset is None:
                offset = self._place(w, width, centre)
            for narrower in (0.85, 0.7, 0.55):  # a little too wide for its place: still there
                slim = _r(max(o.width_m * narrower, self.profile.windows.min_width_m))
                if offset is None and slim < width:
                    offset = self._place(w, slim, centre)
                    width = slim if offset is not None else width
            if offset is None:
                why = (
                    f"The window on {o.volume} was not built: its place on the "
                    f"{o.facade.value} facade is taken or too close to a corner"
                )
                if up is not None:
                    up.missed = why
                else:
                    self._skip(path, why)
                continue
            low = upper and sill < guard
            tall = o.kind == "glass_door" or height >= self.wall_h - cfg.glazing_head_margin - 0.3
            self.openings.append(
                _Opening(
                    key,
                    w,
                    offset,
                    _r(width),
                    _r(height),
                    _r(sill),
                    window_kind=WindowKind.PANORAMIC if tall else WindowKind.CASEMENT,
                    mullions=max(0, math.ceil(width / preset.mullion_spacing) - 1),
                    size_class=WindowStyle.PANORAMIC if tall else self.spec.style.window_style,
                    guard="glass" if low else None,
                    shutters=_hex(o.shutters),
                )
            )

    def gable_windows(self, levels: list[Level], roofs: list[Element]) -> list[Element]:
        """The shown windows above the walls, in the triangle of the gable they are seen in. One
        that finds no room there stays in the wall below it (`listed_windows`)."""
        out: list[Element] = []
        taken: dict[tuple[uuid.UUID, str], list[tuple[float, float]]] = {}
        frame = (
            self.cfg.frame_finishes[self.spec.design.frame_finish]
            if self.spec.design.frame_finish is not None
            else "window_frame"
        )
        preset = self.cfg.window_presets[self.spec.style.window_style]
        for h in self.high_windows:
            placed = None
            for roof in roofs:
                if isinstance(roof, Roof) and roof.level_id == levels[h.wall.storey].id:
                    placed = placed or self._in_gable(h, roof, taken)
            if placed is None:
                if h.missed is not None:
                    self._skip(f"/shell/openings/{h.index}", h.missed)
                continue
            roof, u, width, sill, height = placed
            self.openings = [o for o in self.openings if o.key != h.key]
            out.append(
                Window(
                    id=self.ids(h.key),
                    name=self.name("WN", h.wall.storey),
                    layer=Layer.ARCHITECTURE,
                    level_id=levels[h.wall.storey].id,
                    position=Vec3(x=u, y=0, z=sill),
                    rotation=Rotation(),
                    material_id="glass",
                    relationships=[
                        Relationship(kind=RelationshipKind.HOSTED_BY, target_id=roof.id)
                    ],
                    origin=Origin.GENERATED,
                    semantic_key=h.key,
                    dimensions=WindowDimensions(width=width, height=height),
                    properties=WindowProperties(
                        window_kind=WindowKind.CASEMENT,
                        frame_material_id=frame,
                        mullions=max(0, math.ceil(width / preset.mullion_spacing) - 1),
                        gable_end=_LETTER[h.wall.side or "south"],
                    ),
                )
            )
        return out

    def _in_gable(
        self,
        h: _HighWindow,
        roof: Roof,
        taken: dict[tuple[uuid.UUID, str], list[tuple[float, float]]],
    ) -> tuple[Roof, float, float, float, float] | None:
        """(roof, offset, width, sill, height) of a high window in this roof's gable over its
        wall, a little smaller where the slopes leave less room; None if it is not there."""
        side = h.wall.side
        end = gable_end(roof, _LETTER[side]) if side is not None else None
        if side is None or end is None or roof.properties.role is not None:
            return None
        (cx, cy), (dx, dy) = end.corner, end.direction
        x, y = h.wall.point(h.centre)
        out_of_plane = (x - cx) * dy - (y - cy) * dx  # the corner lies outside the wall's axis
        if abs(out_of_plane + end.overhang + self.half) > 0.05:
            return None
        middle = (x - cx) * dx + (y - cy) * dy
        rules, edge = self.profile.windows, self.cfg.glazing_head_margin
        least = end.headroom(end.overhang) + edge  # above the walls
        shown = max((h.shown.sill_m or 0.0) - roof.position.z, least)
        gone = taken.setdefault((roof.id, side), [])
        # Where it is shown; one marked just beside the peak with no room there goes under it, a
        # little lower if need be.
        places = [(middle, shown)]
        if abs(middle - end.length / 2) <= _NEAR_PEAK:
            places += [(end.length / 2, low) for low in (shown, max(shown - _LOWER, least))]
        for (middle, low), share in itertools.product(places, (1.0, 0.85, 0.7, 0.55)):
            width = _r(max(h.shown.width_m * share, rules.min_width_m))
            a, b = middle - width / 2, middle + width / 2
            room = min(end.headroom(a), end.headroom(b)) - edge - low
            height = _r(min(h.shown.height_m or 1.0, room) - 0.001)
            gap = max(self.clearance, 0.15)
            if height < rules.min_height_m or any(a < q + gap and p - gap < b for p, q in gone):
                continue
            gone.append((a, b))
            return roof, _r(a), width, _r(low), height
        return None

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
            if self._shown_garage_doors(g, g_height):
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
        # A door from each garage into the house (open floors; the room plan places its own).
        d_width, d_height = sizes["door.interior"]
        for w in self.walls:
            if w.exterior or w.owner is None or not w.owner.garage:
                continue
            if self.raised:
                continue  # the garage's floor is lower than the house's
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

    def _shown_garage_doors(self, g: _Box, height: float) -> int:
        """The garage doors where the picture shows them, as wide as it shows them; how many
        were built (none: the usual door is placed instead)."""
        built = 0
        for o in self.shell.openings:
            if o.kind != "garage_door" or o.volume != g.key or o.storey != 0:
                continue
            spot = self._listed_spot(o)
            if spot is None:
                continue
            wall, centre = spot
            width = _r(min(o.width_m, wall.length - 2 * self.margin))
            offset = self._place(wall, width, centre) if width >= 2.0 else None
            if offset is None:
                continue
            built += 1
            self.openings.append(
                _Opening(
                    f"door:garage:{g.key}" + (f":{built}" if built > 1 else ""),
                    wall,
                    offset,
                    width,
                    min(height, self.wall_h - 0.2),
                    door=DoorKind.GARAGE,
                    swing=DoorSwing.SLIDING,
                    material="metal",
                )
            )
        return built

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
                height = min(preset.height, w.height - sill - cfg.glazing_head_margin)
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
                height = min(cfg.ribbon_height, w.height - sill - cfg.glazing_head_margin)
            else:
                sill = 0.0
                height = w.height - cfg.glazing_head_margin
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
        self.design = design
        if self.interior is not None and self.interior.flight is not None:
            (x0, y0, x1, y1), (ux, uy) = self.interior.flight
            # The stair's width lies to the left of its (first flight's) direction.
            start = (x0 if ux > 0 or uy < 0 else x1, y0 if ux > 0 or uy > 0 else y1)
            self.voids[1] = self._to_the_wall((x0, y0, x1, y1))
            self.stairs.append((0, start, math.atan2(uy, ux), self.interior.turns))
            return design
        landing = max(self.profile.stairs.landing_min_depth_m, design.width)
        needed = design.run + 2 * landing
        for k in range(self.storeys - 1):
            if not self._place_flight(k, design):  # nor a half turn
                raise ShellError(
                    "LAYOUT_SHELL_INVALID",
                    "The shell has no place for a stair",
                    [
                        _invalid(
                            "/shell/volumes",
                            f"No stair from storey {k + 1} to {k + 2} fits: it needs "
                            f"about {needed:.1f} x {design.width + 0.4:.1f} m free inside both "
                            "storeys (with a landing at each end), or "
                            f"{design.turn_run + landing:.1f} x {2 * design.width + 0.4:.1f} m to "
                            "turn half way",
                        )
                    ],
                )
        return design

    def _to_the_wall(self, rect: Rect) -> Rect:
        """A stair opening out to the outside walls it stands along."""
        lo_x, lo_y, hi_x, hi_y = self.outlines[1].bounds
        x0, y0, x1, y1 = rect
        return (
            _r(lo_x if x0 - lo_x < 0.3 else x0),
            _r(lo_y if y0 - lo_y < 0.3 else y0),
            _r(hi_x if hi_x - x1 < 0.3 else x1),
            _r(hi_y if hi_y - y1 < 0.3 else y1),
        )

    # --- 7b. rooms inside the shell (S3, layout/interior.py) ---

    def interiors(self) -> list[InteriorPlan]:
        """Room plans for this house as built with open floors, best first: its outside, with
        every window and door, is given."""
        garages = [b.poly for b in self.boxes if b.garage]
        storeys = []
        for s, outline in enumerate(self.outlines):
            shape: BaseGeometry = outline
            if s == 0 and garages:
                shape = _clean(shape.difference(unary_union(garages)))
            if not isinstance(shape, ShapelyPolygon) or shape.interiors:
                return []
            holes = []
            for o in self.openings:
                if o.wall.storey != s or not o.wall.exterior or o.door == DoorKind.GARAGE:
                    continue
                a, b = o.wall.point(o.offset), o.wall.point(o.offset + o.width)
                if shape.exterior.distance(ShapelyPoint(a)) > 0.02:
                    continue  # the garage's own
                low = o.door is None and o.sill < 0.3 and o.height > 1.8
                kind: Literal["window", "glass_door", "entrance"] = (
                    "entrance" if o.door is not None else "glass_door" if low else "window"
                )
                holes.append(Hole(a, b, kind, 0.0 if o.door else o.width * o.height))
            way_in: list[tuple[Point, Point]] = []
            if s == 0 and garages and not any(h.kind == "entrance" for h in holes):
                shared = shape.exterior.intersection(unary_union(garages).buffer(0.005))
                for ln in getattr(shared, "geoms", [shared]):
                    pts = list(ln.simplify(0.01).coords) if isinstance(ln, LineString) else []
                    way_in += [
                        ((_r(a[0]), _r(a[1])), (_r(b[0]), _r(b[1])))
                        for a, b in itertools.pairwise(pts)
                    ]
            storeys.append(Storey(ShapelyPolygon(_ring(shape)), tuple(holes), tuple(way_in)))
        stairs: list[Flight] = []
        given: list[object] = [self.profile.ref, self.cfg.model_dump_json(), self._wants()]
        given += [(s.outline.wkb, s.holes, s.way_in) for s in storeys]
        if self.storeys == 2:
            d = design_stair(self.f2f, self.profile, self.cfg)
            lo = self.outlines[0].buffer(-self.half - 0.02, join_style="mitre")
            hi = self._headroom(1, self.outlines[1].buffer(-self.half - 0.02, join_style="mitre"))
            under = unary_union(garages) if garages else None
            landing = max(self.profile.stairs.landing_min_depth_m, d.width)
            fixed = [o for o in self.openings if o.door is not None and o.wall.exterior]
            given += [lo.wkb, hi.wkb, under.wkb if under is not None else None, d]
            given += [(o.wall.start, o.wall.end, o.offset, o.width) for o in fixed]

            def fits(rect: Rect, run: Point) -> bool:
                return self._flight_fits(0, rect, run, landing, lo, hi, under, doors=fixed)

            def turn_fits(rect: Rect, run: Point) -> bool:
                return self._flight_fits(0, rect, run, landing, lo, hi, under, fixed, turns=True)

            stairs = [
                Flight(d.run, d.width, landing, fits),
                Flight(d.turn_run, 2 * d.width, landing, turn_fits, turns=True),
            ]
        # A preview and its import build the same house: planned once.
        key = hashlib.sha256(repr(given).encode()).hexdigest()
        if key not in _PLANNED:
            plans = plan_interior(storeys, self._wants(), stairs, self.profile, self.cfg)
            while len(_PLANNED) >= 16:
                _PLANNED.pop(next(iter(_PLANNED)), None)
            _PLANNED[key] = plans
        return _PLANNED[key]

    def _wants(self) -> list[Want]:
        """The rooms of the spec by storey: sleeping and bathing upstairs unless it says."""
        out = []
        for i, r in enumerate(self.spec.rooms):
            t = RoomType(r.type.value)
            if t == RoomType.GARAGE:
                continue
            level = r.level
            if level is None:
                level = 1 if t in (RoomType.BEDROOM, RoomType.BATHROOM, RoomType.EN_SUITE) else 0
            name = r.name or default_name(t)
            for n in range(r.count):
                many = r.count > 1
                out.append(
                    Want(
                        f"{r.key}_{n + 1}" if many else r.key,
                        t,
                        f"{name} {n + 1}" if many else name,
                        min(level, self.storeys - 1),
                        f"/rooms/{i}",
                    )
                )
        return out

    def interior_walls(self) -> None:
        for s, storey in enumerate(self.interior.storeys if self.interior else ()):
            for n, (a, b) in enumerate(storey.walls):
                self.walls.append(
                    _Wall(f"wall:rooms:L{s}:{n + 1}", s, a, b, None, None, height=self.wall_h)
                )

    def take_openings(self, other: "_Builder") -> None:
        """The outside openings of the same shell with open floors, and the inside doors."""
        walls = {w.key: w for w in self.walls}
        self.openings = [
            replace(o, wall=walls[o.wall.key]) for o in other.openings if o.wall.exterior
        ]
        if self.interior is None:
            return
        doors = door_sizes(self.cfg, self.profile)
        for s, storey in enumerate(self.interior.storeys):
            kinds = {r.key: r.type for r in storey.rooms}
            for a, b, p, q in storey.doors:
                wet = {kinds[a], kinds[b]} & {RoomType.WC, RoomType.BATHROOM, RoomType.EN_SUITE}
                size = self.cfg.wet_room_door if wet else doors["door.interior"]
                self._inside_door(f"door:{a}:{b}", s, p, q, size)
        if self.raised:
            return  # the garage's floor is lower than the house's
        inside = self.interior.storeys[0].rooms
        flight = self.interior.flight  # no door opens into the stair
        stair = box(*flight[0]).buffer(0.3) if flight is not None else ShapelyPolygon()
        for g in self.boxes:
            shared = [
                w
                for w in self.walls
                if g.garage and w.owner is g and not w.exterior and w.storey == 0
            ]
            spots = []
            for w in shared:
                line = LineString([w.start, w.end])
                for r in inside:
                    part = line.intersection(r.poly.exterior.buffer(0.002)).difference(stair)
                    for ln in getattr(part, "geoms", [part]):
                        if isinstance(ln, LineString) and ln.length > 1.2:
                            rank = _GARAGE_DOOR_TO.get(r.type, 9)
                            ends = (*sorted((x, y) for x, y in ln.coords),)
                            spots.append((rank, -_r(ln.length), w.key, ends[0], ends[-1]))
            for _, _, key, p, q in sorted(spots):
                if self._inside_door(f"door:{key}", 0, p, q, doors["door.interior"]):
                    break

    def _inside_door(
        self, key: str, storey: int, p: Point, q: Point, size: tuple[float, float]
    ) -> bool:
        """An interior door in the wall between `p` and `q`: near one end, so the rest of the
        wall is free for furniture, or wherever it fits."""
        for w in self.walls:
            if w.exterior or w.storey != storey:
                continue
            line = LineString([w.start, w.end])
            if max(line.distance(ShapelyPoint(p)), line.distance(ShapelyPoint(q))) > 0.005:
                continue
            a, b = sorted((math.dist(w.start, p), math.dist(w.start, q)))
            free = w.free(size[0], self.clearance, max(self.clearance, 0.15))
            spans = [(max(a, x), min(b, y)) for x, y in free]
            # 30 cm from a corner where there is room for that.
            spots = [
                min(max(want, x), y - size[0])
                for x, y in spans
                if y - x >= size[0] - 1e-6
                for want in (a + 0.3, b - 0.3 - size[0])
            ]
            if spots:
                offset = _r(min(spots, key=lambda v: (min(v - a, b - size[0] - v), v)))
                w.occupied.append((offset, offset + size[0]))
                self.openings.append(
                    _Opening(key, w, offset, *size, door=DoorKind.INTERIOR, material="wood")
                )
                return True
        return False

    def furniture(self, levels: list[Level], rooms: list[Element]) -> list[Element]:
        """The usual furniture of each room, clear of its doors (layout/furnish.py)."""
        out: list[Element] = []
        if self.interior is None:
            return out
        for s, storey in enumerate(self.interior.storeys):
            made = {r.semantic_key: r for r in rooms if isinstance(r, Room)}
            zones: list[PlanRect] = []
            for o in self.openings:
                if o.door is not None and o.wall.storey == s:
                    a, b = o.wall.point(o.offset), o.wall.point(o.offset + o.width)
                    zones.append(PlanRect(*LineString([a, b]).buffer(1.0, cap_style="flat").bounds))
            if s == 0 and self.interior.flight is not None:
                (fx0, fy0, fx1, fy1), _ = self.interior.flight
                zones.append(PlanRect(fx0 - 0.9, fy0 - 0.9, fx1 + 0.9, fy1 + 0.9))
            items = []
            for r in storey.rooms:
                x0, y0, x1, y1 = max(
                    _rectangles(r.poly), key=lambda q: ((q[2] - q[0]) * (q[3] - q[1]), q)
                )
                here = [z for z in zones if z.x0 < x1 and x0 < z.x1 and z.y0 < y1 and y0 < z.y1]
                mid = (y0 + y1) / 2
                high = sum((z.y0 + z.y1) / 2 > mid for z in here)
                items.append(
                    FurnishRoom(
                        r.key,
                        made[f"room:{r.key}"],
                        PlanRect(x0, y0, x1, y1),
                        r.type,
                        tuple(here),
                        high * 2 > len(here),
                    )
                )
            out += furnish_rooms(levels[s], items, self.ids)
        return out

    def _place_flight(self, k: int, d: StairDesign) -> bool:
        """A straight flight along the inside of an exterior wall of storey `k` whose storey
        above continues over it, with a landing's depth free before and after it on both
        storeys, clear of doors, low windows, garages and the stair void below. The flight runs
        along the wall's own (CCW) direction, so its width (local +y, to the left) points in."""
        inner_lo = self.outlines[k].buffer(-self.half - 0.02, join_style="mitre")
        inner_hi = self._headroom(
            k + 1, self.outlines[k + 1].buffer(-self.half - 0.02, join_style="mitre")
        )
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
                self.stairs.append((k, (_r(p0[0]), _r(p0[1])), math.atan2(uy, ux), False))
                w.occupied.append((_r(t0), _r(t0 + d.run)))  # no window behind the flight
                return True
        return any(
            self._place_free_flight(k, d, inner_lo, inner_hi, garages, landing, turns)
            for turns in (False, True)
        )

    def _headroom(self, storey: int, area: BaseGeometry) -> BaseGeometry:
        """`area` without the strips under low eaves where a person cannot stand."""
        for b in self.boxes:
            low = self.low.get(b.index)
            if low is None or storey != b.hi - 1:
                continue
            strip = (self.profile.stairs.min_headroom_m - low.height) / low.slope - self.half
            for side in low.eaves if strip > 0 else ():
                area = area.difference(_edge(b.rect, side).buffer(strip, cap_style="flat"))
        return area

    def _place_free_flight(
        self,
        k: int,
        d: StairDesign,
        inner_lo: BaseGeometry,
        inner_hi: BaseGeometry,
        garages: BaseGeometry | None,
        landing: float,
        turns: bool = False,
    ) -> bool:
        """No wall takes the flight: it stands free inside both storeys (on a grid, in each of
        the four directions), as near the middle of the storey above as fits; its opening
        is then inside the upper floor, which the rooms split around (`rooms`)."""
        both = inner_lo.intersection(inner_hi)
        if both.is_empty:
            return False
        bx0, by0, bx1, by1 = both.bounds
        cx, cy = both.centroid.x, both.centroid.y
        run, wide = (d.turn_run, 2 * d.width) if turns else (d.run, d.width)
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
                    p1 = (px + ux * run + vx * wide, py + uy * run + vy * wide)
                    rect = (min(px, p1[0]), min(py, p1[1]), max(px, p1[0]), max(py, p1[1]))
                    if not self._flight_fits(
                        k, rect, (ux, uy), landing, inner_lo, inner_hi, garages, turns=turns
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
        self.stairs.append((k, (_r(start[0]), _r(start[1])), yaw, turns))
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
        doors: "list[_Opening] | None" = None,
        *,
        turns: bool = False,
    ) -> bool:
        """The flight inside both storeys, a landing's depth free before its first step on
        storey `k` and after its last on storey `k + 1` (above its start if it turns); clear
        of garages, doors and the opening of the flight below."""
        ux, uy = run
        x0, y0, x1, y1 = rect
        dx, dy = ux * landing, uy * landing
        body = box(*rect)
        # The zones before the start (against the run) and after the end (with it).
        start = box(*_extent((x0, y0, x1, y1), (-dx, -dy), before=True, along=(ux, uy)))
        end = box(*_extent((x0, y0, x1, y1), (dx, dy), before=turns, along=(ux, uy)))
        below = unary_union([body, start])
        if not (inner_lo.contains(below) and inner_hi.contains(body) and inner_hi.contains(end)):
            return False
        if garages is not None and garages.intersection(below).area > 1e-6:
            return False
        if k in self.voids and box(*self.voids[k]).intersection(below).area > 1e-6:
            return False
        if doors is None:
            doors = [o for o in self.openings if o.door is not None]
        return not any(self._near_door(o, below) for o in doors)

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
        for k, start, yaw, turns in self.stairs:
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
                        width=d.width,
                        run_length=d.turn_run if turns else d.run,
                        rise_total=self.f2f,
                        landing_depth=d.turn_landing if turns else None,
                    ),
                    properties=StairProperties(
                        stair_type=StairType.HALF_TURN if turns else StairType.STRAIGHT,
                        risers=d.turn_risers if turns else d.risers,
                        riser_height=d.turn_riser if turns else d.riser,
                        tread_depth=d.turn_tread if turns else d.tread,
                        from_level_id=levels[k].id,
                        to_level_id=levels[k + 1].id,
                    ),
                )
            )
        return out

    def stair_railings(self, levels: list[Level], rooms: dict[int, list[Room]]) -> list[Element]:
        """Railings on the upper floor along the open sides of each stair opening: where a room
        reaches the opening's edge without a wall, except where the stair arrives."""
        out: list[Element] = []
        above = [s for s in sorted(rooms) if s in self.voids]
        for s, room in [(k, r) for k in above for r in rooms[k]]:
            stair = next(e for e in self.stairs if e[0] == s - 1)
            (px, py), yaw, turns = stair[1:]
            assert self.design is not None  # noqa: S101 - a stair was placed
            run = self.design.turn_run if turns else self.design.run
            w = self.design.width
            wide = 2 * w if turns else w
            ux, uy = round(math.cos(yaw)), round(math.sin(yaw))

            def at(along: float, across: float, o: Point = (px, py), u: Point = (ux, uy)) -> Point:
                return (o[0] + u[0] * along - u[1] * across, o[1] + u[1] * along + u[0] * across)

            corners = [at(0, 0), at(run, 0), at(run, wide), at(0, wide)]
            come = LineString([at(0, w), at(0, 2 * w)] if turns else [at(run, 0), at(run, w)])
            floor = _room_poly(room).boundary.buffer(0.005)
            for a, b in itertools.pairwise([*corners, corners[0]]):
                side = LineString([a, b])
                free = side.intersection(floor).difference(come.buffer(0.01, cap_style="flat"))
                for part in getattr(free, "geoms", [free]):
                    if part.length < 0.3:
                        continue
                    p, q = part.coords[0], part.coords[-1]
                    if side.project(ShapelyPoint(p)) > side.project(ShapelyPoint(q)):
                        p, q = q, p
                    long = math.dist(p, q)
                    # On the floor, just outside the opening (its sides run counter-clockwise).
                    ox, oy = (q[1] - p[1]) / long * 0.03, -(q[0] - p[0]) / long * 0.03
                    n = sum(e.semantic_key.startswith(f"railing:stair_void:{s}:") for e in out)
                    key = f"railing:stair_void:{s}:{n}"
                    out.append(
                        Railing(
                            id=self.ids(key),
                            name="Stair opening railing",
                            layer=Layer.ARCHITECTURE,
                            level_id=levels[s].id,
                            position=Vec3(x=_r(p[0] + ox), y=_r(p[1] + oy), z=0),
                            rotation=Rotation(z=math.atan2(q[1] - p[1], q[0] - p[0])),
                            material_id="metal",
                            relationships=[
                                Relationship(kind=RelationshipKind.LOCATED_IN, target_id=room.id)
                            ],
                            origin=Origin.GENERATED,
                            semantic_key=key,
                            dimensions=RailingDimensions(
                                length=_r(long), height=self.cfg.stair_railing_height
                            ),
                            properties=RailingProperties(
                                railing_kind=RailingKind.BARS,
                                rise=0,
                                post_spacing=self.cfg.railing_post_spacing,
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
                            "Garage" if g.key == "garage" else f"Garage {g.key}",
                            s,
                            g.poly,
                            RoomType.GARAGE,
                            Zone.SERVICE,
                            levels,
                        )
                    )
                if garages:
                    shape = _clean(shape.difference(unary_union([g.poly for g in garages])))
            if self.interior is not None:
                for r in self.interior.storeys[s].rooms:
                    made = self._room(
                        f"room:{r.key}", r.name, s, r.poly, r.type, room_zone(r.type), levels
                    )
                    if r.key.endswith(":hall"):
                        open_rooms.setdefault(s, []).append(made)
                    out.append(made)
                continue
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
        lower = self.raised if room_type == RoomType.GARAGE else 0.0
        return Room(
            id=self.ids(key),
            name=name,
            layer=Layer.ARCHITECTURE,
            level_id=levels[s].id,
            position=Vec3(x=ox, y=oy, z=-lower),
            rotation=Rotation(),
            material_id="floor",
            relationships=[],
            origin=Origin.GENERATED,
            semantic_key=key,
            dimensions=RoomDimensions(
                area=shape.area, perimeter=shape.length, height=_r(self.wall_h + lower)
            ),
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
                    position=Vec3(
                        x=w.start[0], y=w.start[1], z=-self.raised if self._sunken(w) else 0
                    ),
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
                    )
                    + [
                        Relationship(kind=RelationshipKind.SUPPORTS, target_id=self.ids(k))
                        for k in dict.fromkeys(self.alias.get(k, k) for k in w.carries_too)
                        if k != carries
                    ],
                    origin=Origin.GENERATED,
                    semantic_key=w.key,
                    dimensions=WallDimensions(
                        length=_r(w.length),
                        thickness=cfg.exterior_wall_thickness
                        if w.exterior
                        else cfg.interior_wall_thickness,
                        height=_r(w.height + (self.raised if self._sunken(w) else 0.0)),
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
                    position=Vec3(
                        x=o.offset,
                        y=0,
                        z=_r(o.sill + (self.raised if self._sunken(o.wall) else 0.0)),
                    ),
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
                        shutter_color=o.shutters,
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
    height: float  # of the facade wall under it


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
                    "outside (balconies and terraces are not built yet)",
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
    interior: InteriorPlan | None = None,
    outside: "_Builder | None" = None,
) -> tuple["_Builder", BuildingModel]:
    b = _Builder(spec, shell, profile, config, ids)
    b.interior = interior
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
    b.interior_walls()
    b.junctions()
    b.reserve_chimneys()
    b.doors()
    b.listed_windows()
    stair = b.stairs_plan()
    if outside is None:
        b.windows()
    else:
        b.take_openings(outside)
    rooms, open_rooms = b.rooms(levels)
    elements: list[Element] = [*rooms]
    roofs = b.roof_elements(levels)
    roofs += b.gable_elements(levels, roofs)
    elements += b.gable_windows(levels, roofs)
    elements += b.wall_elements(levels, rooms)
    elements += b.opening_elements(levels, rooms)
    elements += b.slabs(levels)
    elements += b.stair_elements(stair, levels, open_rooms)
    elements += b.stair_railings(levels, open_rooms)
    elements += b.furniture(levels, rooms)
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


def _with_rooms(
    spec: BuildingSpecification,
    shell: Shell,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    ids: Ids,
    seed: int,
    materials: list[str] | None,
    design: DesignRecord | None,
) -> tuple["_Builder", BuildingModel]:
    """The shell with rooms inside (S3): built with open floors first, which decides the whole
    outside; then the best room plan that is valid and reachable. Without one the floors stay
    open, and it is said."""
    b, model = _assemble(spec, shell, profile, config, ids, seed, materials, design)
    if not config.shell_rooms:
        return b, model
    why = "no arrangement of rooms fits between its windows, doors and stairs"
    if b.storeys > 2:
        why = "rooms are planned for houses of one or two storeys so far"
    for plan in b.interiors() if b.storeys <= 2 else []:
        try:
            got = _assemble(spec, shell, profile, config, ids, seed, materials, design, plan, b)
        except ShellError as exc:
            why = exc.issues[0].message if exc.issues else exc.message
            continue
        lost = [i for i in validate_model(got[1]) if i.code == "ROOM_UNREACHABLE"]
        if lost:
            why = lost[0].message
            continue
        for floor in range(b.storeys):
            out = [w for w in plan.missing if w.storey == floor]
            if out:
                got[0].warnings.append(
                    Issue(
                        severity="warning",
                        code="LAYOUT_SHELL_ROOM_SKIPPED",
                        path=out[0].path,
                        message=f"No good place on floor {floor + 1} between the windows and the "
                        f"stairs for: {', '.join(w.name for w in out)}",
                    )
                )
        return got
    b.warnings.append(
        Issue(
            severity="warning",
            code="LAYOUT_SHELL_ROOM_SKIPPED",
            path="/rooms",
            message=f"The floors were left open, without rooms: {why}",
        )
    )
    return b, model


def _beside_the_house(shell: Shell) -> tuple[Shell, list[str]]:
    """The shell with every garage that reaches under the house cut back to the part beside it
    (a garage with too little left stays out), and which garages those are."""
    houses = [v for v in shell.volumes if not v.garage and v.base_storey == 0]
    moved: list[str] = []
    gone: set[str] = set()
    volumes = []
    for g in shell.volumes:
        if g.garage:
            for h in houses:
                x0, x1 = g.x_m, g.x_m + g.width_m
                h0, h1 = h.x_m, h.x_m + h.width_m
                deep = min(g.y_m + g.depth_m, h.y_m + h.depth_m) - max(g.y_m, h.y_m)
                if min(x1, h1) - max(x0, h0) <= 0.01 or deep <= 0.01:
                    continue
                moved += [g.key] if g.key not in moved else []
                x0, x1 = max(((x0, min(x1, h0)), (max(x0, h1), x1)), key=lambda e: e[1] - e[0])
                if x1 - x0 < 2.4:
                    gone.add(g.key)
                    break
                g = g.model_copy(update={"x_m": x0, "width_m": x1 - x0})
        if g.key not in gone:
            volumes.append(g)

    def kept[T: RoofBand | ShellFace | CrossGable | ShellChimney | ShellOpening](
        parts: list[T],
    ) -> list[T]:
        return [p for p in parts if p.volume not in gone]

    update = {
        "volumes": volumes,
        "bands": kept(shell.bands),
        "faces": kept(shell.faces),
        "gables": kept(shell.gables),
        "chimneys": kept(shell.chimneys),
        "openings": [
            o for o in kept(shell.openings) if o.kind != "garage_door" or o.volume not in moved
        ],
    }
    return shell.model_copy(update=update), moved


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
    shell = with_street_gables(shell)
    materials = list(material_ids) if material_ids is not None else None
    ids = Ids(id_namespace, previous_ids)
    try:
        b, model = _with_rooms(spec, shell, profile, config, ids, seed, materials, design)
    except ShellError as exc:
        if shell.raised_m is not None:
            result = build_shell(
                spec.model_copy(update={"shell": shell.model_copy(update={"raised_m": None})}),
                profile,
                config,
                id_namespace=id_namespace,
                seed=seed,
                previous_ids=previous_ids,
                material_ids=materials,
                design=design,
            )
            why = exc.issues[0].message if exc.issues else exc.message
            result.warnings.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_SHELL_PART_SKIPPED",
                    path="/shell/raised_m",
                    message=f"The house was built on the ground, not raised: {why}",
                )
            )
            return result
        lowered = [v.key for v in shell.volumes if v.roof.eaves_m is not None]
        if lowered:
            # Low eaves take headroom (a stair may have no place): full walls instead.
            volumes = [
                v.model_copy(update={"roof": v.roof.model_copy(update={"eaves_m": None})})
                for v in shell.volumes
            ]
            full = shell.model_copy(update={"volumes": volumes})
            result = build_shell(
                spec.model_copy(update={"shell": full}),
                profile,
                config,
                id_namespace=id_namespace,
                seed=seed,
                previous_ids=previous_ids,
                material_ids=materials,
                design=design,
            )
            why = exc.issues[0].message if exc.issues else exc.message
            result.warnings.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_SHELL_PART_SKIPPED",
                    path="/shell/volumes",
                    message=f"The low eaves of {', '.join(lowered)} were not built, the walls "
                    f"have full height: with them the house is not valid ({why})",
                )
            )
            return result
        beside, moved = _beside_the_house(shell)
        if moved:
            result = build_shell(
                spec.model_copy(update={"shell": beside}),
                profile,
                config,
                id_namespace=id_namespace,
                seed=seed,
                previous_ids=previous_ids,
                material_ids=materials,
                design=design,
            )
            why = exc.issues[0].message if exc.issues else exc.message
            result.warnings.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_SHELL_PART_SKIPPED",
                    path="/shell/volumes",
                    message=f"{', '.join(moved)} was built beside the house, not reaching under "
                    f"it: with that the house is not valid ({why})",
                )
            )
            return result
        details = bool(shell.gables or shell.chimneys or shell.openings)
        if exc.code not in ("LAYOUT_INVALID", "LAYOUT_SHELL_INVALID") or not details:
            raise
        # Cross gables, chimneys and the picture's own openings are details: the shell is kept
        # without them, and why (the volumes themselves are never changed).
        bare = shell.model_copy(update={"gables": [], "chimneys": [], "openings": []})
        b, model = _with_rooms(spec, bare, profile, config, ids, seed, materials, design)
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
    if b.raised:
        up = raise_house(result.model, b.raised, profile, config, id_namespace)
        result.model = up.model
        result.notes += up.notes
        result.warnings += up.warnings
    footprint = b.outlines[0].area
    result.notes.insert(
        0,
        f"Built shell-first ({SHELL_VERSION}): {len(b.boxes)} volume"
        f"{'s' if len(b.boxes) != 1 else ''}, {b.storeys} storey"
        f"{'s' if b.storeys != 1 else ''}, footprint {footprint:.0f} m². "
        + (
            f"{sum(len(s.rooms) for s in b.interior.storeys)} rooms were planned inside it."
            if b.interior is not None
            else "The floors are open, without rooms."
        ),
    )
    return result
