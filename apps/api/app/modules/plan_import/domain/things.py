"""Furniture seen on a floor plan → furniture in the model (docs/recognizer.md, "Floor plans").

Our own plan recognizer names what stands in the rooms and where (`Seen`, image fractions). This
module says what each room is for, which storey a plan shows, and places the things: in the room
they were drawn in, at the same spot, their back to the wall they stand against. The sizes below
are what such furniture usually measures: they pick the front side and keep a badly read box
believable; they are no rules. Pure and deterministic; nothing here can make a model invalid."""

import math
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import box as shapely_box
from shapely.ops import unary_union

from app.modules.building.elements import (
    Door,
    Element,
    Furniture,
    FurnitureDimensions,
    FurnitureProperties,
    Relationship,
    Room,
    Wall,
)
from app.modules.building.enums import FurnitureKind, Layer, Origin, RelationshipKind, RoomType
from app.modules.building.geometry import Point, to_absolute, wall_frame
from app.modules.building.hosting import opening_span
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Rotation, Vec3
from app.modules.plan_import.domain.reading import Box, PlanReading

What = Literal[
    "bed",
    "sofa",
    "table",
    "chair",
    "tv",
    "cupboard",
    "kitchen",
    "desk",
    "toilet",
    "basin",
    "bath",
    "shower",
    "car",
]
F = FurnitureKind
Parts = Mapping[str, Sequence[Box]]
Share = Annotated[float, Field(ge=0, le=1)]  # checked when a reading is sent back


