"""Steps 7-9 — build BuildingModel elements from the regions of a planned candidate.

Everything positional is decided here from the plan; nothing is random. Element ids are
uuid5(id_namespace, semantic_key) unless the caller supplies ids of a previous model for the same
semantic keys (ID stability across regeneration, docs/building-model.md §7).
"""

import itertools
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from shapely import Point as ShapelyPoint
from shapely import Polygon as ShapelyPolygon
from shapely import box, unary_union
from shapely.geometry.polygon import orient

from app.modules.building.composition import facade_zone_requests
from app.modules.building.design import (
    DesignRecord,
    DesignSystemSnapshot,
    finishes_of,
    furniture_substitution,
    resolve_window_preferences,
)
from app.modules.building.elements import (
    Door,
    DoorDimensions,
    DoorProperties,
    Element,
    Railing,
    RailingDimensions,
    RailingProperties,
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
    RailingKind,
    RelationshipKind,
    RoofType,
    RoomType,
    SlabKind,
    StairType,
    WallKind,
    WindowKind,
)
from app.modules.building.facades import PLAN_SIDE, facade_of_normal
from app.modules.building.geometry import Point, segment_overlap_length
from app.modules.building.hosting import free_intervals, junction_zones
from app.modules.building.model import (
    SCHEMA_VERSION,
    BuildingInfo,
    BuildingModel,
    Level,
    ModelMetadata,
)
from app.modules.building.primitives import EPS, Rotation, Vec2, Vec3
from app.modules.building.specification import (
    ArchitecturalStyle,
    BuildingSpecification,
    DesignPriority,
    FinishLevel,
    WindowStyle,
)
from app.modules.building.types import (
    AssemblySnapshot,
    DoorTypeParams,
    RailingTypeParams,
    StairTypeParams,
    TypeSet,
    TypeSnapshot,
    WindowTypeParams,
)
from app.modules.layout.bays import Bays, facade_lines
from app.modules.layout.config import LayoutConfig
from app.modules.layout.furnish import furnish
from app.modules.layout.plan import (
    Rect,
    Region,
    Segment,
    core_faces,
    envelope,
    lane_faces,
    rnd,
)
from app.modules.layout.program import HABITABLE, WET
from app.modules.layout.regions import (
    LevelRegions,
    PlanLayout,
    derive_interior_walls,
    facade_span,
    shared_edges,
    subtract_open,
)
from app.modules.rules.profile import BuildingRulesProfile

HALF_PI = math.pi / 2
FLOORS: dict[RoomType, str] = {
    RoomType.BEDROOM: "parquet",
    RoomType.LIVING: "parquet",
    RoomType.DINING: "parquet",
    RoomType.STUDY: "parquet",
    RoomType.OPEN_KITCHEN_LIVING: "parquet",
    RoomType.WALK_IN_CLOSET: "parquet",
    RoomType.CORRIDOR: "parquet",
    RoomType.KITCHEN: "tile",
    RoomType.BATHROOM: "tile",
    RoomType.EN_SUITE: "tile",
    RoomType.WC: "tile",
    RoomType.LAUNDRY: "tile",
    RoomType.ENTRANCE: "tile",
    RoomType.GARAGE: "concrete",
    RoomType.BALCONY: "decking",
    RoomType.TERRACE: "decking",
}
TILED_WALLS = frozenset({RoomType.BATHROOM, RoomType.EN_SUITE, RoomType.WC, RoomType.LAUNDRY})
SERVICE_WINDOWS = frozenset(
    {RoomType.BATHROOM, RoomType.EN_SUITE, RoomType.WC, RoomType.LAUNDRY, RoomType.UTILITY}
)
NO_CORRIDOR_DOOR = frozenset({RoomType.CORRIDOR, RoomType.ENTRANCE, RoomType.STAIRCASE})


class BuildError(Exception):
    """The candidate cannot be turned into a model (e.g. no room for a door)."""


class Ids:
    def __init__(self, namespace: uuid.UUID, previous: Mapping[str, uuid.UUID] | None) -> None:
        self.namespace = namespace
        self.previous = dict(previous or {})

    def __call__(self, semantic_key: str) -> uuid.UUID:
        return self.previous.get(semantic_key) or uuid.uuid5(self.namespace, semantic_key)


DOOR_ROLE = {
    DoorKind.ENTRANCE: "door.entrance",
    DoorKind.INTERIOR: "door.interior",
    DoorKind.SLIDING: "door.sliding",
    DoorKind.GARAGE: "door.garage",
}
WINDOW_STYLE_ROLE = {
    WindowStyle.STANDARD: "window.standard",
    WindowStyle.LARGE: "window.large",
    WindowStyle.PANORAMIC: "window.panoramic",
}


def door_sizes(config: LayoutConfig, rules: BuildingRulesProfile) -> dict[str, tuple[float, float]]:
    """Design size (width, height) of each door role: the configured (or typed) size raised to
    the rules minimum where the profile has one. `door.garage`: (width per car, height)."""
    d = rules.doors
    return {
        "door.entrance": (
            max(config.entrance_door[0], d.entrance.min_width_m),
            max(config.entrance_door[1], d.entrance.min_height_m),
        ),
        "door.interior": (
            max(config.interior_door[0], d.interior.min_width_m),
            max(config.interior_door[1], d.interior.min_height_m),
        ),
        "door.wet_room": (
            max(config.wet_room_door[0], d.bathroom.min_width_m),
            max(config.wet_room_door[1], d.bathroom.min_height_m),
        ),
        "door.sliding": config.sliding_door,
        "door.garage": (
            max(config.garage_door_width_per_car, d.garage.min_width_per_car_m),
            max(config.garage_door_height, d.garage.min_height_m),
        ),
    }


@dataclass
class WallPlan:
    key: str
    name: str
    level: int
    start: Point
    end: Point
    kind: WallKind
    thickness: float
    material: str
    left: str
    right: str
    supports: list[str] = field(default_factory=list)
    right_color: str | None = None  # display color of the right (exterior) face, K3
    occupied: list[tuple[float, float]] = field(default_factory=list)
    # Where other walls join or cross this one (building.hosting.junction_zones); openings
    # stay out of them. Set once all walls of the level exist.
    junctions: list[tuple[float, float]] = field(default_factory=list)

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)

    @property
    def horizontal(self) -> bool:
        return abs(self.end[1] - self.start[1]) < 1e-6

    @property
    def coord(self) -> float:
        return self.start[1] if self.horizontal else self.start[0]

    def param(self, a: float) -> float:
        """Distance from the wall start of the point at plan coordinate `a` along its line."""
        s, e = (self.start[0], self.end[0]) if self.horizontal else (self.start[1], self.end[1])
        return (a - s) if e >= s else (s - a)

    def covers(self, seg: Segment) -> bool:
        if (seg.orientation == "h") != self.horizontal or abs(seg.coord - self.coord) > 1e-6:
            return False
        lo, hi = sorted((self.param(seg.a0), self.param(seg.a1)))
        return lo >= -1e-6 and hi <= self.length + 1e-6

    def place(
        self,
        seg: Segment,
        width: float,
        *,
        margin: float,
        prefer: Literal["center", "low", "high"] = "center",
        gap: float = 0.15,
        center: float | None = None,
    ) -> float | None:
        """Offset of an opening of `width` within `seg` (plan coordinates along the wall),
        keeping `gap` from existing openings and clear of wall junctions (the same interval
        arithmetic the geometric checks validate with). `low`/`high` prefer the smaller/larger
        plan coordinate; `center` (a plan coordinate) centres the opening there when free."""
        p0, p1 = self.param(seg.a0), self.param(seg.a1)
        lo, hi = max(min(p0, p1) + margin, 0.0), min(max(p0, p1) - margin, self.length)
        if hi - lo < width - 1e-6:
            return None
        free = free_intervals(free_intervals([(lo, hi)], self.occupied, gap), self.junctions)
        fits = [(f0, f1) for f0, f1 in free if f1 - f0 >= width - 1e-6]
        if not fits:
            return None
        increasing = self.param(seg.a1) >= self.param(seg.a0)
        if center is not None:  # a plan coordinate to centre on (facade axes, V3)
            want = self.param(center) - width / 2
        elif prefer == "center":
            want = (lo + hi - width) / 2
        else:
            at_low_param = (prefer == "low") == increasing
            want = lo if at_low_param else hi - width
        best = min(
            (min(max(want, f0), f1 - width) for f0, f1 in fits),
            key=lambda s: (abs(s - want), s),
        )
        start = round(best, 3)
        self.occupied.append((start, start + width))
        return start


@dataclass
class _Context:
    plan: PlanLayout
    spec: BuildingSpecification
    profile: BuildingRulesProfile
    config: LayoutConfig
    ids: Ids
    seed: int
    walls: list[WallPlan] = field(default_factory=list)
    elements: list[Element] = field(default_factory=list)
    level_ids: list[uuid.UUID] = field(default_factory=list)
    room_polys: dict[tuple[int, str], ShapelyPolygon] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)
    swing: int = 0
    design: DesignRecord | None = None  # effective design (K3); None = generic, no intent

    @property
    def system(self) -> DesignSystemSnapshot | None:
        return self.design.design_system if self.design is not None else None

    @property
    def facade_color(self) -> str | None:
        return self.design.facade_color.hex if self.design and self.design.facade_color else None

    def next_name(self, prefix: str, level: int) -> str:
        key = f"{prefix}{level + 1}"
        self.counters[key] = self.counters.get(key, 0) + 1
        return f"{prefix}{level + 1}-{self.counters[key]:02d}"

    @property
    def wall_height(self) -> float:
        return rnd(self.spec.targets.floor_to_floor_height_m - self.config.floor_slab_thickness)


def region_polygon(region: Region) -> list[Point]:
    """CCW boundary of the union of a region's rectangles, starting at its lowest-left vertex."""
    shape = unary_union([box(r.x0, r.y0, r.x1, r.y1) for r in region.rects])
    if not isinstance(shape, ShapelyPolygon) or len(shape.interiors) > 0:
        raise BuildError(f"{region.name}: region is not a simple polygon")
    shape = orient(shape, sign=1.0)
    pts = [(rnd(x), rnd(y)) for x, y in list(shape.exterior.coords)[:-1]]
    # Drop collinear vertices (unions keep the rectangles' corners), then start at min (y, x).
    clean: list[Point] = []
    n = len(pts)
    for i in range(n):
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-9:
            clean.append(b)
    start = min(range(len(clean)), key=lambda i: (clean[i][1], clean[i][0]))
    return clean[start:] + clean[:start]


def _rel(kind: RelationshipKind, target: uuid.UUID) -> Relationship:
    return Relationship(kind=kind, target_id=target)


# --- walls --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FacadeZones:
    """Visible facade finishes of a generated house (V3, LayoutConfig.facade_zoning)."""

    style: ArchitecturalStyle
    main: str  # finish of every exterior wall not in a zone below
    plinth: str | None  # ground storey of multi-storey houses
    accent: str | None  # the garage volume

    def describe(self, has_garage: bool) -> str | None:
        def name(material: str) -> str:
            return material.replace("_", " ")

        parts = []
        if self.plinth:
            parts.append(
                f"ground storey in {name(self.plinth)}, upper storeys in {name(self.main)}"
            )
        if self.accent and has_garage:
            parts.append(f"garage clad in {name(self.accent)}")
        if not parts:
            return None
        return f"Facade zoning ({self.style.value}): " + "; ".join(parts) + "."


def facade_zones(
    spec: BuildingSpecification,
    system: DesignSystemSnapshot | None,
    config: LayoutConfig,
    storeys: int,
    color: str | None,
) -> FacadeZones:
    """Main facade finish plus the style's zones. A requested facade color covers the whole
    facade, so it disables zoning; a zone equal to the main finish is no zone."""
    style = system.style_tags[0] if system is not None else spec.style.architectural_style
    main = config.facade_finishes[spec.style.facade_material]
    rule = config.facade_zoning.get(style)
    if color is not None or rule is None:
        return FacadeZones(style, main, None, None)
    plinth = rule.plinth if storeys > 1 and rule.plinth != main else None
    accent = rule.accent if rule.accent != main else None
    return FacadeZones(style, main, plinth, accent)


_SIDE_OF: dict[str, str] = {"front": "S", "rear": "N", "left": "W", "right": "E"}


def requested_finish(
    spec: BuildingSpecification, config: LayoutConfig, level: int, side: str, main: str
) -> str:
    """Facade finish of the exterior wall on `side` (S/E/N/W, possibly suffixed) of storey
    `level` under design.facade_finishes (1.3.0): the last zone that covers it, else `main`."""
    finish = main
    letter = side[:1]
    for zone in facade_zone_requests(spec):
        if zone.storeys == "ground" and level != 0:
            continue
        if zone.storeys == "upper" and level == 0:
            continue
        if zone.facades and letter not in {_SIDE_OF[str(f)] for f in zone.facades}:
            continue
        finish = config.facade_zone_finishes[zone.finish]
    return finish


