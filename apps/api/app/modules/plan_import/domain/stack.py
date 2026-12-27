"""Several floor plans of one house → one house (docs/recognizer.md, "Both floors, one house").

Each plan was fitted on its own, at one scale (`own_reading.one_scale`). Here the upper plan is
laid over the lower one where their facades and stairs meet best, and the storeys are put on each
other: the upper plan's own rooms and walls, a floor slab with an opening over the stair, the
stair where it is drawn, and a roof over whatever has no storey above it. A stair that fits
nowhere near its drawn place is left out and named. Pure and deterministic."""

import itertools
import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from shapely.affinity import translate
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import box as shapely_box
from shapely.ops import nearest_points, unary_union

from app.modules.building.elements import (
    Door,
    Element,
    Railing,
    RailingDimensions,
    RailingProperties,
    Relationship,
    Room,
    Slab,
    SlabDimensions,
    SlabProperties,
    Stair,
    StairDimensions,
    StairProperties,
    Wall,
    Window,
)
from app.modules.building.enums import (
    DoorKind,
    Layer,
    Origin,
    RailingKind,
    RelationshipKind,
    RoofType,
    SlabKind,
    StairType,
)
from app.modules.building.geometry import (
    Point,
    stair_arrival,
    stair_region,
    stair_start,
    to_absolute,
    wall_frame,
)
from app.modules.building.model import BuildingModel, Level
from app.modules.building.primitives import Rotation, Vec2, Vec3
from app.modules.layout.config import DEFAULT_CONFIG, LayoutConfig
from app.modules.layout.plan import StairDesign
from app.modules.layout.planner import PlanningError, design_stair
from app.modules.plan_import.domain.complete import (
    Builder,
    CompleteOptions,
    Completion,
    clean_ring,
    painted,
    rectangles,
)
from app.modules.rules.profile import BuildingRulesProfile

Bounds = tuple[float, float, float, float]
GRID = 0.05  # as the fitter's
MEET = 0.3  # m: facades this close on two storeys are one facade
ON_PAGE = 0.5  # worth of standing as the page shows it, against 1 for all facades meeting
STAIR_REACH = 1.2  # m a stair may stand away from where it is drawn
#: Flight widths tried after those the rules allow, for stairs drawn narrower (m). No limit of
#: what is good: below the last one, what was read is hardly a stair.
DRAWN_WIDTHS = (0.8, 0.7)
STEP = 0.4  # m kept free before the first step and after the last one
CLEAR = 0.02  # m between a stair and a wall
RAIL_WALL = 0.12  # m: with a wall this close, a side of the opening needs no railing
THIN = 0.5  # m: a strip between two storeys' facades this narrow is no roof


@dataclass(frozen=True)
class PlanShape:
    """What the plans are laid over each other by, in metres."""

    outline: Polygon
    stairs: tuple[Bounds, ...] = ()


@dataclass(frozen=True)
class Storey:
    model: BuildingModel  # one storey, without a roof, where it was fitted
    shift: Point = (0.0, 0.0)  # to its place on the ground floor
    stairs: tuple[Bounds, ...] = ()  # as drawn, where it was fitted


@dataclass
class _Edges:
    x: list[tuple[float, float]] = field(default_factory=list)  # (where, length)
    y: list[tuple[float, float]] = field(default_factory=list)


def _r(v: float) -> float:
    return round(v, 3) + 0.0


def _g(v: float) -> float:
    return _r(round(v / GRID) * GRID)


def outline_of(polygons: Sequence[Sequence[Point]]) -> Polygon | None:
    """The outline of a plan's rooms (its largest part)."""
    merged = unary_union([Polygon(p) for p in polygons])
    if isinstance(merged, MultiPolygon):
        merged = max(merged.geoms, key=lambda g: (g.area, g.bounds))
    return Polygon(merged.exterior) if isinstance(merged, Polygon) and merged.area > 0 else None


def facades(outline: Polygon) -> tuple[list[float], list[float]]:
    """The x and y of the facades of an outline."""
    e = _edges(outline)
    return sorted({x for x, _ in e.x}), sorted({y for y, _ in e.y})


def _edges(outline: Polygon) -> _Edges:
    out = _Edges()
    for (x0, y0), (x1, y1) in itertools.pairwise(outline.exterior.coords):
        if abs(x1 - x0) < 1e-6:
            out.x.append((_r(x0), abs(y1 - y0)))
        elif abs(y1 - y0) < 1e-6:
            out.y.append((_r(y0), abs(x1 - x0)))
    return out