@dataclass(frozen=True)
class Seen:
    """One thing on the drawing; its box in image fractions (y downwards)."""

    what: What
    box: tuple[Share, Share, Share, Share]

    @property
    def centre(self) -> Point:
        return (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2


@dataclass(frozen=True)
class _Usual:
    width: tuple[float, float]  # narrowest, widest
    depth: tuple[float, float]
    height: float
    material: str
    wall: bool  # it stands with its back to a wall


USUAL: dict[FurnitureKind, _Usual] = {
    F.BED: _Usual((0.8, 2.0), (1.9, 2.2), 0.5, "fabric_light", True),
    F.SOFA: _Usual((1.4, 3.2), (0.8, 1.7), 0.8, "fabric", True),
    F.ARMCHAIR: _Usual((0.7, 1.0), (0.7, 1.0), 0.8, "fabric", False),
    F.COFFEE_TABLE: _Usual((0.5, 1.4), (0.5, 0.9), 0.4, "wood", False),
    F.DINING_TABLE: _Usual((0.8, 2.6), (0.8, 1.2), 0.75, "wood", False),
    F.NIGHTSTAND: _Usual((0.35, 0.6), (0.3, 0.5), 0.5, "wood", True),
    F.CHAIR: _Usual((0.4, 0.6), (0.4, 0.6), 0.9, "wood", False),
    F.TV_UNIT: _Usual((1.0, 3.0), (0.3, 0.5), 0.5, "wood_dark", True),
    F.WARDROBE: _Usual((0.8, 4.0), (0.5, 0.7), 2.2, "wood", True),
    F.BOOKSHELF: _Usual((0.6, 3.0), (0.25, 0.45), 2.0, "wood", True),
    F.DESK: _Usual((0.9, 2.0), (0.5, 0.8), 0.75, "wood", True),
    F.KITCHEN_COUNTER: _Usual((0.6, 6.0), (0.55, 0.7), 0.9, "countertop", True),
    F.KITCHEN_ISLAND: _Usual((1.0, 3.0), (0.6, 1.2), 0.9, "countertop", False),
    F.FRIDGE: _Usual((0.55, 0.9), (0.55, 0.75), 1.9, "metal", True),
    F.TOILET: _Usual((0.35, 0.45), (0.5, 0.75), 0.8, "ceramic", True),
    F.BASIN: _Usual((0.4, 1.4), (0.35, 0.55), 0.85, "ceramic", True),
    F.BATHTUB: _Usual((1.4, 1.9), (0.65, 0.9), 0.55, "ceramic", True),
    F.SHOWER: _Usual((0.7, 1.4), (0.7, 1.2), 2.0, "glass", True),
}
NEAR_WALL = 0.45  # a back this close to a wall stands against it
DOOR_FREE = 0.45  # kept free in front of a door
SIDES: tuple[Point, ...] = ((0.0, -1.0), (1.0, 0.0), (0.0, 1.0), (-1.0, 0.0))  # the front


# --- which room, which storey -----------------------------------------------------------------


def _boxes(reading: PlanReading, parts: Parts | None) -> dict[str, list[Box]]:
    return {r.ref: [r.box, *(parts or {}).get(r.ref, ())] for r in reading.rooms}


def _away(p: Point, b: Box) -> float:
    return max(b.x0 - p[0], p[0] - b.x1, b.y0 - p[1], p[1] - b.y1)


def by_room(
    reading: PlanReading, seen: Sequence[Seen], parts: Parts | None = None
) -> dict[str, list[Seen]]:
    """The things in each room, by room ref; a thing in no room (or just beside one) is left out."""
    boxes = _boxes(reading, parts)
    out: dict[str, list[Seen]] = {ref: [] for ref in boxes}
    for s in seen:
        # In two boxes at once (an angled room around a small one): the smaller has it.
        away, _, ref = min(
            (
                (max(0.0, _away(s.centre, b)), (b.x1 - b.x0) * (b.y1 - b.y0), ref)
                for ref, bs in boxes.items()
                for b in bs
            ),
            default=(1.0, 0.0, ""),
        )
        if away <= 0.01:
            out[ref].append(s)
    return out


def room_type(things: Sequence[Seen]) -> RoomType | None:
    """What a room is for, from what stands in it; None when the things do not say."""
    has = {s.what for s in things}
    if "car" in has:
        return RoomType.GARAGE
    if "bed" in has:
        return RoomType.BEDROOM
    # A wash-stand looks like a piece of kitchen: where a bath or toilet stands, it is one.
    wet = has & {"bath", "shower", "toilet"} and not has & {"sofa", "table"}
    if "kitchen" in has and not wet:
        return RoomType.OPEN_KITCHEN_LIVING if "sofa" in has else RoomType.KITCHEN
    if has & {"bath", "shower"}:
        return RoomType.BATHROOM
    if "toilet" in has:
        return RoomType.WC
    if "sofa" in has:
        return RoomType.LIVING
    if "desk" in has:
        return RoomType.STUDY
    if "table" in has and sum(s.what == "chair" for s in things) >= 2:
        return RoomType.DINING
    return None


#: What does not stand in a room with that use written on it (a bed in a garage is misread).
_BATH: frozenset[What] = frozenset(("toilet", "basin", "bath", "shower"))
_NOT_THERE: dict[RoomType, frozenset[What]] = {
    **dict.fromkeys(
        (RoomType.BATHROOM, RoomType.WC, RoomType.EN_SUITE),
        frozenset[What](("bed", "sofa", "table", "tv", "kitchen", "desk", "car")),
    ),
    **dict.fromkeys(
        (RoomType.GARAGE, RoomType.PLANT_ROOM, RoomType.STAIRCASE),
        _BATH | {"bed", "sofa", "table", "chair", "tv", "kitchen", "desk"},
    ),
    **dict.fromkeys(
        (RoomType.ENTRANCE, RoomType.HALL, RoomType.CORRIDOR, RoomType.WALK_IN_CLOSET),
        _BATH | {"bed", "kitchen", "car"},
    ),
    **dict.fromkeys(
        (RoomType.LIVING, RoomType.DINING, RoomType.STUDY, RoomType.OPEN_KITCHEN_LIVING),
        _BATH | {"bed", "car"},
    ),
    RoomType.KITCHEN: _BATH | {"bed", "car"},
    RoomType.BEDROOM: frozenset[What](("kitchen", "car")),
}


def that_fit(seen: Sequence[Seen], reading: PlanReading, parts: Parts | None = None) -> list[Seen]:
    """Without what cannot stand in its room as the drawing names it, and what stands in none."""
    uses = {r.ref: r.room_type for r in reading.rooms}
    kept: list[Seen] = []
    for ref, things in by_room(reading, seen, parts).items():
        use = uses[ref]
        never = _NOT_THERE.get(use, frozenset()) if use is not None else frozenset()
        kept += [s for s in things if s.what not in never]
    return kept


def with_wash_stands(
    seen: Sequence[Seen], reading: PlanReading, parts: Parts | None = None
) -> list[Seen]:
    """What was taken for a kitchen in a bathroom is its basin; next to a basin it goes."""
    uses = {r.ref: r.room_type for r in reading.rooms}
    out: list[Seen] = []
    for ref, things in by_room(reading, seen, parts).items():
        basin = any(s.what == "basin" for s in things)
        for s in things:
            if s.what == "kitchen" and uses[ref] in (RoomType.BATHROOM, RoomType.WC):
                if not basin:
                    out.append(Seen("basin", s.box))
                basin = True
            else:
                out.append(s)
    return out


KITCHENS = (RoomType.KITCHEN, RoomType.OPEN_KITCHEN_LIVING)


ROOM_NAMES = {
    RoomType.GARAGE: "Garage",
    RoomType.BEDROOM: "Bedroom",
    RoomType.OPEN_KITCHEN_LIVING: "Kitchen and living room",
    RoomType.KITCHEN: "Kitchen",
    RoomType.BATHROOM: "Bathroom",
    RoomType.WC: "WC",
    RoomType.LIVING: "Living room",
    RoomType.STUDY: "Study",
    RoomType.DINING: "Dining room",
}


def with_room_types(
    reading: PlanReading, seen: Sequence[Seen], parts: Parts | None = None
) -> PlanReading:
    """The reading with the types (and names) its furniture gives to rooms that have no type."""
    things = by_room(reading, seen, parts)
    counts: dict[str, int] = {}
    rooms = []
    for r in reading.rooms:
        kind = room_type(things[r.ref]) if r.room_type is None else None
        if kind is not None:
            name = ROOM_NAMES[kind]
            counts[name] = counts.get(name, 0) + 1
            label = name if counts[name] == 1 else f"{name} {counts[name]}"
            label = label if re.fullmatch(r"Room \d+", r.name) else r.name  # a written name stays
            r = r.model_copy(update={"room_type": kind, "name": label})
        rooms.append(r)
    return reading.model_copy(update={"rooms": rooms})


def storeys(plans: Sequence[tuple[PlanReading, Sequence[Seen]]]) -> list[int]:
    """The storey of each plan of one house (0 = ground), in the order the plans were given.

    A car and a kitchen speak for the ground floor, a front door a little, beds for a floor
    higher up. Plans that say equally much keep their order on the page."""

    def ground(plan: tuple[PlanReading, Sequence[Seen]]) -> float:
        reading, seen = plan
        has = [s.what for s in seen]
        score = 4.0 * ("car" in has) + 3.0 * ("kitchen" in has)
        score += 1.0 * any(d.b == "outside" for d in reading.doors)
        return score - 0.75 * min(4, has.count("bed"))

    order = sorted(range(len(plans)), key=lambda i: (-ground(plans[i]), i))
    out = [0] * len(plans)
    for storey, i in enumerate(order):
        out[i] = storey
    return out


# --- placing ----------------------------------------------------------------------------------


@dataclass
class _Spot:
    what: What
    kind: FurnitureKind
    x: float
    y: float
    w: float  # along x
    h: float  # along y


def _kind(s: _Spot, others: Sequence[_Spot], wall_gap: float) -> FurnitureKind:
    long, short = max(s.w, s.h), min(s.w, s.h)

    def close(what: What, reach: float) -> int:
        return sum(
            o.what == what
            and abs(o.x - s.x) < (o.w + s.w) / 2 + reach
            and abs(o.y - s.y) < (o.h + s.h) / 2 + reach
            for o in others
            if o is not s
        )

    if s.what == "sofa":
        return F.ARMCHAIR if long < 1.3 else F.SOFA
    if s.what == "table":
        if long < 0.8 and close("bed", 0.35):
            return F.NIGHTSTAND
        return (
            F.DINING_TABLE
            if (close("chair", 0.3) >= 2 and long > 0.75) or long > 1.7
            else F.COFFEE_TABLE
        )
    if s.what == "cupboard":
        return F.BOOKSHELF if short < 0.46 else F.WARDROBE
    if s.what == "kitchen":
        if wall_gap > 0.6 and long > 0.95:
            return F.KITCHEN_ISLAND
        return F.FRIDGE if long < 0.95 else F.KITCHEN_COUNTER
    return {
        "bed": F.BED,
        "chair": F.CHAIR,
        "tv": F.TV_UNIT,
        "desk": F.DESK,
        "toilet": F.TOILET,
        "basin": F.BASIN,
        "bath": F.BATHTUB,
        "shower": F.SHOWER,
    }[s.what]


def _gap(inner: Polygon, x: float, y: float, way: Point) -> float:
    """From a point to the wall in a direction."""
    ray = LineString([(x, y), (x + 60 * way[0], y + 60 * way[1])])
    return float(ray.intersection(inner.boundary).distance(ShapelyPoint(x, y)))


def _fit(v: float, span: tuple[float, float]) -> float:
    return min(max(v, span[0]), span[1])


def _off(v: float, span: tuple[float, float]) -> float:
    """How far a size is from the usual ones (0 = inside them)."""
    return abs(math.log(max(v, 0.05) / _fit(v, span)))


def _before(opening: Sequence[Point]) -> Polygon:
    """The floor in front of and behind a door: its opening, longer across the wall only."""
    (ax, ay), (bx, by) = max(
        zip(opening, [*opening[1:], opening[0]], strict=True), key=lambda e: math.dist(*e)
    )
    n = math.dist((ax, ay), (bx, by)) or 1.0
    ox, oy = -(by - ay) / n, (bx - ax) / n  # across the wall
    across = [(x - ax) * ox + (y - ay) * oy for x, y in opening]
    lo, hi = min(across) - DOOR_FREE, max(across) + DOOR_FREE
    ends = ((ax, ay, lo), (bx, by, lo), (bx, by, hi), (ax, ay, hi))
    return Polygon([(x + k * ox, y + k * oy) for x, y, k in ends])


def _front(
    s: _Spot, others: Sequence[_Spot], inner: Polygon, counter: Point | None = None
) -> Point:
    """Which way a thing looks: away from its wall, a chair to its table, a sofa to the TV, a
    fridge as the kitchen `counter` beside it."""
    usual = USUAL[s.kind]
    goals: dict[FurnitureKind, tuple[What, ...]] = {
        F.CHAIR: ("table", "desk"),
        F.SOFA: ("tv",),
        F.ARMCHAIR: ("tv", "table"),
    }
    goal = min(
        (o for o in others if o is not s and o.what in goals.get(s.kind, ())),
        key=lambda o: (math.hypot(o.x - s.x, o.y - s.y), o.x, o.y),
        default=None,
    )

    def cost(way: Point) -> float:
        width, depth = (s.w, s.h) if abs(way[1]) > 0.5 else (s.h, s.w)
        out = 3 * (_off(width, usual.width) + _off(depth, usual.depth))
        if usual.wall:
            out += min(1.5, max(0.0, _gap(inner, s.x, s.y, (-way[0], -way[1])) - depth / 2))
        if s.kind == F.FRIDGE and way == counter:
            out -= 0.5
        if goal is not None:
            dx, dy = goal.x - s.x, goal.y - s.y
            out -= (way[0] * dx + way[1] * dy) / (math.hypot(dx, dy) or 1.0)
        return round(out, 6)

    return min(SIDES, key=lambda way: (cost(way), SIDES.index(way)))


def _placed(s: _Spot, way: Point, inner: Polygon) -> tuple[Polygon, float, float] | None:
    """Its footprint, width and depth: a usual size, against its wall, inside the room."""
    usual = USUAL[s.kind]
    along_x = abs(way[1]) > 0.5
    width, depth = (s.w, s.h) if along_x else (s.h, s.w)
    back = (-way[0], -way[1])
    gap = _gap(inner, s.x, s.y, back) - depth / 2
    width, new_depth = _fit(width, usual.width), _fit(depth, usual.depth)
    x, y = s.x, s.y
    if gap < NEAR_WALL and (usual.wall or gap < 0.1):
        shift = gap + (depth - new_depth) / 2  # its back to the wall
        x, y = x + back[0] * shift, y + back[1] * shift
    depth = new_depth
    x0, y0, x1, y1 = inner.bounds
    w, h = (width, depth) if along_x else (depth, width)
    if w > x1 - x0 and along_x:
        w = width = x1 - x0
    if h > y1 - y0 and not along_x:
        h = width = y1 - y0
    if width < 0.8 * usual.width[0] or w > x1 - x0 + 1e-6 or h > y1 - y0 + 1e-6:
        return None
    x, y = min(max(x, x0 + w / 2), x1 - w / 2), min(max(y, y0 + h / 2), y1 - h / 2)
    foot = shapely_box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)
    if foot.difference(inner).area > 0.03 * foot.area:
        return None
    return foot, width, depth