def _walls(ctx: _Context) -> None:
    sk, cfg = ctx.plan.skeleton, ctx.config
    facade = cfg.facade_materials[ctx.spec.style.facade_material]
    color = ctx.facade_color  # appearance only: the facade material is unchanged
    finishes = finishes_of(ctx.system)
    top = sk.storeys - 1
    pitched = ctx.spec.style.roof.type != RoofType.FLAT
    zones = facade_zones(ctx.spec, ctx.system, cfg, sk.storeys, color)
    requested = facade_zone_requests(ctx.spec)
    for lv in range(sk.storeys):
        face = zones.plinth if lv == 0 and zones.plinth else zones.main
        for side, start, end, roof in envelope(sk, pitched):
            right, right_color = face, color
            if requested:
                right = requested_finish(ctx.spec, cfg, lv, side, zones.main)
                # A requested colour tints the main finish only, never a clad zone.
                right_color = color if right == zones.main else None
            ctx.walls.append(
                WallPlan(
                    key=f"wall:ext:L{lv}:{side}",
                    name=ctx.next_name("W", lv),
                    level=lv,
                    start=start,
                    end=end,
                    kind=WallKind.EXTERIOR,
                    thickness=cfg.exterior_wall_thickness,
                    material=facade,
                    left=finishes.interior_wall,
                    right=right,
                    supports=[f"slab:L{lv + 1}"] if lv < top else [roof],
                    right_color=right_color,
                )
            )
        if lv == 0 and ctx.plan.garage is not None:
            g = ctx.plan.garage
            half = cfg.exterior_wall_thickness / 2
            if sk.garage_side == "west":  # ends stop at the house wall's outer face
                loop = [
                    ("S", (g.x0, 0.0), (-half, 0.0)),
                    ("N", (-half, g.y1), (g.x0, g.y1)),
                    ("W", (g.x0, g.y1), (g.x0, 0.0)),
                ]
            else:
                loop = [
                    ("S", (sk.W + half, 0.0), (g.x1, 0.0)),
                    ("E", (g.x1, 0.0), (g.x1, g.y1)),
                    ("N", (g.x1, g.y1), (sk.W + half, g.y1)),
                ]
            for side, start, end in loop:
                ctx.walls.append(
                    WallPlan(
                        key=f"wall:garage:{side}",
                        name=ctx.next_name("W", 0),
                        level=0,
                        start=(rnd(start[0]), rnd(start[1])),
                        end=(rnd(end[0]), rnd(end[1])),
                        kind=WallKind.EXTERIOR,
                        thickness=cfg.exterior_wall_thickness,
                        material=facade,
                        left=finishes.interior_wall,
                        right=zones.accent or face,
                        supports=["roof:garage"],
                        right_color=color,
                    )
                )
        level = ctx.plan.levels[lv]
        types = {r.key: r.room_type for r in level.regions}
        seen: dict[str, int] = {}
        for run in derive_interior_walls(level, sk.W, sk.depth_total):
            lo_key, hi_key, _ = max(run.pieces, key=lambda p: (p[2], p[0], p[1]))
            base = f"wall:L{lv}:{lo_key}|{hi_key}"
            seen[base] = seen.get(base, 0) + 1
            key = base if seen[base] == 1 else f"{base}:{seen[base]}"

            # A face is tiled only if every room it faces along the run is a wet room.
            low_tile = all(types.get(p[0]) in TILED_WALLS for p in run.pieces)
            high_tile = all(types.get(p[1]) in TILED_WALLS for p in run.pieces)
            if run.orientation == "h":
                start, end = (run.a0, run.coord), (run.a1, run.coord)
                left_tile, right_tile = high_tile, low_tile  # left = north = high side
            else:
                start, end = (run.coord, run.a0), (run.coord, run.a1)
                left_tile, right_tile = low_tile, high_tile  # left = west = low side
            ctx.walls.append(
                WallPlan(
                    key=key,
                    name=ctx.next_name("W", lv),
                    level=lv,
                    start=(rnd(start[0]), rnd(start[1])),
                    end=(rnd(end[0]), rnd(end[1])),
                    kind=WallKind.INTERIOR,
                    thickness=cfg.interior_wall_thickness,
                    material="interior_wall",
                    left=finishes.wet_wall if left_tile else finishes.interior_wall,
                    right=finishes.wet_wall if right_tile else finishes.interior_wall,
                )
            )


def _junctions(ctx: _Context) -> None:
    for w in ctx.walls:
        w.junctions = junction_zones(
            (w.start, w.end),
            (-w.thickness / 2, w.thickness / 2),
            [
                ((o.start, o.end), o.thickness)
                for o in ctx.walls
                if o.level == w.level and o is not w
            ],
        )


def _wall_on(ctx: _Context, level: int, seg: Segment) -> WallPlan:
    for w in ctx.walls:
        if w.level == level and w.covers(seg):
            return w
    raise BuildError(f"No wall along {seg} on floor {level + 1}")


# --- openings -----------------------------------------------------------------------------------


@dataclass
class _Door:
    key: str
    wall: WallPlan
    offset: float
    width: float
    height: float
    kind: DoorKind
    swing: DoorSwing
    material: str
    role: str  # type role (building/types.py TYPE_ROLES)


@dataclass
class _Window:
    key: str
    wall: WallPlan
    offset: float
    width: float
    height: float
    sill: float
    kind: WindowKind
    mullions: int
    role: str  # type role (building/types.py TYPE_ROLES)
    size_class: WindowStyle | None = None  # main windows of habitable rooms (K3)


def _openings(ctx: _Context) -> tuple[list[_Door], list[_Window]]:
    sk, cfg, rules = ctx.plan.skeleton, ctx.config, ctx.profile
    doors: list[_Door] = []
    windows: list[_Window] = []

    def door(
        key: str,
        level: int,
        seg: Segment,
        size: tuple[float, float],
        kind: DoorKind,
        swing: DoorSwing | None,
        material: str,
        *,
        min_width: float,
        prefer: Literal["center", "low", "high"] = "center",
        margin: float | None = None,
        role: str | None = None,
        axes: Sequence[float] = (),
    ) -> None:
        wall = _wall_on(ctx, level, seg)
        if size[1] > ctx.wall_height + 1e-6:  # guaranteed by engine.opening_fit_issues
            raise BuildError(f"Door {key} ({size[1]} m) is taller than the walls")
        margin = cfg.door_margin if margin is None else margin
        width = size[0]
        offset = None
        # Facade grid (V4): stand under a window axis of the storey above, at full width only.
        mid = (seg.a0 + seg.a1) / 2
        for axis in sorted(axes, key=lambda a: (abs(a - mid), a)):
            offset = wall.place(seg, width, margin=margin, center=axis)
            if offset is not None and abs(wall.param(axis) - (offset + width / 2)) <= 1e-3:
                break
            if offset is not None:
                wall.occupied.pop()
            offset = None
        if offset is None:
            offset = wall.place(seg, width, margin=margin, prefer=prefer)
        if offset is None and min_width < width:
            width = min_width
            offset = wall.place(seg, width, margin=margin, prefer=prefer)
        if offset is None:
            raise BuildError(f"No room for door {key}")
        if swing is None:
            ctx.swing += 1
            swing = DoorSwing.LEFT if ctx.swing % 2 else DoorSwing.RIGHT
        doors.append(
            _Door(key, wall, offset, width, size[1], kind, swing, material, role or DOOR_ROLE[kind])
        )

    sizes = door_sizes(cfg, rules)
    entrance, interior, wet = sizes["door.entrance"], sizes["door.interior"], sizes["door.wet_room"]
    core_mid = (sk.group_x0 + sk.group_x1) / 2

    # Front door, in the hall part (not in front of the stair lanes).
    door(
        "door:front",
        0,
        Segment("h", 0.0, sk.hall_x0, sk.hall_x1),
        entrance,
        DoorKind.ENTRANCE,
        DoorSwing.LEFT,
        "wood_dark",
        min_width=rules.doors.entrance.min_width_m,
        margin=0.25,
    )

    for level in ctx.plan.levels:
        lv = level.index
        corridor = level.get(f"corridor_{lv}")
        if corridor is None:
            raise BuildError(f"Floor {lv + 1} has no corridor")
        for region in level.regions:
            if (
                region.kind != "room"
                or not region.inside
                or region.request is None
                or region.room_type in NO_CORRIDOR_DOOR
            ):
                continue
            req = region.request
            target = corridor
            if req.serves is not None:
                owner = level.get(req.serves)
                if owner is not None:
                    target = owner
            edges, open_length = subtract_open(shared_edges(region, target), level.open_edges)
            if open_length >= 0.9:
                continue  # open to the corridor (open plan): no door needed
            if not edges and target is corridor and lv == 0:
                hall = level.get("hall_0")
                target = hall if hall is not None else corridor
                edges, _ = subtract_open(shared_edges(region, target), level.open_edges)
            if not edges:
                raise BuildError(f"{region.name} cannot be reached from the corridor")
            seg = max(edges, key=lambda e: (e.length, -e.a0))
            is_wet = region.room_type in WET
            # Doors sit at the end of the wall nearer the stair core (shorter walks, and the
            # rest of the wall stays free for furniture); side doors (en-suites) are centered.
            prefer: Literal["center", "low", "high"] = (
                "low" if (seg.a0 + seg.a1) / 2 > core_mid else "high"
            )
            if seg.orientation == "v":
                prefer = "center"
            door(
                f"door:{region.key}",
                lv,
                seg,
                wet if is_wet else interior,
                DoorKind.INTERIOR,
                None,
                "wood",
                min_width=rules.doors.bathroom.min_width_m
                if is_wet
                else rules.doors.interior.min_width_m,
                prefer=prefer,
                role="door.wet_room" if is_wet else "door.interior",
            )

    if ctx.plan.garage is not None:
        g = ctx.plan.garage
        x = 0.0 if sk.garage_side == "west" else sk.W
        door(
            "door:garage_house",
            0,
            Segment("v", x, sk.Ds, rnd(sk.Ds + sk.C)),
            interior,
            DoorKind.INTERIOR,
            None,
            "wood",
            min_width=rules.doors.interior.min_width_m,
            margin=0.15,
        )
        cars = ctx.spec.features.garage.cars if ctx.spec.features.garage else 1
        per_car, garage_height = sizes["door.garage"]
        width = min(cars * per_car, g.w - 0.3 - 2 * 0.3)
        front = next(w for w in ctx.walls if w.key == "wall:garage:S")
        xs = sorted((front.start[0], front.end[0]))
        door(
            "door:garage",
            0,
            Segment("h", 0.0, xs[0], xs[1]),
            (rnd(width), garage_height),
            DoorKind.GARAGE,
            DoorSwing.SLIDING,
            "metal",
            min_width=rnd(width),
            margin=0.3,
        )

    sliding = sizes["door.sliding"]

    bays = _bay_grid(ctx)

    def axes_above(level: int, side: Literal["north", "south"]) -> list[float]:
        """Centres of the habitable rooms' facade spans on the storeys above `level`: where
        their windows will stand (V4 facade grid; empty when the grid is off). With the bay
        grid (V5) the facade's bay axes."""
        if cfg.facade_grid_snap <= 0 and not cfg.facade_bays:
            return []
        line = bays.get((True, rnd(sk.D if side == "north" else 0.0)))
        out: set[float] = set()
        for lvl in ctx.plan.levels[level + 1 :]:
            for r in lvl.regions:
                if r.kind != "room" or r.room_type not in HABITABLE:
                    continue
                span = facade_span(r, side, sk)
                if span is None:
                    continue
                # V5: the bay axes the room's windows will take, else (as V4) its centre.
                inner = (
                    [
                        a
                        for a in line.axes
                        if span.x0 + cfg.window_margin < a < span.x1 - cfg.window_margin
                    ]
                    if line is not None
                    else []
                )
                out.update(inner or [rnd((span.x0 + span.x1) / 2)])
        return sorted(out)

    for att in ctx.plan.attachments:
        host = ctx.plan.levels[att.level].get(att.host)
        span = facade_span(host, att.side, sk) if host is not None else None
        if span is None:
            raise BuildError(f"The {att.kind} has no host room on the facade")
        lo, hi = max(span.x0, att.rect.x0), min(span.x1, att.rect.x1)
        y = sk.D if att.side == "north" else 0.0
        width = min(sliding[0], hi - lo - 0.5)
        door(
            f"door:{att.kind}_{att.index}",
            att.level,
            Segment("h", y, lo, hi),
            (rnd(width), sliding[1]),
            DoorKind.SLIDING,
            DoorSwing.SLIDING,
            "glass",
            min_width=min(1.6, rnd(width)),
            margin=0.25,
            axes=axes_above(att.level, att.side),
        )
    # Garden door from the main living space when there is no terrace.
    if not any(a.kind == "terrace" for a in ctx.plan.attachments):
        level0 = ctx.plan.levels[0]
        for rtype in (RoomType.LIVING, RoomType.OPEN_KITCHEN_LIVING, RoomType.DINING):
            spans = [
                s
                for r in level0.regions
                if r.room_type == rtype
                for s in [facade_span(r, "north", sk)]
                if s is not None
            ]
            if not spans:
                continue
            span = spans[0]
            if span.w >= 3.0 and sliding[1] > ctx.wall_height + 1e-6:
                ctx.plan.notes.append(
                    f"No garden door: the {sliding[1]:.2f} m sliding door does not fit the "
                    f"{ctx.wall_height:.2f} m walls of this storey height"
                )
            elif span.w >= 3.0:
                door(
                    "door:garden",
                    0,
                    Segment("h", sk.D, span.x0, span.x1),
                    (min(sliding[0], rnd(span.w - 0.6)), sliding[1]),
                    DoorKind.SLIDING,
                    DoorSwing.SLIDING,
                    "glass",
                    min_width=1.6,
                    margin=0.25,
                    axes=axes_above(0, "north"),
                )
            break

    _windows(ctx, doors, windows, bays)
    return doors, windows