def _best(
    upper: list[tuple[float, float]], lower: list[tuple[float, float]], more: list[float]
) -> list[float]:
    """The shifts along one axis that bring most facade over facade, the best first."""
    shifts = sorted({_g(b - a) for a, _ in upper for b, _ in lower} | {_g(v) for v in more})

    def meets(d: float) -> float:
        return sum(n for a, n in upper if any(abs(a + d - b) <= MEET / 2 for b, _ in lower))

    ranked = sorted(shifts, key=lambda d: (-meets(d), d))[:10]
    return ranked + [d for d in (_g(v) for v in more) if d not in ranked]


def moved(p: Polygon, d: Point) -> Polygon:
    return Polygon([(x + d[0], y + d[1]) for x, y in p.exterior.coords])


def shifted(b: Bounds, d: Point) -> Bounds:
    return b[0] + d[0], b[1] + d[1], b[2] + d[0], b[3] + d[1]


def _box_at(b: Bounds, d: Point) -> Polygon:
    return shapely_box(*shifted(b, d))


def _shifts(pairs: Sequence[tuple[Bounds, Bounds]], i: int) -> list[float]:
    """Along one axis: stair over stair by either end or the middle."""
    ends = [(b[i] - a[i], b[i + 2] - a[i + 2]) for a, b in pairs]
    return [d for lo, hi in ends for d in (lo, hi, (lo + hi) / 2)]


def line_up(
    upper: PlanShape, lower: PlanShape, on_page: tuple[float | None, float | None] = (None, None)
) -> Point:
    """How far the upper plan is moved to stand on the lower one: long facades over facades, the
    stair over the stair, and little of it over nothing. `on_page`: the shift that keeps plans
    drawn beside each other at one height, or below each other in one column."""
    pairs = list(itertools.product(upper.stairs, lower.stairs))
    # The same stair can be cut off at different ends on two floors: its middle or either end.
    dxs, dys = _shifts(pairs, 0), _shifts(pairs, 1)
    dxs += [on_page[0]] if on_page[0] is not None else []
    dys += [on_page[1]] if on_page[1] is not None else []
    ue, le = _edges(upper.outline), _edges(lower.outline)
    around = lower.outline.boundary.buffer(MEET / 2)

    def worth(d: Point) -> float:
        there = moved(upper.outline, d)
        shared = there.boundary.intersection(around).length / there.length
        off = there.difference(lower.outline).area / there.area
        stair = max(
            (
                _box_at(a, d).intersection(shapely_box(*b)).area
                / min(shapely_box(*a).area, shapely_box(*b).area)
                for a, b in pairs
            ),
            default=0.0,
        )
        level = any(p is not None and abs(p - v) <= MEET for p, v in zip(on_page, d, strict=True))
        return shared - 2 * off + 0.7 * stair + ON_PAGE * level

    options = itertools.product(_best(ue.x, le.x, dxs), _best(ue.y, le.y, dys))
    return max(options, key=lambda d: (round(worth(d), 6), -abs(d[0]) - abs(d[1]), d))


def _on_both(below: Sequence[Polygon], above: Sequence[Polygon]) -> list[Polygon]:
    """Where the stair is: a stair is drawn on both floors, so places seen on both count alone;
    else the largest one of each floor."""
    both = [
        s for a in below for b in above if a.intersection(b).area > 0.3 * min(a.area, b.area)
        for s in (a, b)
    ]  # fmt: skip
    return both or [*below[:1], *above[:1]]


# --- the storeys on each other ------------------------------------------------------------------


def _lifted(s: Storey, level: Level, ns: uuid.UUID) -> list[Element]:
    """The elements of an upper plan at their place on their level; its ground slab left out."""
    mark = f"L{level.index}"
    kept = [
        e
        for e in s.model.elements
        if not (isinstance(e, Slab) and e.properties.slab_kind == SlabKind.GROUND)
    ]
    ids = {e.id: uuid.uuid5(ns, _key(e.semantic_key, mark)) for e in kept}
    out: list[Element] = []
    for e in kept:
        update: dict[str, object] = {
            "id": ids[e.id],
            "semantic_key": _key(e.semantic_key, mark),
            "level_id": level.id,
            "relationships": [
                r.model_copy(update={"target_id": ids[r.target_id]})
                for r in e.relationships
                if r.target_id in ids
            ],
        }
        if not isinstance(e, Door | Window):  # they stand where their wall stands
            update["position"] = Vec3(
                x=_r(e.position.x + s.shift[0]), y=_r(e.position.y + s.shift[1]), z=e.position.z
            )
        if isinstance(e, Door) and e.properties.door_kind in (DoorKind.ENTRANCE, DoorKind.GARAGE):
            # A way out up here leads to a balcony.
            update["properties"] = e.properties.model_copy(update={"door_kind": DoorKind.SLIDING})
        out.append(e.model_copy(update=update))
    return out