def place_things(
    model: BuildingModel,
    level_id: uuid.UUID,
    reading: PlanReading,
    seen: Sequence[Seen],
    ids: Callable[[str], uuid.UUID],
    parts: Parts | None = None,
) -> tuple[list[Element], list[str]]:
    """The furniture of one storey, each thing where it is drawn in its room, and what was left
    out. Rooms are matched by name: the reading's names must be the model's and be unique."""
    here = [e for e in model.elements if e.level_id == level_id]
    walls = {e.id: wall_frame(e) for e in here if isinstance(e, Wall)}
    solid = unary_union([Polygon(w.footprint()) for w in walls.values()])
    doors = [
        _before(walls[r.target_id].footprint(*opening_span(d)))
        for d in here
        if isinstance(d, Door)
        for r in d.relationships
        if r.kind == RelationshipKind.HOSTED_BY and r.target_id in walls
    ]
    rooms = {r.name: r for r in here if isinstance(r, Room)}
    boxes = _boxes(reading, parts)
    names = [r.name for r in reading.rooms]
    out: list[Element] = []
    left: dict[str, int] = {}
    counts: dict[str, int] = {}
    for ref, things in by_room(reading, seen, parts).items():
        name = next(r.name for r in reading.rooms if r.ref == ref)
        things = [t for t in things if t.what != "car"]
        room = rooms.get(name) if names.count(name) == 1 else None
        if not things:
            continue
        if room is None:
            left["in rooms that were not built"] = left.get(
                "in rooms that were not built", 0
            ) + len(things)
            continue
        shape = Polygon(to_absolute(room.properties.boundary, room.position, room.rotation))
        free = shape.difference(solid)
        if isinstance(free, MultiPolygon):
            free = max(free.geoms, key=lambda g: g.area)
        if not isinstance(free, Polygon):
            continue
        x0, y0, x1, y1 = shape.bounds
        bs = boxes[ref]
        u0, u1 = min(b.x0 for b in bs), max(b.x1 for b in bs)
        v0, v1 = min(b.y0 for b in bs), max(b.y1 for b in bs)
        kx, ky = (x1 - x0) / (u1 - u0), (y1 - y0) / (v1 - v0)
        spots = [
            _Spot(
                t.what,
                F.CHAIR,
                x0 + (t.centre[0] - u0) * kx,
                y1 - (t.centre[1] - v0) * ky,
                (t.box[2] - t.box[0]) * kx,
                (t.box[3] - t.box[1]) * ky,
            )
            for t in things
        ]
        for s in spots:
            wall = min(_gap(free, s.x, s.y, way) - (s.w if way[0] else s.h) / 2 for way in SIDES)
            s.kind = _kind(s, spots, wall)
        taken: list[tuple[FurnitureKind, Polygon]] = []
        counter: Point | None = None
        # Large things first; a small one that would stand in a large one is left out.
        for s in sorted(spots, key=lambda s: (-s.w * s.h, s.x, s.y)):
            way = _front(s, spots, free, counter)
            if s.kind == F.KITCHEN_COUNTER and counter is None:
                counter = way
            put = _placed(s, way, free)
            why = None
            if put is None:
                why = "with no room for them"
            elif any(put[0].intersection(d).area > 0.05 * put[0].area for d in doors):
                why = "in front of a door"
            elif any(
                put[0].intersection(p).area > (0.6 if F.CHAIR in (s.kind, k) else 0.1) * put[0].area
                for k, p in taken
            ):
                why = "inside another thing"
            if put is None or why is not None:
                left[why or ""] = left.get(why or "", 0) + 1
                continue
            foot, width, depth = put
            taken.append((s.kind, foot))
            usual = USUAL[s.kind]
            slug = f"furniture:{room.semantic_key}:{s.kind.value}"
            counts[slug] = counts.get(slug, 0) + 1
            key = f"{slug}:{counts[slug]}"
            cx, cy = foot.centroid.x, foot.centroid.y
            out.append(
                Furniture(
                    id=ids(key),
                    name=s.kind.value.replace("_", " ").capitalize(),
                    layer=Layer.FURNITURE,
                    level_id=level_id,
                    position=Vec3(x=round(cx, 3), y=round(cy, 3), z=0),
                    rotation=Rotation(z=math.atan2(way[0], -way[1])),
                    material_id=usual.material,
                    relationships=[
                        Relationship(kind=RelationshipKind.LOCATED_IN, target_id=room.id)
                    ],
                    origin=Origin.USER,
                    semantic_key=key,
                    dimensions=FurnitureDimensions(
                        width=round(width, 3), depth=round(depth, 3), height=usual.height
                    ),
                    properties=FurnitureProperties(furniture_kind=s.kind, asset_id=None),
                )
            )
    notes = [f"{n} piece(s) of furniture {why}: left out." for why, n in sorted(left.items())]
    return out, notes