def _facade_segments(ctx: _Context, region: Region) -> list[tuple[str, Segment]]:
    """Stretches of `region`'s boundary on the house's exterior walls, per wall, labelled with
    the plan side the wall faces (S/N/W/E, from its outward normal). Each segment lies on one
    exterior wall, so an opening placed in it has exactly one host."""
    sk = ctx.plan.skeleton
    garage = ctx.plan.garage
    if not region.inside:
        return []
    result: list[tuple[str, Segment]] = []
    for wall in ctx.walls:
        if wall.level != region.level or not wall.key.startswith("wall:ext:"):
            continue
        (sx, sy), (ex, ey) = wall.start, wall.end
        side = PLAN_SIDE[facade_of_normal(ey - sy, sx - ex)]
        orientation: Literal["h", "v"] = "h" if wall.horizontal else "v"
        w0, w1 = sorted((sx, ex) if wall.horizontal else (sy, ey))
        spans: list[tuple[float, float]] = []
        for r in region.rects:
            if wall.horizontal:
                on = abs(r.y0 - wall.coord) < 1e-6 or abs(r.y1 - wall.coord) < 1e-6
                lo, hi = max(r.x0, w0), min(r.x1, w1)
            else:
                on = abs(r.x0 - wall.coord) < 1e-6 or abs(r.x1 - wall.coord) < 1e-6
                lo, hi = max(r.y0, w0), min(r.y1, w1)
                blocked = (
                    region.level == 0
                    and garage is not None
                    and sk.garage_side == ("west" if side == "W" else "east")
                    and abs(wall.coord - (0.0 if side == "W" else sk.W)) < 1e-6
                )
                if blocked and garage is not None:
                    lo = max(lo, garage.y1)
            if on and hi - lo > 1e-6:
                spans.append((lo, hi))
        merged: list[list[float]] = []
        for a, b in sorted(spans):
            if merged and abs(merged[-1][1] - a) < 1e-6:
                merged[-1][1] = b
            else:
                merged.append([a, b])
        result += [(side, Segment(orientation, wall.coord, a, b)) for a, b in merged]
    order = "SNWE"
    return sorted(result, key=lambda s: (order.index(s[0]), s[1].coord, s[1].a0))


def _windows(
    ctx: _Context,
    doors: list[_Door],
    windows: list[_Window],
    bays: Mapping[tuple[bool, float], Bays] | None = None,
) -> None:
    """Windows on the facades. Each facade has a size class (building.design
    .resolve_window_preferences): without window intent every facade uses style.window_style
    (the pre-K3 behaviour); with intent, preferred facades get the emphasised size and are
    glazed first, excluded facades only standard windows. Placement uses the same host-wall
    interval arithmetic the geometric checks validate with (WallPlan.place)."""
    sk, cfg, rules = ctx.plan.skeleton, ctx.config, ctx.profile
    wall_h = ctx.wall_height
    by_facade = resolve_window_preferences(ctx.spec)
    side_style = {PLAN_SIDE[f]: s for f, s in by_facade.items()}
    intent = ctx.spec.design.windows
    preferred_sides = {PLAN_SIDE[f] for f in intent.preferred_facades} if intent else set()
    min_ratio = rules.windows.min_glazing_to_floor_ratio * 1.15

    def dims(level: int, style: WindowStyle) -> tuple[float, float]:
        preset = cfg.window_presets[style]
        sill = preset.sill
        if level > 0:
            sill = max(sill, rules.windows.guard_required_below_sill_m)
        height = min(preset.height, wall_h - cfg.lintel_min - sill)
        return rnd(sill), rnd(height)

    def add(
        key: str,
        level: int,
        side: str,
        seg: Segment,
        width: float,
        height: float,
        sill: float,
        kind: WindowKind,
        mullions: int,
        role: str,
        size_class: WindowStyle | None = None,
    ) -> float:
        wall = _wall_on(ctx, level, seg)
        width = rnd(width)
        if height <= 0 or sill + height > wall_h + 1e-6:  # no room under the wall top
            return 0.0
        # Facade composition (V3): on upper storeys, stand on a window axis of the storeys
        # below (V4 facade grid: of every storey placed before, top storey first) where one
        # fits the segment; reuse its width when it is close and not smaller, so a facade
        # column keeps one size.
        center = None
        if wall.kind == WallKind.EXTERIOR and (level > 0 or cfg.facade_grid_snap > 0):
            lo, hi = sorted((seg.a0, seg.a1))
            axes = sorted(
                (
                    (_plan_center(w), w.width)
                    for w in windows
                    if (w.wall.level != level if cfg.facade_grid_snap > 0 else w.wall.level < level)
                    and w.wall.kind == WallKind.EXTERIOR
                    and w.wall.horizontal == wall.horizontal
                    and abs(w.wall.coord - wall.coord) < 1e-6
                ),
                key=lambda a: (abs(a[0] - (lo + hi) / 2), a[0]),
            )
            for axis, below in axes:
                # Widest window centred on the axis inside the segment (5 cm grid); a window
                # may narrow to 70 % for an axis (the remaining glazing goes to the next one).
                room = 2 * min(axis - lo - cfg.window_margin, hi - cfg.window_margin - axis)
                fit = math.floor(room / 0.05 + 1e-9) * 0.05
                same = rnd(below) if width <= below <= width + 0.6 else width
                for w_try in (same, width, min(width, fit)):
                    if w_try <= fit + 1e-6 and w_try >= max(min_w, 0.7 * width) - 1e-6:
                        center, width = axis, rnd(w_try)
                        break
                if center is not None:
                    break
        offset = wall.place(seg, width, margin=cfg.window_margin, center=center)
        if offset is None:
            return 0.0
        windows.append(
            _Window(key, wall, offset, width, height, sill, kind, mullions, role, size_class)
        )
        return width * height

    def glazing_of(region: Region) -> float:
        total = 0.0
        for d in doors:
            if d.kind != DoorKind.SLIDING or d.wall.level != region.level:
                continue
            mid = _point_on(d.wall, d.offset + d.width / 2)
            poly = ctx.room_polys.get((region.level, region.key))
            if poly is not None and poly.exterior.distance(ShapelyPoint(mid)) < EPS:
                total += d.width * d.height
        return total

    min_w = rules.windows.min_width_m
    grid = bays or {}

    def line_of(wall: WallPlan) -> Bays | None:
        return (
            grid.get((wall.horizontal, rnd(wall.coord))) if wall.kind == WallKind.EXTERIOR else None
        )

    def on_bay(
        key: str,
        level: int,
        seg: Segment,
        width: float,
        height: float,
        sill: float,
        kind: WindowKind,
        mullions: int,
        role: str,
        size_class: WindowStyle | None = None,
    ) -> float:
        """A window of `width` centred exactly on a bay axis of the segment's facade (V5): an
        axis another storey already glazes first, then the one nearest the segment's middle;
        0 when no free axis takes it."""
        wall = _wall_on(ctx, level, seg)
        line = line_of(wall)
        width = rnd(width)
        if line is None or height <= 0 or sill + height > wall_h + 1e-6:
            return 0.0
        lo, hi = sorted((seg.a0, seg.a1))
        same_line = [
            w
            for w in windows
            if w.wall.kind == WallKind.EXTERIOR
            and w.wall.horizontal == wall.horizontal
            and abs(w.wall.coord - wall.coord) < 1e-6
        ]
        here = [_plan_center(w) for w in same_line if w.wall.level == level]
        used = [_plan_center(w) for w in same_line if w.wall.level != level]
        half = width / 2 + cfg.window_margin
        # Stacking first: where a window of another storey already stands in this segment off
        # the bay axes, this storey follows it (the V3/V4 axis rule) instead of a new axis.
        if any(
            lo + half - 1e-6 <= c <= hi - half + 1e-6
            and not any(abs(c - a) < 0.05 for a in line.axes)
            for c in used
        ):
            return 0.0
        free = [
            a
            for a in line.axes
            if lo + half - 1e-6 <= a <= hi - half + 1e-6
            and not any(abs(a - c) < 0.05 for c in here)
        ]
        free.sort(
            key=lambda a: (not any(abs(a - c) < 0.05 for c in used), abs(a - (lo + hi) / 2), a)
        )
        for axis in free:
            offset = wall.place(seg, width, margin=cfg.window_margin, center=axis)
            if offset is None:
                continue
            if abs(wall.param(axis) - (offset + width / 2)) > 1e-3:  # not on the axis
                wall.occupied.pop()
                continue
            windows.append(
                _Window(key, wall, offset, width, height, sill, kind, mullions, role, size_class)
            )
            return width * height
        return 0.0

    def ordered_segments(
        region: Region, segments: list[tuple[str, Segment]]
    ) -> list[tuple[str, Segment]]:
        primary = "S" if region.rects[0].y0 < 1e-6 else "N"
        # Preferred (emphasised) facades first; without intent this is the old order.
        return sorted(
            segments,
            key=lambda s: (
                s[0] not in preferred_sides,
                s[0] != primary,
                -s[1].length,
                s[0],
                s[1].a0,
            ),
        )

    def needed_glazing(region: Region, ordered: list[tuple[str, Segment]]) -> float:
        first = cfg.window_presets[side_style[ordered[0][0]]]
        ratio = max(first.glazing_ratio, min_ratio)
        return ratio * region.area - glazing_of(region)

    def bay_widths(level: LevelRegions) -> dict[tuple[bool, float, str], float]:
        """One window width per facade line and storey (V5): the widest a habitable room on
        it needs to meet its glazing on the bay axes of its main facade, rounded up to 5 cm,
        within the rules' minimum width and `bay_window_share` of a bay."""
        need: dict[tuple[bool, float, str], float] = {}
        share: dict[tuple[bool, float, str], float] = {}
        for region in level.regions:
            if region.kind != "room" or region.room_type not in HABITABLE:
                continue
            segments = _facade_segments(ctx, region)
            if not segments:
                continue
            ordered = ordered_segments(region, segments)
            side, seg = ordered[0]
            wall = _wall_on(ctx, level.index, seg)
            line = line_of(wall)
            if line is None:
                continue
            _, height = dims(level.index, side_style[side])
            lo, hi = sorted((seg.a0, seg.a1))
            half = min_w / 2 + cfg.window_margin
            k = sum(1 for a in line.axes if lo + half - 1e-6 <= a <= hi - half + 1e-6)
            if k == 0 or height <= 0:
                continue
            key = (wall.horizontal, rnd(wall.coord), side)
            per = max(needed_glazing(region, ordered), 0.0) / height / k
            need[key] = max(need.get(key, 0.0), per)
            share[key] = cfg.bay_window_share * line.width
        return {
            key: rnd(min(max(math.ceil(v / 0.05 - 1e-9) * 0.05, min_w), share[key]))
            for key, v in need.items()
        }

    excluded_sides = {PLAN_SIDE[f] for f in intent.excluded_facades} if intent else set()
    quiet_sides = DesignPriority.PRIVACY in ctx.spec.design.priorities

    def side_rhythm(region: Region, ordered: list[tuple[str, Segment]], n: int) -> int:
        """V5 side facades: a habitable room takes a window on every free bay axis of its
        side facades (not its main facade), one width per side line and storey
        (`bay_side_window_share` of a bay, at least the rules' minimum width). Never on a
        facade the spec's window intent excludes; the caller skips it when privacy is a
        design priority. Extra glazing only (the required glazing is placed before)."""
        main = ordered[0][0]
        for side, seg in ordered[1:]:
            if side == main or side in excluded_sides:
                continue
            wall = _wall_on(ctx, region.level, seg)
            line = line_of(wall)
            if line is None:
                continue
            width = rnd(
                max(min_w, math.floor(cfg.bay_side_window_share * line.width / 0.05 + 1e-9) * 0.05)
            )
            style = side_style[side]
            preset = cfg.window_presets[style]
            sill, height = dims(region.level, style)
            mullions = min(12, max(0, math.ceil(width / preset.mullion_spacing) - 1))
            while n < cfg.bay_windows_per_room + 2:
                got = on_bay(
                    f"window:{region.key}:{side}:{n}",
                    region.level,
                    seg,
                    width,
                    height,
                    sill,
                    WindowKind.CASEMENT,
                    mullions,
                    WINDOW_STYLE_ROLE[style],
                    style,
                )
                if got <= 0:
                    break
                n += 1
        return n

    # V4 facade grid: the top storey first, so the larger rooms below take its window axes.
    order = (
        sorted(ctx.plan.levels, key=lambda lvl: -lvl.index)
        if cfg.facade_grid_snap > 0
        else ctx.plan.levels
    )
    for level in order:
        lv = level.index
        widths = bay_widths(level) if grid else {}
        for region in level.regions:
            segments = _facade_segments(ctx, region)
            if not segments:
                continue
            rtype = region.room_type
            n = 0
            if region.kind == "room" and rtype in HABITABLE:
                ordered = ordered_segments(region, segments)
                needed = needed_glazing(region, ordered)
                # V5: the required glazing on bay axes first, one width per facade and storey.
                for side, seg in ordered if grid else []:
                    wall = _wall_on(ctx, lv, seg)
                    width = widths.get((wall.horizontal, rnd(wall.coord), side))
                    if width is None:
                        continue
                    style = side_style[side]
                    preset = cfg.window_presets[style]
                    sill, height = dims(lv, style)
                    kind = (
                        WindowKind.PANORAMIC
                        if style == WindowStyle.PANORAMIC and lv == 0
                        else WindowKind.CASEMENT
                    )
                    mullions = min(12, max(0, math.ceil(width / preset.mullion_spacing) - 1))
                    while needed > 1e-6 and n < cfg.bay_windows_per_room:
                        got = on_bay(
                            f"window:{region.key}:{side}:{n}",
                            lv,
                            seg,
                            width,
                            height,
                            sill,
                            kind,
                            mullions,
                            WINDOW_STYLE_ROLE[style],
                            style,
                        )
                        if got <= 0:
                            break
                        needed -= got
                        n += 1
                limit = max(3, n + 1) if grid else 3
                for side, seg in ordered:
                    if needed <= 1e-6 or n >= limit:
                        break
                    style = side_style[side]
                    preset = cfg.window_presets[style]
                    sill, height = dims(lv, style)
                    kind = (
                        WindowKind.PANORAMIC
                        if style == WindowStyle.PANORAMIC and lv == 0
                        else WindowKind.CASEMENT
                    )
                    available = seg.length - 2 * cfg.window_margin
                    width = min(max(needed / height, min_w), available, 4.8) if height > 0 else 0
                    if width < min_w - 1e-6:
                        continue
                    width = math.floor(width / 0.05 + 1e-9) * 0.05
                    mullions = min(12, max(0, math.ceil(width / preset.mullion_spacing) - 1))
                    got = add(
                        f"window:{region.key}:{side}:{n}",
                        lv,
                        side,
                        seg,
                        width,
                        height,
                        sill,
                        kind,
                        mullions,
                        WINDOW_STYLE_ROLE[style],
                        style,
                    )
                    if got > 0:
                        needed -= got
                        n += 1
                if cfg.facade_grid_snap > 0:
                    n = _rhythm_windows(ctx, region, segments, windows, side_style, dims, n)
                if grid and cfg.bay_side_rhythm and not quiet_sides:
                    n = side_rhythm(region, ordered, n)
            elif region.kind == "room" and rtype in SERVICE_WINDOWS:
                w, h, sill = cfg.service_window
                side, seg = max(segments, key=lambda s: (s[1].length, s[0]))
                # V5: on a bay axis of its facade when one takes it.
                on_axis = bool(grid) and (
                    on_bay(
                        f"window:{region.key}:{side}:0",
                        lv,
                        seg,
                        w,
                        h,
                        sill,
                        WindowKind.CASEMENT,
                        0,
                        "window.service",
                    )
                    > 0
                )
                if not on_axis and seg.length - 2 * cfg.window_margin >= w:
                    add(
                        f"window:{region.key}:{side}:0",
                        lv,
                        side,
                        seg,
                        w,
                        h,
                        sill,
                        WindowKind.CASEMENT,
                        0,
                        "window.service",
                    )
            elif rtype in (RoomType.CORRIDOR, RoomType.STAIRCASE, RoomType.ENTRANCE) or (
                region.kind == "void"
            ):
                height, sill = cfg.stair_window
                for side, seg in sorted(segments, key=lambda s: (s[0], s[1].a0)):
                    if rtype == RoomType.CORRIDOR and side in "SN":
                        continue
                    width = min(1.0, seg.length - 2 * cfg.window_margin)
                    if (
                        width >= min_w - 1e-6
                        and grid
                        and (cfg.bay_circulation_windows or cfg.window_consistency)
                        and on_bay(
                            f"window:{region.key}:{side}:{n}",
                            lv,
                            seg,
                            width,
                            height,
                            sill,
                            WindowKind.FIXED,
                            0,
                            "window.stair",
                        )
                        > 0
                    ):
                        n += 1
                    elif width >= min_w - 1e-6:
                        add(
                            f"window:{region.key}:{side}:{n}",
                            lv,
                            side,
                            seg,
                            width,
                            height,
                            sill,
                            WindowKind.FIXED,
                            0,
                            "window.stair",
                        )
                        n += 1
    if grid and cfg.window_consistency:
        _merge_pairs(ctx, windows, grid, needed_glazing, ordered_segments)
        _unify_widths(ctx, windows, _Glazing(ctx, windows, needed_glazing, ordered_segments))
        if cfg.window_quick_wins:
            book = _Glazing(ctx, windows, needed_glazing, ordered_segments)
            _service_main_width(ctx, windows, book)
            _separate_rooms(ctx, windows, grid, book)
            _stack_circulation(ctx, windows, book)
        _align_heads(ctx, windows)
    # Garage side window.
    if ctx.plan.garage is not None:
        g = ctx.plan.garage
        side = "W" if sk.garage_side == "west" else "E"
        wall = next(w for w in ctx.walls if w.key == f"wall:garage:{side}")
        w, h, sill = cfg.service_window
        seg = Segment("v", g.x0 if side == "W" else g.x1, g.y0, g.y1)
        fits = sill + h <= wall_h + 1e-6
        offset = wall.place(seg, w, margin=cfg.window_margin) if fits else None
        if offset is not None:
            windows.append(
                _Window(
                    "window:garage:0",
                    wall,
                    offset,
                    w,
                    h,
                    sill,
                    WindowKind.FIXED,
                    0,
                    "window.service",
                )
            )