def _key(key: str, mark: str) -> str:
    kind, rest = key.split(":", 1)
    return f"{kind}:{mark}:{rest}"


def _parts(shape: object, least: float) -> list[Polygon]:
    parts = shape.geoms if isinstance(shape, MultiPolygon) else [shape]
    return [p for p in parts if isinstance(p, Polygon) and p.area > least]


class _Stacker(Builder):
    """The completion's builder (its walls and roofs), on levels that each have a plan."""

    def outer(self, poly: Polygon, walls: list[Wall]) -> list[Point]:
        return clean_ring(Polygon(super().outer(poly, walls)))

    def polygon(self, level: Level) -> Polygon:
        rooms = [
            to_absolute(e.properties.boundary, e.position, e.rotation)
            for e in self.els
            if isinstance(e, Room) and e.level_id == level.id
        ]
        return outline_of(rooms) or Polygon()

    def walls_on(self, level: Level) -> list[Wall]:
        return [e for e in self.els if isinstance(e, Wall) and e.level_id == level.id]

    def flight(
        self, k: int, low: Level, high: Level, at: Point, yaw: float, turns: bool, d: StairDesign
    ) -> Stair:
        key = f"stair:flight_{k}"
        return Stair(
            id=self.uid(key),
            name=f"Stair {k + 1}-{k + 2}",
            layer=Layer.STRUCTURE,
            level_id=low.id,
            position=Vec3(x=_r(at[0]), y=_r(at[1]), z=0),
            rotation=Rotation(z=yaw),
            material_id="wood",
            relationships=[],
            origin=Origin.USER,
            semantic_key=key,
            dimensions=StairDimensions(
                width=d.width,
                run_length=d.turn_run if turns else d.run,
                rise_total=self.storey,
                landing_depth=d.turn_landing if turns else None,
            ),
            properties=StairProperties(
                stair_type=StairType.HALF_TURN if turns else StairType.STRAIGHT,
                risers=d.turn_risers if turns else d.risers,
                riser_height=_r(d.turn_riser if turns else d.riser),
                tread_depth=d.turn_tread if turns else d.tread,
                from_level_id=low.id,
                to_level_id=high.id,
            ),
        )

    def place_stair(
        self, k: int, low: Level, high: Level, drawn: Sequence[Polygon], designs: list[StairDesign]
    ) -> Stair | None:
        """The stair nearest to where it is drawn that stands clear of the walls of both storeys
        and is entered and left inside rooms; the first design (the widest) that fits."""
        walls = [w for lv in (low, high) for w in self.walls_on(lv)]
        bodies = [Polygon(wall_frame(w).footprint()).bounds for w in walls]
        solid = unary_union([shapely_box(*b) for b in bodies])
        below, above = self.polygon(low), self.polygon(high)
        floors = (below.difference(solid), above.difference(solid))
        for design in designs:
            best: tuple[tuple[float, ...], Stair] | None = None
            for n, box in enumerate(drawn):
                x0, y0, x1, y1 = box.bounds
                middle = ShapelyPoint((x0 + x1) / 2, (y0 + y1) / 2)
                near = shapely_box(*middle.buffer(STAIR_REACH).bounds)
                for turns, q in itertools.product((False, True), range(4)):
                    # Where the stair's middle can be: away from each wall by half its size, both
                    # its ends over the floor of a room.
                    c, s = ((1, 0), (0, 1), (-1, 0), (0, -1))[q]
                    run = design.turn_run if turns else design.run
                    wide = design.width * (2 if turns else 1)
                    w, h = (run, wide) if c else (wide, run)
                    a, b = w / 2 + CLEAR, h / 2 + CLEAR
                    free = (
                        near.intersection(below)
                        .intersection(above)
                        .difference(
                            unary_union(
                                [shapely_box(p - a, r - b, u + a, v + b) for p, r, u, v in bodies]
                            )
                        )
                    )
                    corner = (-c * run / 2 + s * wide / 2, -s * run / 2 - c * wide / 2)
                    at_zero = self.flight(k, low, high, corner, q * math.pi / 2, turns, design)
                    ends = (stair_start(at_zero, STEP), stair_arrival(at_zero, STEP))
                    for floor, end in zip(floors, ends, strict=True):
                        free = free.intersection(translate(floor, -end[0], -end[1]))
                    free = free.buffer(-0.001)  # rounding to the millimetre stays inside
                    if free.is_empty:
                        continue
                    spot = nearest_points(free, middle)[0]
                    there = shapely_box(
                        spot.x - w / 2, spot.y - h / 2, spot.x + w / 2, spot.y + h / 2
                    )
                    miss = 1 - there.intersection(box).area / min(there.area, box.area)
                    cost = (
                        round(miss + 0.15 * spot.distance(middle), 4),
                        float(bool(c) != (x1 - x0 >= y1 - y0)),
                        float(turns),
                        float(n),
                        float(q),
                    )
                    if best is None or cost < best[0]:
                        at = (spot.x + corner[0], spot.y + corner[1])
                        best = (cost, self.flight(k, low, high, at, q * math.pi / 2, turns, design))
            if best is not None:
                return best[1]
        return None

    def railings(self, level: Level, stair: Stair) -> list[Railing]:
        """A railing on the upper floor along each side of the stair opening that no wall closes,
        but for where the stair arrives."""
        corners = stair_region(stair)  # counter-clockwise from the first riser
        w = stair.dimensions.width
        turns = stair.dimensions.landing_depth is not None
        come = LineString([corners[3], corners[0]] if turns else [corners[1], corners[2]])
        if turns:  # the second flight's half of the entry side
            come = LineString([come.coords[0], come.interpolate(w).coords[0]])
        floor = self.polygon(level).difference(
            unary_union([Polygon(wall_frame(e).footprint()) for e in self.walls_on(level)])
        )
        rooms = [(e, p) for e, p in self.room_polys() if e.level_id == level.id]
        out: list[Railing] = []
        for a, b in itertools.pairwise([*corners, corners[0]]):
            side = LineString([a, b])
            ux, uy = (b[0] - a[0]) / side.length, (b[1] - a[1]) / side.length
            # A wall within reach of the opening closes that side.
            beside = translate(side, uy * RAIL_WALL, -ux * RAIL_WALL).intersection(floor)
            free = translate(beside, -uy * RAIL_WALL, ux * RAIL_WALL).difference(
                come.buffer(0.01, cap_style="flat")
            )
            for part in getattr(free, "geoms", [free]):
                if part.length < 0.3:
                    continue
                p, q = sorted(part.coords, key=lambda c: side.project(ShapelyPoint(c)))[
                    :: len(part.coords) - 1
                ]
                at = (p[0] + uy * 0.03, p[1] - ux * 0.03)  # on the floor beside the opening
                mid = ShapelyPoint((p[0] + q[0]) / 2 + uy * 0.03, (p[1] + q[1]) / 2 - ux * 0.03)
                room = next((e for e, shape in rooms if shape.contains(mid)), None)
                if room is None:
                    continue
                key = f"railing:stair_void:L{level.index}:{len(out)}"
                out.append(
                    Railing(
                        id=self.uid(key),
                        name="Stair opening railing",
                        layer=Layer.ARCHITECTURE,
                        level_id=level.id,
                        position=Vec3(x=_r(at[0]), y=_r(at[1]), z=0),
                        rotation=Rotation(z=math.atan2(uy, ux)),
                        material_id="metal",
                        relationships=[
                            Relationship(kind=RelationshipKind.LOCATED_IN, target_id=room.id)
                        ],
                        origin=Origin.USER,
                        semantic_key=key,
                        dimensions=RailingDimensions(
                            length=_r(math.dist(p, q)), height=self.cfg.stair_railing_height
                        ),
                        properties=RailingProperties(
                            railing_kind=RailingKind.BARS,
                            rise=0,
                            post_spacing=self.cfg.railing_post_spacing,
                        ),
                    )
                )
        return out

    def slab(self, level: Level, hole: Stair | None) -> Slab:
        k = level.index
        outer = self.outer(self.polygon(level), self.walls_on(level))
        ox, oy = min(p[0] for p in outer), min(p[1] for p in outer)
        holes = [stair_region(hole)] if hole else []
        key = f"slab:L{k}"
        return Slab(
            id=self.uid(key),
            name=f"Floor {k + 1} slab",
            layer=Layer.STRUCTURE,
            level_id=level.id,
            position=Vec3(x=ox, y=oy, z=0),
            rotation=Rotation(),
            material_id="concrete",
            relationships=[],
            origin=Origin.USER,
            semantic_key=key,
            dimensions=SlabDimensions(
                thickness=self.cfg.floor_slab_thickness, area=_r(Polygon(outer, holes).area)
            ),
            properties=SlabProperties(
                slab_kind=SlabKind.FLOOR,
                outline=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in outer],
                holes=[[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in h] for h in holes],
            ),
        )