def _bay_grid(ctx: _Context) -> dict[tuple[bool, float], Bays]:
    """Bay grid of every facade line of the house (V5): its exterior walls on all storeys."""
    if not ctx.config.facade_bays:
        return {}
    return facade_lines(
        (
            (
                w.horizontal,
                w.coord,
                w.start[0] if w.horizontal else w.start[1],
                w.end[0] if w.horizontal else w.end[1],
            )
            for w in ctx.walls
            if w.key.startswith("wall:ext:")
        ),
        ctx.config,
    )


def _rhythm_windows(
    ctx: _Context,
    region: Region,
    segments: list[tuple[str, Segment]],
    windows: list[_Window],
    side_style: Mapping[str, WindowStyle],
    dims: Callable[[int, WindowStyle], tuple[float, float]],
    n: int,
) -> int:
    """Facade grid (V4): a habitable room also takes a window on every window axis of the
    storeys above that falls on its facade and has no opening of this storey yet, when one of
    the axis window's width fits there exactly (clear of doors, other windows and junctions).
    Windows then stack in columns and repeat in the rhythm the upper rooms set. Extra glazing
    only: the room's required glazing is placed before. Returns the next window number."""
    cfg, lv = ctx.config, region.level
    min_w = ctx.profile.windows.min_width_m
    for side, seg in segments:
        wall = _wall_on(ctx, lv, seg)
        if wall.kind != WallKind.EXTERIOR:
            continue
        lo, hi = sorted((seg.a0, seg.a1))
        on_line = [
            w
            for w in windows
            if w.wall.kind == WallKind.EXTERIOR
            and w.wall.horizontal == wall.horizontal
            and abs(w.wall.coord - wall.coord) < 1e-6
        ]
        here = [_plan_center(w) for w in on_line if w.wall.level == lv]
        axes = sorted({(rnd(_plan_center(w)), rnd(w.width)) for w in on_line if w.wall.level > lv})
        for axis, width in axes:
            if not lo < axis < hi or any(abs(c - axis) < 0.05 for c in here):
                continue
            style = side_style[side]
            sill, height = dims(lv, style)
            if height <= 0 or width < min_w - 1e-6:
                continue
            # V5: with the bay grid, the widest window that fits exactly on the axis (down to
            # the rules' minimum width) when the upper one's width does not.
            room = 2 * min(axis - lo - cfg.window_margin, hi - cfg.window_margin - axis)
            fit = rnd(math.floor(room / 0.05 + 1e-9) * 0.05)
            if cfg.facade_bays and min_w - 1e-6 <= fit < width:
                width = fit
            offset = wall.place(seg, width, margin=cfg.window_margin, center=axis)
            if offset is None:
                continue
            got = offset + width / 2
            if abs(wall.param(axis) - got) > 1e-3:  # not on the axis: give the space back
                wall.occupied.pop()
                continue
            preset = cfg.window_presets[style]
            windows.append(
                _Window(
                    f"window:{region.key}:{side}:{n}",
                    wall,
                    offset,
                    width,
                    height,
                    sill,
                    WindowKind.CASEMENT,
                    min(12, max(0, math.ceil(width / preset.mullion_spacing) - 1)),
                    WINDOW_STYLE_ROLE[style],
                    style,
                )
            )
            here.append(axis)
            n += 1
    return n


def _room_of(w: _Window) -> str:
    """The region key a window was placed for (keys are window:<region>:<side>:<n>)."""
    return w.key.split(":")[1]


def _free_span(wall: WallPlan, offset: float, width: float) -> None:
    """Give an opening's span back to its wall. WallPlan.place records (start, start + width)
    unrounded, so the span is matched within 1 mm (an exact tuple match can miss and leave the
    space blocked)."""
    for i, (a, b) in enumerate(wall.occupied):
        if abs(a - offset) < 1e-3 and abs(b - (offset + width)) < 1e-3:
            del wall.occupied[i]
            return


class _Glazing:
    """Bookkeeping for the V6 window passes: a room's glazing and its requirement, and taking a
    window out of / back into its wall (occupied spans matched within 1 mm)."""

    def __init__(
        self,
        ctx: _Context,
        windows: list[_Window],
        needed_glazing: Callable[[Region, list[tuple[str, Segment]]], float],
        ordered_segments: Callable[[Region, list[tuple[str, Segment]]], list[tuple[str, Segment]]],
    ) -> None:
        self.ctx = ctx
        self.windows = windows
        self.needed = needed_glazing
        self.ordered = ordered_segments
        self.regions = {(lvl.index, r.key): r for lvl in ctx.plan.levels for r in lvl.regions}

    def glazing(self, level: int, room: str) -> float:
        return sum(
            w.width * w.height
            for w in self.windows
            if w.wall.level == level and _room_of(w) == room
        )

    def required(self, level: int, room: str) -> float:
        region = self.regions.get((level, room))
        if region is None:
            return math.inf
        segments = _facade_segments(self.ctx, region)
        return self.needed(region, self.ordered(region, segments)) if segments else 0.0

    def release(self, w: _Window) -> None:
        self.windows.remove(w)
        _free_span(w.wall, w.offset, w.width)

    def restore(self, w: _Window) -> None:
        self.windows.append(w)
        w.wall.occupied.append((w.offset, w.offset + w.width))


def _merge_pairs(
    ctx: _Context,
    windows: list[_Window],
    grid: Mapping[tuple[bool, float], Bays],
    needed_glazing: Callable[[Region, list[tuple[str, Segment]]], float],
    ordered_segments: Callable[[Region, list[tuple[str, Segment]]], list[tuple[str, Segment]]],
) -> None:
    """V6: no awkward pairs. Windows of one habitable room on one facade line and storey whose
    centres share a bay become one window on that bay's axis, as wide as the widest of them
    (wider, up to their total, if the room's glazing needs it); if that does not fit, the
    smaller ones are dropped when the room keeps its required glazing; otherwise they stay.
    Placement keeps the usual gap between openings (WallPlan.place), never less than the
    profile's openings.min_clearance_m."""
    cfg = ctx.config
    book = _Glazing(ctx, windows, needed_glazing, ordered_segments)
    glazing, required, release, restore = book.glazing, book.required, book.release, book.restore

    # Groups: same wall, storey and room, habitable windows only (stair and service windows
    # keep their own rules). Sorted for determinism.
    groups: dict[tuple[str, str], list[_Window]] = {}
    for w in windows:
        if w.role in ("window.stair", "window.service") or w.wall.kind != WallKind.EXTERIOR:
            continue
        groups.setdefault((w.wall.key, _room_of(w)), []).append(w)
    for (_, room), ws in sorted(groups.items()):
        line = grid.get((ws[0].wall.horizontal, rnd(ws[0].wall.coord)))
        if line is None or len(ws) < 2:
            continue
        ws.sort(key=lambda w: _plan_center(w))
        clusters: list[list[_Window]] = [[ws[0]]]
        for w in ws[1:]:
            if _plan_center(w) - _plan_center(clusters[-1][-1]) < line.width / 2:
                clusters[-1].append(w)
            else:
                clusters.append([w])
        for cluster in clusters:
            if len(cluster) < 2:
                continue
            wall, level = cluster[0].wall, cluster[0].wall.level
            need = required(level, room)
            mid = sum(_plan_center(w) for w in cluster) / len(cluster)
            axis = min(line.axes, key=lambda a: (abs(a - mid), a))
            big = max(cluster, key=lambda w: (w.width * w.height, w.key))
            for w in cluster:
                release(w)
            base = glazing(level, room)
            placed = False
            total = rnd(sum(w.width for w in cluster))
            for width in sorted({rnd(big.width), total}):
                if base + width * big.height < need - 1e-6:
                    continue
                seg = Segment(
                    "h" if wall.horizontal else "v",
                    wall.coord,
                    *sorted(
                        (wall.start[0], wall.end[0])
                        if wall.horizontal
                        else (wall.start[1], wall.end[1])
                    ),
                )
                offset = wall.place(seg, width, margin=cfg.window_margin, center=axis)
                if offset is None:
                    continue
                if abs(wall.param(axis) - (offset + width / 2)) > 1e-3:
                    wall.occupied.pop()
                    continue
                windows.append(
                    _Window(
                        big.key,
                        wall,
                        offset,
                        width,
                        big.height,
                        big.sill,
                        big.kind,
                        big.mullions if width == big.width else _mullions(cfg, big, width),
                        big.role,
                        big.size_class,
                    )
                )
                placed = True
                break
            if placed:
                continue
            restore(big)  # no merge on the axis: keep the largest, drop the rest if glazing allows
            if base + big.width * big.height >= need - 1e-6:
                continue
            # Last resort: one window over the pair's own span (both widths and the gap
            # between them: always free, more glass than the two) instead of a pair.
            release(big)
            start = min(w.offset for w in cluster)
            width = rnd(max(w.offset + w.width for w in cluster) - start)
            windows.append(
                _Window(
                    big.key,
                    wall,
                    start,
                    width,
                    big.height,
                    big.sill,
                    big.kind,
                    _mullions(cfg, big, width),
                    big.role,
                    big.size_class,
                )
            )
            wall.occupied.append((start, start + width))


def _unify_widths(ctx: _Context, windows: list[_Window], book: _Glazing) -> None:
    """V6: one main width per facade wall and storey. The habitable windows' most common width
    there (the wider on a tie; every width comes from LayoutConfig: the bay width of the
    facade, the side rhythm width or a preset-sized window) becomes the main width; every
    other habitable window takes it, centred where it stands, when it fits exactly there and
    the room keeps its required glazing; otherwise it keeps its size. Service windows already
    share LayoutConfig.service_window; stair windows keep their own size."""
    cfg = ctx.config
    walls: dict[str, list[_Window]] = {}
    for w in windows:
        if w.role in ("window.stair", "window.service") or w.wall.kind != WallKind.EXTERIOR:
            continue
        walls.setdefault(w.wall.key, []).append(w)
    for _, ws in sorted(walls.items()):
        counts: dict[float, int] = {}
        for w in ws:
            counts[rnd(w.width)] = counts.get(rnd(w.width), 0) + 1
        main = max(counts, key=lambda v: (counts[v], v))
        for w in sorted(ws, key=lambda w: w.key):
            if abs(w.width - main) < 1e-6:
                continue
            wall, room, level = w.wall, _room_of(w), w.wall.level
            centre = _plan_center(w)
            book.release(w)
            if book.glazing(level, room) + main * w.height < book.required(level, room) - 1e-6:
                book.restore(w)
                continue
            lo, hi = sorted(
                (wall.start[0], wall.end[0]) if wall.horizontal else (wall.start[1], wall.end[1])
            )
            seg = Segment("h" if wall.horizontal else "v", wall.coord, lo, hi)
            offset = wall.place(seg, main, margin=cfg.window_margin, center=centre)
            if offset is None:
                book.restore(w)
                continue
            if abs(wall.param(centre) - (offset + main / 2)) > 1e-3:
                _free_span(wall, offset, main)
                book.restore(w)
                continue
            windows.append(
                _Window(
                    w.key,
                    wall,
                    offset,
                    main,
                    w.height,
                    w.sill,
                    w.kind,
                    _mullions(cfg, w, main),
                    w.role,
                    w.size_class,
                )
            )


def _room_segments(ctx: _Context, book: _Glazing, w: _Window) -> list[Segment]:
    """The facade segments of the window's room on the window's own wall."""
    region = book.regions.get((w.wall.level, _room_of(w)))
    if region is None:
        return []
    return [seg for _, seg in _facade_segments(ctx, region) if w.wall.covers(seg)]


def _relocate(ctx: _Context, book: _Glazing, w: _Window, width: float, centre: float) -> bool:
    """Move/resize a window to `width` centred exactly on `centre` within its room's facade
    segment on its wall (WallPlan.place: gaps to other openings and junctions kept); the
    window is unchanged when it does not fit there."""
    segs = [s for s in _room_segments(ctx, book, w) if min(s.a0, s.a1) < centre < max(s.a0, s.a1)]
    if not segs:
        return False
    wall = w.wall
    book.release(w)
    offset = wall.place(segs[0], width, margin=ctx.config.window_margin, center=centre)
    if offset is None or abs(wall.param(centre) - (offset + width / 2)) > 1e-3:
        if offset is not None:
            _free_span(wall, offset, width)
        book.restore(w)
        return False
    book.windows.append(
        _Window(
            w.key,
            wall,
            offset,
            rnd(width),
            w.height,
            w.sill,
            w.kind,
            _mullions(ctx.config, w, width),
            w.role,
            w.size_class,
        )
    )
    return True


def _main_widths(windows: list[_Window]) -> dict[str, float]:
    """Main (most common, then wider) habitable window width per exterior wall."""
    counts: dict[str, dict[float, int]] = {}
    for w in windows:
        if w.role in ("window.stair", "window.service") or w.wall.kind != WallKind.EXTERIOR:
            continue
        c = counts.setdefault(w.wall.key, {})
        c[rnd(w.width)] = c.get(rnd(w.width), 0) + 1
    return {k: max(c, key=lambda v: (c[v], v)) for k, c in counts.items()}


def _service_main_width(ctx: _Context, windows: list[_Window], book: _Glazing) -> None:
    """V7 1a: a bathroom/WC window takes its wall's main window width, centred where it stands,
    keeping its height and (privacy) sill; it keeps its size where the wider one does not fit."""
    mains = _main_widths(windows)
    for w in sorted((w for w in windows if w.role == "window.service"), key=lambda w: w.key):
        main = mains.get(w.wall.key)
        if main is None or abs(main - w.width) < 1e-6 or w.wall.kind != WallKind.EXTERIOR:
            continue
        _relocate(ctx, book, w, main, _plan_center(w))


def _separate_rooms(
    ctx: _Context,
    windows: list[_Window],
    grid: Mapping[tuple[bool, float], Bays],
    book: _Glazing,
) -> None:
    """V7 1b: windows of two rooms whose centres share a bay. One of them (the narrower first)
    moves to a free bay axis of its own room's facade on that wall (never a window that stacks
    with another storey's: the stack outranks the pair); failing that, it is dropped
    only if its room keeps another window and its required glazing, or if it lights a stair
    void (no glazing requirement; lit through the open stair); otherwise both stay."""
    moved: set[str] = set()  # each window moves at most once: the loop always ends
    changed = True
    while changed:
        changed = False
        by_wall: dict[str, list[_Window]] = {}
        for w in windows:
            if w.wall.kind == WallKind.EXTERIOR:
                by_wall.setdefault(w.wall.key, []).append(w)
        for _, ws in sorted(by_wall.items()):
            line = grid.get((ws[0].wall.horizontal, rnd(ws[0].wall.coord)))
            if line is None:
                continue
            ws.sort(key=_plan_center)
            for a, b in itertools.pairwise(ws):
                if (
                    _room_of(a) == _room_of(b)
                    or _plan_center(b) - _plan_center(a) >= line.width / 2
                ):
                    continue
                for w in sorted((a, b), key=lambda w: (w.width, w.key)):
                    if w.key in moved or _stacked(windows, w):  # a stack outranks the pair
                        continue
                    taken = [_plan_center(o) for o in ws if o is not w]
                    free = sorted(
                        (
                            ax
                            for ax in line.axes
                            if all(abs(ax - c) >= line.width / 2 for c in taken)
                        ),
                        key=lambda ax: (abs(ax - _plan_center(w)), ax),
                    )
                    if any(_relocate(ctx, book, w, w.width, ax) for ax in free):
                        moved.add(w.key)
                        changed = True
                        break
                    level, room = w.wall.level, _room_of(w)
                    others = [
                        o
                        for o in windows
                        if o is not w and o.wall.level == level and _room_of(o) == room
                    ]
                    region = book.regions.get((level, room))
                    void = region is not None and region.kind == "void"
                    if void or (
                        others
                        and book.glazing(level, room) - w.width * w.height
                        >= book.required(level, room) - 1e-6
                    ):
                        book.release(w)
                        changed = True
                        break
                if changed:
                    break
            if changed:
                break


def _stacked(windows: list[_Window], w: _Window) -> bool:
    """A window of another storey stands on the same facade line at the same centre."""
    c = _plan_center(w)
    return any(
        o.wall.level != w.wall.level
        and o.wall.kind == WallKind.EXTERIOR
        and o.wall.horizontal == w.wall.horizontal
        and abs(o.wall.coord - w.wall.coord) < 1e-6
        and abs(_plan_center(o) - c) < 0.05
        for o in windows
    )


def _stack_circulation(ctx: _Context, windows: list[_Window], book: _Glazing) -> None:
    """V7 1c: an upper stair/hall/corridor window that stands on no window below moves onto
    the axis of a window of the storey below that falls inside its own room's facade segment,
    when it fits exactly there."""
    for w in sorted((w for w in windows if w.role == "window.stair"), key=lambda w: w.key):
        if w.wall.level == 0 or w.wall.kind != WallKind.EXTERIOR:
            continue
        same_line = [
            o
            for o in windows
            if o.wall.kind == WallKind.EXTERIOR
            and o.wall.horizontal == w.wall.horizontal
            and abs(o.wall.coord - w.wall.coord) < 1e-6
        ]
        below = sorted(
            {rnd(_plan_center(o)) for o in same_line if o.wall.level == w.wall.level - 1}
        )
        if any(abs(c - _plan_center(w)) < 0.05 for c in below):
            continue
        for c in sorted(below, key=lambda c: (abs(c - _plan_center(w)), c)):
            if _relocate(ctx, book, w, w.width, c):
                break