def stack_storeys(
    storeys: Sequence[Storey],
    options: CompleteOptions,
    profile: BuildingRulesProfile,
    config: LayoutConfig = DEFAULT_CONFIG,
    *,
    with_stairs: bool = True,
) -> Completion:
    """The storeys of one house, the ground floor first (its shift is not used), as one model."""
    ground = storeys[0].model
    b = _Stacker(ground, options, profile, config)
    levels = [ground.levels[0]]
    for k in range(1, len(storeys)):
        levels.append(
            Level(
                id=b.uid(f"level:L{k}"),
                name=f"Floor {k + 1}",
                index=k,
                elevation=_r(k * b.storey),
                height=b.storey,
                semantic_key=f"level:L{k}",
            )
        )
        b.els += _lifted(storeys[k], levels[k], options.id_namespace)

    designs: list[StairDesign] = []
    if with_stairs:
        # A comfortable width first, then as narrow as the rules profile allows.
        narrow = config.model_copy(
            update={"stair_width": min(config.stair_width, profile.stairs.min_width_m)}
        )
        try:
            designs = [design_stair(b.storey, profile, c) for c in (config, narrow)]
            # A narrower stair is built when one is drawn; the rules check then reports it.
            designs += [replace(designs[1], width=w) for w in DRAWN_WIDTHS if w < designs[1].width]
        except PlanningError as exc:
            b.notes.append(f"No stair: {'; '.join(exc.reasons)}.")
    for k, (low, high) in enumerate(itertools.pairwise(levels)):
        stair = None
        if designs:
            here, there = (
                [_box_at(box, storeys[n].shift if n else (0.0, 0.0)) for box in storeys[n].stairs]
                for n in (k, k + 1)
            )
            drawn = _on_both(here, there)
            stair = b.place_stair(k, low, high, drawn, designs) if drawn else None
            if stair is None:
                b.notes.append(
                    f"No stair between {low.name} and {high.name}: "
                    + (
                        "none is drawn."
                        if not drawn
                        else "it does not fit where it is drawn."
                        if here and there
                        else f"{(high if there else low).name} alone shows one, and walls of the "
                        "other floor stand there."
                    )
                )
        if stair is not None:
            b.els += [stair, *b.railings(high, stair)]
            if stair.dimensions.width < profile.stairs.min_width_m - 1e-6:
                b.notes.append(
                    f"{stair.name} is only {stair.dimensions.width:.1f} m wide, as there is room "
                    f"on the drawing; at least {profile.stairs.min_width_m:g} m is advised."
                )
        b.els.append(b.slab(high, stair))

    pitched = options.roof_type != RoofType.FLAT
    open_: list[tuple[Level, list[Polygon]]] = []
    for low, high in itertools.zip_longest(levels, levels[1:]):
        shape = b.polygon(low)
        if high is not None:
            rest = shape.difference(b.polygon(high))
            shape = rest.buffer(-THIN / 2, join_style="mitre").buffer(THIN / 2, join_style="mitre")
        parts = _parts(shape, 0.5)
        pieces = [r for p in parts for r in rectangles(p)]
        if pitched:
            parts = [shapely_box(*r) for r in pieces]
        if pitched or high is not None:  # each roof bears on walls of its own
            b.split_walls(low.id, pieces)
        open_.append((low, parts))
    n = 0
    for level, parts in reversed(open_):  # the top roof is the main one
        for part in sorted(parts, key=lambda p: (-p.area, p.bounds)):
            n += 1
            name = "Roof" if n == 1 else f"Roof {n}"
            roof = b.roof("roof:main" if n == 1 else f"roof:{n}", name, level, part, pitched)
            if roof is None:
                b.notes.append(f"{name}: no walls to bear on; left out.")
                continue
            b.els.append(roof)
    b.appearance()
    update: dict[str, object] = {"levels": levels, "elements": b.els}
    if options.facade_color:
        update["design"] = painted(options.facade_color)
    return Completion(ground.model_copy(update=update), b.notes)