def _align_heads(ctx: _Context, windows: list[_Window]) -> None:
    """V6: one head height per storey. The most common head (sill + height) of the storey's
    habitable windows (the higher on a tie) becomes the head of its stair, hall, corridor and
    service windows: their sill is raised by the difference, never lowered (a service sill
    stays above LayoutConfig.service_window's, an upper-storey sill above the guard height),
    and the head stays a lintel below the wall top."""
    cfg = ctx.config
    top = ctx.wall_height - cfg.lintel_min
    for level in sorted({w.wall.level for w in windows}):
        heads: dict[float, int] = {}
        for w in windows:
            if (
                w.wall.level == level
                and w.wall.kind == WallKind.EXTERIOR
                and w.role not in ("window.stair", "window.service")
            ):
                h = rnd(w.sill + w.height)
                heads[h] = heads.get(h, 0) + 1
        if not heads:
            continue
        head = max(heads, key=lambda h: (heads[h], h))
        if head > top + 1e-6:
            continue
        for w in windows:
            if w.wall.level != level or w.role not in ("window.stair", "window.service"):
                continue
            sill = rnd(head - w.height)
            if sill > w.sill + 1e-6:
                w.sill = sill


def _mullions(cfg: LayoutConfig, w: _Window, width: float) -> int:
    preset = cfg.window_presets.get(w.size_class) if w.size_class is not None else None
    if preset is None:
        return w.mullions
    return min(12, max(0, math.ceil(width / preset.mullion_spacing) - 1))


def _plan_center(w: _Window) -> float:
    """Plan coordinate (x for horizontal walls, y otherwise) of a window's centre."""
    (sx, sy), (ex, ey) = w.wall.start, w.wall.end
    s0, s1 = (sx, ex) if w.wall.horizontal else (sy, ey)
    sign = 1.0 if s1 >= s0 else -1.0
    return s0 + sign * (w.offset + w.width / 2)


def _point_on(wall: WallPlan, t: float) -> Point:
    (sx, sy), (ex, ey) = wall.start, wall.end
    f = t / wall.length
    return (sx + (ex - sx) * f, sy + (ey - sy) * f)


# --- assembly -----------------------------------------------------------------------------------


def build_model(
    plan: PlanLayout,
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    seed: int,
    id_namespace: uuid.UUID,
    previous_ids: Mapping[str, uuid.UUID] | None = None,
    furniture: bool = True,
    type_set: TypeSet | None = None,
    design: DesignRecord | None = None,
) -> BuildingModel:
    ids = Ids(id_namespace, previous_ids)
    ctx = _Context(plan, spec, profile, config, ids, seed, design=design)
    finishes = finishes_of(ctx.system)
    floor_finish = {"parquet": finishes.dry_floor, "tile": finishes.wet_floor}
    sk = plan.skeleton
    f2f = spec.targets.floor_to_floor_height_m
    levels = [
        Level(
            id=ids(f"level:L{i}"),
            name=f"Floor {i + 1}",
            index=i,
            elevation=rnd(i * f2f),
            height=f2f,
            semantic_key=f"level:L{i}",
        )
        for i in range(sk.storeys)
    ]
    ctx.level_ids = [lvl.id for lvl in levels]

    # Rooms
    room_elements: dict[tuple[int, str], Room] = {}
    room_abs: dict[tuple[int, str], list[Point]] = {}
    for level in plan.levels:
        for region in level.regions:
            if region.kind != "room":
                continue
            pts = region_polygon(region)
            ctx.room_polys[(level.index, region.key)] = ShapelyPolygon(pts)
            room_abs[(level.index, region.key)] = pts
    _walls(ctx)
    _junctions(ctx)
    doors, windows = _openings(ctx)

    finish = spec.style.interior_finish_level
    for level in plan.levels:
        lv = level.index
        for region in level.regions:
            if region.kind != "room":
                continue
            pts = room_abs[(lv, region.key)]
            ox, oy = min(p[0] for p in pts), min(p[1] for p in pts)
            poly = ctx.room_polys[(lv, region.key)]
            if region.room_type is None or region.zone is None:
                raise BuildError(f"{region.name}: room region without a type")
            floor = FLOORS.get(region.room_type, "floor")
            if finish == FinishLevel.ECONOMY and floor == "parquet":
                floor = "floor"  # explicit finish level first, then the design system
            floor = floor_finish.get(floor, floor)
            adjacent = sorted(
                other.key
                for other in level.regions
                if other.kind == "room"
                and other.key != region.key
                and _share_edge(pts, room_abs[(lv, other.key)])
            )
            room = Room(
                id=ids(f"room:{region.key}"),
                name=region.name,
                layer=Layer.ARCHITECTURE,
                level_id=levels[lv].id,
                position=Vec3(x=ox, y=oy, z=0),
                rotation=Rotation(),
                material_id=floor,
                relationships=[
                    _rel(RelationshipKind.ADJACENT_TO, ids(f"room:{k}")) for k in adjacent
                ],
                origin=Origin.GENERATED,
                semantic_key=f"room:{region.key}",
                dimensions=RoomDimensions(
                    area=poly.area, perimeter=poly.length, height=ctx.wall_height
                ),
                properties=RoomProperties(
                    room_type=region.room_type,
                    zone=region.zone,
                    boundary=[Vec2(x=rnd(x - ox), y=rnd(y - oy)) for x, y in pts],
                    floor_material_id=floor,
                ),
            )
            room_elements[(lv, region.key)] = room

    def rooms_on(level: int, p: Point) -> list[Room]:
        pt = ShapelyPoint(p)
        return [
            room_elements[(lv, key)]
            for (lv, key), poly in ctx.room_polys.items()
            if lv == level and poly.exterior.distance(pt) < EPS
        ]

    elements: list[Element] = [room_elements[k] for k in sorted(room_elements)]

    for w in ctx.walls:
        axis = (w.start, w.end)
        bounds = sorted(
            {
                room.semantic_key
                for (lv, key), pts in room_abs.items()
                if lv == w.level
                for room in [room_elements[(lv, key)]]
                if any(
                    segment_overlap_length(axis, (pts[i], pts[(i + 1) % len(pts)])) > EPS
                    for i in range(len(pts))
                )
            }
        )
        exterior = w.kind == WallKind.EXTERIOR
        elements.append(
            Wall(
                id=ids(w.key),
                name=w.name,
                layer=Layer.STRUCTURE if exterior else Layer.ARCHITECTURE,
                level_id=levels[w.level].id,
                position=Vec3(x=w.start[0], y=w.start[1], z=0),
                rotation=Rotation(z=math.atan2(w.end[1] - w.start[1], w.end[0] - w.start[0])),
                material_id=w.material,
                relationships=[_rel(RelationshipKind.BOUNDS, ids(k)) for k in bounds]
                + [_rel(RelationshipKind.SUPPORTS, ids(k)) for k in w.supports],
                origin=Origin.GENERATED,
                semantic_key=w.key,
                dimensions=WallDimensions(
                    length=w.length, thickness=w.thickness, height=ctx.wall_height
                ),
                properties=WallProperties(
                    wall_kind=w.kind,
                    load_bearing=exterior,
                    finish_left_id=w.left,
                    finish_right_id=w.right,
                    finish_right_color=w.right_color,
                ),
            )
        )

    for d in doors:
        mid = _point_on(d.wall, d.offset + d.width / 2)
        connects = sorted(r.semantic_key for r in rooms_on(d.wall.level, mid))
        elements.append(
            Door(
                id=ids(d.key),
                name=ctx.next_name("D", d.wall.level),
                layer=Layer.ARCHITECTURE,
                level_id=levels[d.wall.level].id,
                position=Vec3(x=d.offset, y=0, z=0),
                rotation=Rotation(),
                material_id=d.material,
                relationships=[_rel(RelationshipKind.HOSTED_BY, ids(d.wall.key))]
                + [_rel(RelationshipKind.CONNECTS, ids(k)) for k in connects],
                origin=Origin.GENERATED,
                semantic_key=d.key,
                dimensions=DoorDimensions(
                    width=d.width, height=d.height, thickness=config.door_thickness
                ),
                properties=DoorProperties(
                    door_kind=d.kind, swing=d.swing, frame_material_id="window_frame"
                ),
            )
        )
    for win in windows:
        elements.append(
            Window(
                id=ids(win.key),
                name=ctx.next_name("WN", win.wall.level),
                layer=Layer.ARCHITECTURE,
                level_id=levels[win.wall.level].id,
                position=Vec3(x=win.offset, y=0, z=win.sill),
                rotation=Rotation(),
                material_id="glass",
                relationships=[_rel(RelationshipKind.HOSTED_BY, ids(win.wall.key))],
                origin=Origin.GENERATED,
                semantic_key=win.key,
                dimensions=WindowDimensions(width=win.width, height=win.height),
                properties=WindowProperties(
                    window_kind=win.kind,
                    frame_material_id="window_frame",
                    mullions=win.mullions,
                    size_class=win.size_class,
                ),
            )
        )

    elements += _slabs(ctx, levels)
    elements += _stairs_and_railings(ctx, levels, room_elements)
    elements += _roofs(ctx, levels)
    elements += _canopies(ctx, levels, doors, windows)
    if furniture:
        palette = furniture_substitution(ctx.system)
        elements += [
            f.model_copy(update={"material_id": palette[f.material_id]})
            if f.material_id in palette
            else f
            for f in furnish(ctx.plan, room_elements, doors_to_spans(doors), levels, ids)
        ]

    roles = {d.key: d.role for d in doors} | {w.key: w.role for w in windows}
    elements, types, assemblies = attach_types(elements, roles, type_set)
    generator = f"{config.engine_version} · rules {profile.ref}"
    if type_set is not None:
        generator += f" · types {type_set.source} {type_set.mapping}"
    if ctx.system is not None:
        generator += f" · design {ctx.system.id} ({ctx.system.source})"

    return BuildingModel(
        schema_version=SCHEMA_VERSION,
        id=ids("model"),
        building=BuildingInfo(
            name=spec.name,
            building_type="single_family_house",
            description=spec.description
            or f"Generated by {config.engine_version} from a building specification.",
        ),
        units="m",
        engine_version=config.engine_version,
        seed=seed,
        levels=levels,
        elements=elements,
        metadata=ModelMetadata(source="layout", generator=generator),
        types=types,
        assemblies=assemblies,
        design=design,
    )


def element_role(el: Element, recorded: Mapping[str, str]) -> str | None:
    """The type role of a generated element (doors/windows: recorded while building them)."""
    key = el.semantic_key
    if isinstance(el, Wall):
        return "wall.exterior" if el.properties.wall_kind == WallKind.EXTERIOR else "wall.interior"
    if isinstance(el, Slab):
        if el.properties.slab_kind == SlabKind.CANOPY:
            return None  # untyped, like rooms and furniture (no canopy role or type yet)
        if key == "slab:ground":
            return "slab.ground"
        if key == "slab:terrace":
            return "slab.terrace"
        if key.startswith("slab:balcony_"):
            return "slab.balcony"
        return "slab.floor"
    if isinstance(el, Roof):
        return "roof.garage" if key == "roof:garage" else "roof.main"
    if isinstance(el, Stair):
        return "stair.main"
    if isinstance(el, Railing):
        return "railing.balcony" if key.startswith("railing:balcony_") else "railing.stair"
    if isinstance(el, Door | Window):
        return recorded.get(key)
    return None


def attach_types(
    elements: list[Element], recorded: Mapping[str, str], type_set: TypeSet | None
) -> tuple[list[Element], list[TypeSnapshot], list[AssemblySnapshot]]:
    """Give every element the type of its role and copy the used types into the model.

    Fixed materials come from the type; dimensions already come from the effective config
    (layout/types.py), so an element and its type agree by construction (validate_model checks).
    """
    if type_set is None:
        return elements, [], []
    out: list[Element] = []
    used: dict[str, TypeSnapshot] = {}
    for el in elements:
        role = element_role(el, recorded)
        t = type_set.type_for(role) if role is not None else None
        if t is None:
            out.append(el)
            continue
        used[t.id] = t
        update: dict[str, object] = {"type_ref": t.id}
        p = t.params
        # Doors and windows: leaf/glazing and frame materials are fixed by their type.
        if (
            isinstance(el, Door | Window)
            and isinstance(p, DoorTypeParams | WindowTypeParams)
            and el.type == p.element_type
        ):
            update["material_id"] = p.material_id
            update["properties"] = el.properties.model_copy(
                update={"frame_material_id": p.frame_material_id}
            )
        elif isinstance(el, Stair | Railing) and isinstance(p, StairTypeParams | RailingTypeParams):
            update["material_id"] = p.material_id
            if isinstance(el, Railing) and isinstance(p, RailingTypeParams):
                # The railing kind is a fixed type parameter (e.g. a glass stair balustrade).
                update["properties"] = el.properties.model_copy(
                    update={"railing_kind": p.railing_kind}
                )
        out.append(el.model_copy(update=update))
    types = [used[k] for k in sorted(used)]
    assembly_ids = sorted({t.assembly_id for t in types if t.assembly_id is not None})
    assemblies = [a for a in (type_set.assembly(i) for i in assembly_ids) if a is not None]
    return out, types, assemblies


def doors_to_spans(doors: list[_Door]) -> list[tuple[int, Point, Point]]:
    """Door openings as (level, plan start, plan end) — furniture keeps them clear."""
    return [
        (d.wall.level, _point_on(d.wall, d.offset), _point_on(d.wall, d.offset + d.width))
        for d in doors
    ]


def _share_edge(a: list[Point], b: list[Point]) -> bool:
    ea = [(a[i], a[(i + 1) % len(a)]) for i in range(len(a))]
    eb = [(b[i], b[(i + 1) % len(b)]) for i in range(len(b))]
    return any(segment_overlap_length(x, y) > EPS for x in ea for y in eb)


# --- slabs, stairs, roofs -----------------------------------------------------------------------


def _polygon_rel(points: list[Point]) -> tuple[Point, list[Vec2]]:
    ox = min(p[0] for p in points)
    oy = min(p[1] for p in points)
    return (ox, oy), [Vec2(x=rnd(x - ox), y=rnd(y - oy)) for x, y in points]


def _union_outline(rects: list[Rect]) -> list[Point]:
    region = Region("outline", "room", rects, 0, "outline")
    return region_polygon(region)


def _slab(
    ctx: _Context,
    key: str,
    name: str,
    level: uuid.UUID,
    outline: list[Point],
    holes: list[list[Point]],
    thickness: float,
    kind: SlabKind,
) -> Slab:
    (ox, oy), rel = _polygon_rel(outline)
    hole_rel = [[Vec2(x=rnd(x - ox), y=rnd(y - oy)) for x, y in h] for h in holes]
    area = ShapelyPolygon(outline, holes).area
    return Slab(
        id=ctx.ids(key),
        name=name,
        layer=Layer.STRUCTURE,
        level_id=level,
        position=Vec3(x=ox, y=oy, z=0),
        rotation=Rotation(),
        material_id="concrete",
        relationships=[],
        origin=Origin.GENERATED,
        semantic_key=key,
        dimensions=SlabDimensions(thickness=thickness, area=area),
        properties=SlabProperties(slab_kind=kind, outline=rel, holes=hole_rel),
    )


def _canopies(
    ctx: _Context, levels: list[Level], doors: list[_Door], windows: list[_Window]
) -> list[Element]:
    """An entrance canopy (V3) over each entrance door: a thin slab cantilevered from the outer
    face, `clearance` above the door head, reaching `side` beyond the jambs but stopping short
    of any window whose head it would cut. Skipped where it does not fit under the next level
    or would run into another wall (constraint slab.canopy validates the result)."""
    cfg = ctx.config.entrance_canopy
    if cfg is None:
        return []
    style = (
        ctx.system.style_tags[0] if ctx.system is not None else ctx.spec.style.architectural_style
    )
    material = ctx.config.canopy_materials.get(style, "roof_trim")
    out: list[Element] = []
    for door in sorted(doors, key=lambda d: d.key):
        if door.kind != DoorKind.ENTRANCE or door.wall.kind != WallKind.EXTERIOR:
            continue
        wall = door.wall
        underside = door.height + cfg.clearance
        top = underside + cfg.thickness
        if top > ctx.wall_height + 1e-6:
            continue
        lo = max(0.0, door.offset - cfg.side)
        hi = min(wall.length, door.offset + door.width + cfg.side)
        for w in windows:
            if w.wall is not wall or w.sill + w.height <= underside + 1e-6:
                continue
            if w.offset + w.width <= door.offset:  # window on the low side
                lo = max(lo, w.offset + w.width + 0.05)
            elif w.offset >= door.offset + door.width:  # on the high side
                hi = min(hi, w.offset - 0.05)
        outline = [
            _outside(wall, lo, 0.0),
            _outside(wall, hi, 0.0),
            _outside(wall, hi, cfg.depth),
            _outside(wall, lo, cfg.depth),
        ]
        nxt = outline[1:] + outline[:1]
        signed = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(outline, nxt, strict=True))
        if signed < 0:  # counter-clockwise, as every outline in the model
            outline.reverse()
        poly = ShapelyPolygon(outline)
        clash = any(
            other.level == wall.level
            and other is not wall
            and poly.intersection(ShapelyPolygon(_wall_body(other))).area > 1e-4
            for other in ctx.walls
        )
        if clash:
            continue
        key = "slab:canopy" if not out else f"slab:canopy:{len(out) + 1}"
        slab = _slab(
            ctx,
            key,
            "Entrance canopy",
            levels[wall.level].id,
            outline,
            [],
            cfg.thickness,
            SlabKind.CANOPY,
        )
        out.append(
            slab.model_copy(
                update={
                    "layer": Layer.ARCHITECTURE,
                    "material_id": material,
                    "position": slab.position.model_copy(update={"z": rnd(top)}),
                }
            )
        )
    return out


def _outside(wall: WallPlan, t: float, d: float) -> Point:
    """Point `t` along a wall's axis, `d` out from its outer (right, -v) face."""
    (sx, sy), (ex, ey) = wall.start, wall.end
    ux, uy = (ex - sx) / wall.length, (ey - sy) / wall.length
    off = wall.thickness / 2 + d  # right face (-v) = exterior of counter-clockwise walls
    return (rnd(sx + ux * t + uy * off), rnd(sy + uy * t - ux * off))


def _wall_body(wall: WallPlan) -> list[Point]:
    """Plan rectangle of a (centre-aligned) wall body."""
    (sx, sy), (ex, ey) = wall.start, wall.end
    ux, uy = (ex - sx) / wall.length, (ey - sy) / wall.length
    h = wall.thickness / 2
    return [
        (sx - uy * h, sy + ux * h),
        (ex - uy * h, ey + ux * h),
        (ex + uy * h, ey - ux * h),
        (sx + uy * h, sy - ux * h),
    ]


def _wall_thickness_at(ctx: _Context, level: int, x: float, y0: float, y1: float) -> float:
    """Thickness of the wall along x = const covering [y0, y1] (0 if none)."""
    for w in ctx.walls:
        if w.level == level and not w.horizontal and abs(w.coord - x) < 1e-6:
            lo, hi = sorted((w.start[1], w.end[1]))
            if lo < (y0 + y1) / 2 < hi:
                return w.thickness
    return 0.0


def _slabs(ctx: _Context, levels: list[Level]) -> list[Element]:
    sk, cfg = ctx.plan.skeleton, ctx.config
    half = cfg.exterior_wall_thickness / 2
    house = Rect(-half, -half, rnd(sk.W + half), rnd(sk.D + half))
    out: list[Element] = []
    ground = [house]
    if sk.has_wing:
        x0, x1 = sk.wing_x
        ground.append(
            Rect(rnd(x0 - half), rnd(sk.D - half), rnd(x1 + half), rnd(sk.depth_total + half))
        )
    if ctx.plan.garage is not None:
        g = ctx.plan.garage
        ground.append(Rect(rnd(g.x0 - half), -half, rnd(g.x1 + half), rnd(g.y1 + half)))
    out.append(
        _slab(
            ctx,
            "slab:ground",
            "Ground slab",
            levels[0].id,
            _union_outline(ground),
            [],
            cfg.ground_slab_thickness,
            SlabKind.GROUND,
        )
    )
    for lv in range(1, sk.storeys):
        holes = []
        void = ctx.plan.levels[lv].get(f"void_{lv}")
        if sk.core == "half_turn":
            # Stacked half turns: no floor in the core on any upper storey (§16.20); the walls
            # beside it keep their bearing, the corridor side is open.
            t_w = _wall_thickness_at(ctx, lv, sk.core_x0, 0.0, sk.Ds) / 2
            t_e = _wall_thickness_at(ctx, lv, sk.core_x1, 0.0, sk.Ds) / 2
            x0, x1 = rnd(sk.core_x0 + t_w), rnd(sk.core_x1 - t_e)
            holes.append([(x0, half), (x1, half), (x1, sk.Ds), (x0, sk.Ds)])
        elif void is not None:
            r = void.rects[0]
            t_w = _wall_thickness_at(ctx, lv, r.x0, r.y0, r.y1) / 2
            t_e = _wall_thickness_at(ctx, lv, r.x1, r.y0, r.y1) / 2
            y0 = r.y0 + (half if r.y0 < 1e-6 else 0.0)  # south facade inner face
            level = ctx.plan.levels[lv]
            top_open = any(o.covers(Segment("h", r.y1, r.x0, r.x1)) for o in level.open_edges)
            y1 = r.y1 - (0.0 if top_open else cfg.interior_wall_thickness / 2)
            x0, x1 = rnd(r.x0 + t_w), rnd(r.x1 - t_e)
            holes.append([(x0, rnd(y0)), (x1, rnd(y0)), (x1, rnd(y1)), (x0, rnd(y1))])
        outline = [
            (house.x0, house.y0),
            (house.x1, house.y0),
            (house.x1, house.y1),
            (house.x0, house.y1),
        ]
        out.append(
            _slab(
                ctx,
                f"slab:L{lv}",
                f"Floor {lv + 1} slab",
                levels[lv].id,
                outline,
                holes,
                cfg.floor_slab_thickness,
                SlabKind.FLOOR,
            )
        )
    for att in ctx.plan.attachments:
        r = att.rect
        if att.kind == "balcony":
            y0, y1 = (rnd(r.y0 + half), r.y1) if att.side == "north" else (r.y0, rnd(r.y1 - half))
            thickness, kind, key, name = (
                cfg.balcony_slab_thickness,
                SlabKind.BALCONY,
                f"slab:balcony_{att.index}",
                "Balcony slab",
            )
        else:
            y0, y1 = rnd(r.y0 + half), r.y1
            thickness, kind, key, name = (
                cfg.terrace_slab_thickness,
                SlabKind.GROUND,
                "slab:terrace",
                "Terrace slab",
            )
        outline = [(r.x0, y0), (r.x1, y0), (r.x1, y1), (r.x0, y1)]
        out.append(_slab(ctx, key, name, levels[att.level].id, outline, [], thickness, kind))
    return out


def _stairs_and_railings(
    ctx: _Context, levels: list[Level], rooms: dict[tuple[int, str], Room]
) -> list[Element]:
    sk, cfg, stair = ctx.plan.skeleton, ctx.config, ctx.plan.stair
    out: list[Element] = []
    f2f = ctx.spec.targets.floor_to_floor_height_m
    rail_h = max(cfg.stair_railing_height, ctx.profile.railings.min_height_m)
    if stair is not None and sk.core == "half_turn":
        out += _half_turn_stairs(ctx, levels, rooms, rail_h)
    elif stair is not None:
        for k in range(sk.storeys - 1):
            # Centred between the lane's wall faces (the lane middle unless it is on the facade).
            _, _, xm = lane_faces(sk, k, cfg.exterior_wall_thickness, cfg.interior_wall_thickness)
            w = stair.width
            if k % 2 == 0:
                pos, yaw = (rnd(xm + w / 2), rnd(sk.Ds - stair.run)), HALF_PI
            else:
                pos, yaw = (rnd(xm - w / 2), sk.Ds), -HALF_PI
            host = rooms.get((k, "hall_0" if k == 0 else f"stair_{k}"))
            rels = [_rel(RelationshipKind.LOCATED_IN, host.id)] if host else []
            out.append(
                Stair(
                    id=ctx.ids(f"stair:flight_{k}"),
                    name=f"Stair {k + 1}-{k + 2}",
                    layer=Layer.STRUCTURE,
                    level_id=levels[k].id,
                    position=Vec3(x=pos[0], y=pos[1], z=0),
                    rotation=Rotation(z=yaw),
                    material_id="wood",
                    relationships=rels,
                    origin=Origin.GENERATED,
                    semantic_key=f"stair:flight_{k}",
                    dimensions=StairDimensions(width=w, run_length=stair.run, rise_total=f2f),
                    properties=StairProperties(
                        stair_type=StairType.STRAIGHT,
                        risers=stair.risers,
                        riser_height=stair.riser,
                        tread_depth=stair.tread,
                        from_level_id=levels[k].id,
                        to_level_id=levels[k + 1].id,
                    ),
                )
            )
            if k == 0:  # open side of the first flight faces the hall
                edge_x = xm - w / 2 + 0.03 if sk.hall_side == "west" else xm + w / 2 - 0.03
                out.append(
                    _railing(
                        ctx,
                        "railing:stair_0",
                        "Stair railing",
                        levels[0].id,
                        (rnd(edge_x), rnd(sk.Ds - stair.run), rnd(stair.riser)),
                        HALF_PI,
                        stair.run,
                        rail_h,
                        rnd(f2f - stair.riser),
                        RailingKind.BARS,
                        host,
                    )
                )
    height = max(cfg.balcony_railing_height, ctx.profile.railings.balcony_min_height_m)
    half = cfg.exterior_wall_thickness / 2
    for att in ctx.plan.attachments:
        if att.kind != "balcony":
            continue
        r = att.rect
        host = rooms.get((att.level, f"balcony_{att.index}"))
        lvl = levels[att.level].id
        inset = 0.05
        depth = r.h - half - inset
        if att.side == "north":
            parts = [
                ("w", (r.x0 + inset, r.y0 + half, 0.0), HALF_PI, depth),
                ("n", (r.x0 + inset, r.y1 - inset, 0.0), 0.0, r.w - 2 * inset),
                ("e", (r.x1 - inset, r.y1 - inset, 0.0), -HALF_PI, depth),
            ]
        else:
            parts = [
                ("w", (r.x0 + inset, r.y1 - half, 0.0), -HALF_PI, depth),
                ("s", (r.x0 + inset, r.y0 + inset, 0.0), 0.0, r.w - 2 * inset),
                ("e", (r.x1 - inset, r.y0 + inset, 0.0), HALF_PI, depth),
            ]
        for tag, start, yaw, length in parts:
            out.append(
                _railing(
                    ctx,
                    f"railing:balcony_{att.index}:{tag}",
                    f"Balcony railing {tag.upper()}",
                    lvl,
                    (rnd(start[0]), rnd(start[1]), 0.0),
                    yaw,
                    rnd(length),
                    height,
                    0.0,
                    RailingKind.GLASS,
                    host,
                )
            )
    return out


def _half_turn_stairs(
    ctx: _Context, levels: list[Level], rooms: dict[tuple[int, str], Room], rail_h: float
) -> list[Element]:
    """Stacked half-turn stairs (layout@1.17.0, docs/3d-engine.md §16.20): every flight pair
    starts at the corridor edge of the core (y = Ds), climbs towards the street to the landing
    and comes back, arriving beside its start one storey up. The first flight takes the core's
    west half. Railings: the open side of the ground-floor flight facing the hall, and the top
    floor's stair void along the corridor where no flight arrives."""
    sk, cfg, stair = ctx.plan.skeleton, ctx.config, ctx.plan.stair
    assert stair is not None  # noqa: S101 - called with a stair only
    out: list[Element] = []
    f2f = ctx.spec.targets.floor_to_floor_height_m
    west, east = core_faces(sk, cfg.exterior_wall_thickness, cfg.interior_wall_thickness)
    mid = (west + east) / 2
    w = stair.width
    risers, riser, tread = stair.turn_risers, stair.turn_riser, stair.turn_tread
    n1 = risers // 2
    flight = rnd((n1 - 1) * tread)
    for k in range(sk.storeys - 1):
        host = rooms.get((k, "hall_0" if k == 0 else f"stair_{k}"))
        out.append(
            Stair(
                id=ctx.ids(f"stair:flight_{k}"),
                name=f"Stair {k + 1}-{k + 2}",
                layer=Layer.STRUCTURE,
                level_id=levels[k].id,
                position=Vec3(x=rnd(mid - w), y=sk.Ds, z=0),
                rotation=Rotation(z=-HALF_PI),  # runs towards the street (-y), turns east
                material_id="wood",
                relationships=[_rel(RelationshipKind.LOCATED_IN, host.id)] if host else [],
                origin=Origin.GENERATED,
                semantic_key=f"stair:flight_{k}",
                dimensions=StairDimensions(
                    width=w,
                    run_length=stair.turn_run,
                    rise_total=f2f,
                    landing_depth=stair.turn_landing,
                ),
                properties=StairProperties(
                    stair_type=StairType.HALF_TURN,
                    risers=risers,
                    riser_height=riser,
                    tread_depth=tread,
                    from_level_id=levels[k].id,
                    to_level_id=levels[k + 1].id,
                ),
            )
        )
    hall = rooms.get((0, "hall_0"))
    if sk.hall_side == "west":  # the first flight's west side is open to the hall
        start = (rnd(mid - w + 0.03), sk.Ds, rnd(riser))
        rise = rnd((n1 - 1) * riser)
        out.append(
            _railing(
                ctx, "railing:stair_0", "Stair railing", levels[0].id, start, -HALF_PI,
                flight, rail_h, rise, RailingKind.BARS, hall,
            )
        )  # fmt: skip
    else:  # the second flight's east side, from the landing back up to the corridor
        n2 = risers - n1
        start = (rnd(mid + w - 0.03), rnd(sk.Ds - flight), rnd((n1 + 1) * riser))
        out.append(
            _railing(
                ctx, "railing:stair_0", "Stair railing", levels[0].id, start, HALF_PI,
                rnd((n2 - 1) * tread), rail_h, rnd((n2 - 1) * riser),
                RailingKind.BARS, hall,
            )
        )  # fmt: skip
    top = sk.storeys - 1
    corridor = rooms.get((top, f"corridor_{top}"))
    out.append(
        _railing(
            ctx, "railing:stair_void", "Stair void railing", levels[top].id,
            (rnd(west), rnd(sk.Ds + 0.03), 0.0), 0.0, rnd(mid - west), rail_h, 0.0,
            RailingKind.BARS, corridor,
        )
    )  # fmt: skip
    return out


def _railing(
    ctx: _Context,
    key: str,
    name: str,
    level: uuid.UUID,
    start: tuple[float, float, float],
    yaw: float,
    length: float,
    height: float,
    rise: float,
    kind: RailingKind,
    room: Room | None,
) -> Railing:
    return Railing(
        id=ctx.ids(key),
        name=name,
        layer=Layer.ARCHITECTURE,
        level_id=level,
        position=Vec3(x=start[0], y=start[1], z=start[2]),
        rotation=Rotation(z=yaw),
        material_id="metal",
        relationships=[_rel(RelationshipKind.LOCATED_IN, room.id)] if room else [],
        origin=Origin.GENERATED,
        semantic_key=key,
        dimensions=RailingDimensions(length=length, height=height),
        properties=RailingProperties(
            railing_kind=kind, rise=rise, post_spacing=ctx.config.railing_post_spacing
        ),
    )


def _roofs(ctx: _Context, levels: list[Level]) -> list[Element]:
    sk, cfg = ctx.plan.skeleton, ctx.config
    half = cfg.exterior_wall_thickness / 2
    wall_h = ctx.wall_height
    roof_spec = ctx.spec.style.roof
    out: list[Element] = []
    top = levels[-1].id
    t = cfg.roof_thickness
    composition = ctx.spec.design.composition
    edge = composition.roof_edge if composition is not None else None
    if roof_spec.type == RoofType.FLAT:
        # A requested roof edge (1.4.0, N4): the slab overhangs the walls by `overhang_m`
        # without a parapet, its edge a fascia band `fascia_depth` deep.
        e = half + (edge.overhang_m if edge is not None else 0.0)
        outline = [
            (-e, -e),
            (sk.W + e, -e),
            (sk.W + e, sk.D + e),
            (-e, sk.D + e),
        ]
        if sk.has_wing:  # one flat roof over the whole L or T (outer wall faces)
            x0, x1 = sk.wing_x
            outline = _union_outline(
                [
                    Rect(-half, -half, rnd(sk.W + half), rnd(sk.D + half)),
                    Rect(
                        rnd(x0 - half), rnd(sk.D - half), rnd(x1 + half), rnd(sk.depth_total + half)
                    ),
                ]
            )
        out.append(
            _roof(
                ctx,
                "roof:main",
                "Roof",
                top,
                outline,
                rnd(wall_h + (cfg.fascia_depth if edge is not None else t)),
                RoofType.FLAT,
                0.0,
                rnd(edge.overhang_m) if edge is not None else 0.0,
                "x",
                0.0 if edge is not None else cfg.parapet_height,
                thickness=cfg.fascia_depth if edge is not None else None,
                fascia=(
                    cfg.fascia_finish(edge.fascia)
                    if edge is not None and edge.fascia is not None
                    else None
                ),
            )
        )
    else:
        shed = roof_spec.type == RoofType.SHED
        default_pitch = cfg.shed_pitch_deg if shed else cfg.roof_pitch_deg
        pitch = roof_spec.pitch_deg or default_pitch
        over = (
            edge.overhang_m
            if edge is not None and edge.overhang_m > 0
            else roof_spec.overhang_m or cfg.roof_overhang
        )
        e = half + over
        outline = [(-e, -e), (sk.W + e, -e), (sk.W + e, sk.D + e), (-e, sk.D + e)]
        eave_z = rnd(wall_h - over * math.tan(math.radians(pitch)) + t)
        ridge: Literal["x", "y"] = "x" if sk.W >= sk.D else "y"
        high = _shed_high_side(ctx.spec, ridge) if shed else None
        if high is not None:
            ridge = "x" if high in ("N", "S") else "y"
        out.append(
            _roof(
                ctx,
                "roof:main",
                "Roof",
                top,
                outline,
                eave_z,
                roof_spec.type,
                pitch,
                over,
                ridge,
                0.0,
                high_side=high,
            )
        )
        if sk.has_wing:
            # The wing's own roof over its walls; on the main bar's side it overhangs by the
            # same amount, under the main roof's garden eave (no valley geometry in v1).
            x0, x1 = sk.wing_x
            wy0, wy1 = rnd(sk.D - over), rnd(sk.depth_total + e)
            wing = [(x0 - e, wy0), (x1 + e, wy0), (x1 + e, wy1), (x0 - e, wy1)]
            out.append(
                _roof(
                    ctx,
                    "roof:wing",
                    "Wing roof",
                    top,
                    wing,
                    eave_z,
                    roof_spec.type,
                    pitch,
                    over,
                    "x" if shed else ("y" if wy1 - wy0 >= x1 - x0 + 2 * e else "x"),
                    0.0,
                    high_side="N" if shed else None,  # rising away from the main bar
                )
            )
    if ctx.plan.garage is not None:
        g = ctx.plan.garage
        x0, x1 = (g.x0 - half, -half) if sk.garage_side == "west" else (sk.W + half, g.x1 + half)
        outline = [(x0, -half), (x1, -half), (x1, g.y1 + half), (x0, g.y1 + half)]
        out.append(
            _roof(
                ctx,
                "roof:garage",
                "Garage roof",
                levels[0].id,
                outline,
                rnd(wall_h + t),
                RoofType.FLAT,
                0.0,
                0.0,
                "x",
                cfg.parapet_height * 0.7,
            )
        )
    return out


def _roof(
    ctx: _Context,
    key: str,
    name: str,
    level: uuid.UUID,
    outline: list[Point],
    z: float,
    roof_type: RoofType,
    pitch: float,
    overhang: float,
    ridge: Literal["x", "y"],
    parapet: float,
    *,
    high_side: Literal["N", "S", "E", "W"] | None = None,
    thickness: float | None = None,
    fascia: str | None = None,
) -> Roof:
    pts = [(rnd(x), rnd(y)) for x, y in outline]
    (ox, oy), rel = _polygon_rel(pts)
    return Roof(
        id=ctx.ids(key),
        name=name,
        layer=Layer.ARCHITECTURE,
        level_id=level,
        position=Vec3(x=ox, y=oy, z=z),
        rotation=Rotation(),
        material_id=(
            ctx.config.roof_coverings[ctx.spec.style.roof.covering]
            if roof_type != RoofType.FLAT and ctx.spec.style.roof.covering is not None
            else ctx.config.roof_materials[roof_type]
        ),
        relationships=[],
        origin=Origin.GENERATED,
        semantic_key=key,
        dimensions=RoofDimensions(
            thickness=thickness if thickness is not None else ctx.config.roof_thickness,
            overhang=overhang,
        ),
        properties=RoofProperties(
            roof_type=roof_type,
            outline=rel,
            pitch_deg=pitch,
            ridge_axis=ridge,
            parapet_height=rnd(parapet),
            high_side=high_side,
            fascia_material_id=fascia,
        ),
    )


def _shed_high_side(
    spec: BuildingSpecification, ridge: Literal["x", "y"]
) -> Literal["N", "S", "E", "W"]:
    """A mono-pitch roof rises toward the facade the design emphasises (the view: large
    windows), else toward the garden (north) — the tall side is the glazed one."""
    windows = spec.design.windows if spec.design is not None else None
    sides: dict[str, Literal["N", "S", "E", "W"]] = {
        "rear": "N",
        "front": "S",
        "left": "W",
        "right": "E",
    }
    if windows is not None:
        for facade in windows.preferred_facades:
            return sides[str(facade)]
    return "N" if ridge == "x" else "E"
