"""Training pictures of floor plans, every pixel named (docs/recognizer.md, R3).

    python -m evals.recognizer.plans OUT --count 1000 [--start 0] [--workers 4]

The layout engine designs a random house with rooms; each storey is drawn the way plans on house
sheets look: black, grey, coloured or outlined walls, furniture, names, sizes. OUT gets
images/<seed>.jpg, classes/<seed>.png (PLAN_CLASSES) and things/<seed>.png (THINGS).
A seed always gives the same picture."""

import argparse
import math
import random
import uuid
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from app.modules.building.elements import Door, Furniture, Room, Slab, Stair, Wall, Window
from app.modules.building.enums import DoorKind, DoorSwing, FurnitureKind, RoomType, SlabKind
from app.modules.building.geometry import Point, stair_region, to_absolute, wall_frame
from app.modules.building.hosting import opening_span
from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification
from app.modules.layout.engine import LayoutError, generate_layout
from evals.recognizer.houses import _data

# Outside = the paper around the house, with its texts and sizes. A door is its gap in the wall.
PLAN_CLASSES = ("outside", "floor", "wall", "window", "door", "stair", "terrace")
OUTSIDE, FLOOR, WALL, WINDOW, DOOR, STAIR, TERRACE = range(len(PLAN_CLASSES))
# What stands in the rooms, named in a second copy of the drawing.
THINGS = (
    *("nothing", "bed", "sofa", "table", "chair", "tv", "cupboard", "kitchen", "desk"),
    *("toilet", "basin", "bath", "shower", "car"),
)
_K = FurnitureKind
THING_OF = {
    **{_K.BED: "bed", _K.SOFA: "sofa", _K.ARMCHAIR: "sofa", _K.COFFEE_TABLE: "table"},
    **{_K.DINING_TABLE: "table", _K.NIGHTSTAND: "table", _K.CHAIR: "chair", _K.TV_UNIT: "tv"},
    **{_K.WARDROBE: "cupboard", _K.BOOKSHELF: "cupboard", _K.DESK: "desk"},
    **{_K.KITCHEN_COUNTER: "kitchen", _K.KITCHEN_ISLAND: "kitchen", _K.FRIDGE: "kitchen"},
    **{_K.TOILET: "toilet", _K.BASIN: "basin", _K.BATHTUB: "bath", _K.SHOWER: "shower"},
}
FINE = 2  # drawn this much larger, then made smaller: smooth lines
Color = tuple[int, int, int]
NAMES: dict[RoomType, tuple[str, ...]] = {
    RoomType.LIVING: ("LIVING", "Living room", "Гостиная", "Wohnzimmer", "Sala"),
    RoomType.OPEN_KITCHEN_LIVING: ("Living / Kitchen", "Кухня-гостиная", "Wohnen/Kochen"),
    RoomType.KITCHEN: ("KITCHEN", "Kitchen", "Кухня", "Küche", "Cocina"),
    RoomType.DINING: ("DINING", "Dining room", "Столовая", "Essen"),
    RoomType.BEDROOM: ("BEDROOM", "Bedroom", "Спальня", "Schlafen", "Dormitorio"),
    RoomType.BATHROOM: ("BATH", "Bathroom", "Ванная", "Bad", "Санузел"),
    RoomType.WC: ("WC", "Туалет", "Toilet"),
    RoomType.GARAGE: ("GARAGE", "Double garage", "Гараж"),
    RoomType.CORRIDOR: ("Hall", "Холл", "Diele", "Коридор"),
    RoomType.STUDY: ("OFFICE", "Study", "Кабинет"),
}


def random_program(seed: int) -> BuildingSpecification:
    """A house by its rooms: the layout engine places the walls."""
    rng = random.Random(seed)  # noqa: S311
    storeys = rng.choice((1, 1, 2, 2, 2, 3))
    up = storeys - 1
    rooms: list[dict[str, object]] = []

    def add(kind: str, level: int, low: float, high: float, count: int = 1) -> None:
        size = round(rng.uniform(low, high), 1)
        rooms.append(
            {"key": kind, "type": kind, "level": level, "count": count, "target_area_m2": size}
        )

    add("living", 0, 20, 42)
    add("kitchen", 0, 10, 20)
    add("bedroom", up, 11, 20, rng.randint(2, 4))
    add("bathroom", up, 5, 9)
    if rng.random() < 0.6:
        add("dining", 0, 10, 18)
    if up or rng.random() < 0.4:
        add("wc", 0, 2, 3.5)
    if rng.random() < 0.4:
        add("study", 0, 9, 14)
    if rng.random() < 0.4:
        add("laundry", 0, 4, 7)
    if storeys == 3:
        add("storage", 1, 5, 12)
        rooms.append({"key": "guest", "type": "bedroom", "level": 1, "target_area_m2": 14})
    features: dict[str, object] = {}
    if rng.random() < 0.6:
        features["garage"] = {"cars": rng.choice((1, 2))}
    return BuildingSpecification.model_validate(
        {
            "schema_version": "1.6.0",
            "name": f"Training plan {seed}",
            "targets": {"storeys": storeys},
            "rooms": rooms,
            "features": features,
            "style": {"window_style": rng.choice(("standard", "large", "panoramic"))},
        }
    )


def random_plan_house(seed: int) -> BuildingModel | None:
    """The designed house, or None when this seed's rooms cannot be laid out."""
    profile, materials = _data()
    try:
        return generate_layout(
            random_program(seed),
            profile,
            id_namespace=uuid.UUID(int=seed),
            material_ids=materials,
        ).model
    except (LayoutError, ValueError):
        return None


class _Sheet:
    """The drawing and its named copy, in metres turned and mirrored onto the paper."""

    def __init__(self, bounds: tuple[float, ...], rng: random.Random, paper: Color) -> None:
        turn, flip = rng.randrange(4), rng.random() < 0.5
        x0, y0, x1, y1 = bounds
        self.mid = ((x0 + x1) / 2, (y0 + y1) / 2)
        c, s = round(math.cos(turn * math.pi / 2)), round(math.sin(turn * math.pi / 2))
        self.turn = (c * (-1 if flip else 1), -s, s * (-1 if flip else 1), c)
        wide, high = ((x1 - x0), (y1 - y0)) if turn % 2 == 0 else ((y1 - y0), (x1 - x0))
        self.scale = rng.uniform(330, 620) / max(wide, high) * FINE
        self.half = (wide * self.scale / 2, high * self.scale / 2)
        least = rng.choice((-6, 2, 12))  # some plans are cut off close to (or in) their walls
        left, top, right, low = (rng.uniform(least, 90) * FINE for _ in range(4))
        self.size = (
            round(2 * self.half[0] + left + right),
            round(2 * self.half[1] + top + low),
        )
        self.at = (left + self.half[0], top + self.half[1])
        self.image = Image.new("RGB", self.size, paper)
        self.named = Image.new("L", self.size, OUTSIDE)
        self.things = Image.new("L", self.size, 0)
        self.draw, self.name = ImageDraw.Draw(self.image), ImageDraw.Draw(self.named)
        self.thing = ImageDraw.Draw(self.things)

    def px(self, p: Point) -> Point:
        a, b, c, d = self.turn
        x, y = p[0] - self.mid[0], p[1] - self.mid[1]
        return (
            self.at[0] + (a * x + b * y) * self.scale,
            self.at[1] - (c * x + d * y) * self.scale,
        )

    def fill(self, shape: BaseGeometry, color: Color | None, name: int | None = None) -> None:
        parts = shape.geoms if isinstance(shape, MultiPolygon) else [shape]
        for part in parts:
            if not isinstance(part, Polygon) or part.is_empty:
                continue
            ring = [self.px((p[0], p[1])) for p in part.exterior.coords]
            holes = [[self.px((p[0], p[1])) for p in h.coords] for h in part.interiors]
            if holes:  # a frame of walls: the rooms inside keep what they show
                mask = Image.new("1", self.size)
                pen = ImageDraw.Draw(mask)
                pen.polygon(ring, fill=1)
                for hole in holes:
                    pen.polygon(hole, fill=0)
                if color is not None:
                    self.image.paste(color, mask=mask)
                if name is not None:
                    self.named.paste(name, mask=mask)
                continue
            if color is not None:
                self.draw.polygon(ring, fill=color)
            if name is not None:
                self.name.polygon(ring, fill=name)

    def line(self, points: list[Point], color: Color, wide: float) -> None:
        self.draw.line([self.px(p) for p in points], fill=color, width=max(1, round(wide * FINE)))

    def outline(self, shape: BaseGeometry, color: Color, wide: float) -> None:
        for part in shape.geoms if isinstance(shape, MultiPolygon) else [shape]:
            if isinstance(part, Polygon) and not part.is_empty:
                for ring in (part.exterior, *part.interiors):
                    self.line([(p[0], p[1]) for p in ring.coords], color, wide)


@dataclass(frozen=True)
class _Piece:
    """Something in a room: centre, turn (its front faces -y at 0), width and depth."""

    kind: FurnitureKind
    x: float
    y: float
    turn: float
    w: float
    d: float
    corner: bool = False  # a corner sofa, a bath across a corner

    def at(self, x: float, y: float) -> Point:
        c, s = math.cos(self.turn), math.sin(self.turn)
        return self.x + x * c - y * s, self.y + x * s + y * c

    def ring(self) -> list[Point]:
        w, d = self.w / 2, self.d / 2
        return [self.at(-w, -d), self.at(w, -d), self.at(w, d), self.at(-w, d)]


def _symbol(
    sheet: _Sheet, f: _Piece, ink: Color, wide: float, fill: Color | None, rng: random.Random
) -> None:
    """A piece of furniture from above; local frame: centre origin, the front faces -y."""
    w, d, at = f.w, f.d, f.at

    def shape(ring: list[Point]) -> None:
        if fill is not None:
            sheet.fill(Polygon(ring), fill)
        sheet.line([*ring, ring[0]], ink, wide)

    def box(x0: float, y0: float, x1: float, y1: float, soft: float = 0.0) -> None:
        if soft <= 0:
            shape([at(x0, y0), at(x1, y0), at(x1, y1), at(x0, y1)])
            return
        inner = Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)]).buffer(-soft)
        if isinstance(inner, Polygon) and not inner.is_empty:
            shape([at(p[0], p[1]) for p in inner.buffer(soft, quad_segs=4).exterior.coords])

    def oval(x: float, y: float, rx: float, ry: float) -> None:
        turns = [i * math.pi / 12 for i in range(24)]
        shape([at(x + rx * math.cos(t), y + ry * math.sin(t)) for t in turns])

    def stroke(*points: Point) -> None:
        sheet.line([at(x, y) for x, y in points], ink, wide)

    k = FurnitureKind
    kind = f.kind
    named = THINGS.index(THING_OF[kind])
    if f.corner:
        _corner_piece(sheet, f, shape, stroke, named, rng)
        return
    sheet.thing.polygon([sheet.px(p) for p in f.ring()], fill=named)
    soft = rng.choice((0.0, 0.0, 0.06, 0.12)) if min(w, d) > 0.3 else 0.0
    if kind == k.TOILET:
        box(-w / 2, d * 0.2, w / 2, d / 2)
        oval(0, -d * 0.12, w * 0.4, d * 0.36)
        return
    if kind in (k.DINING_TABLE, k.COFFEE_TABLE) and rng.random() < 0.3:
        oval(0, 0, w / 2, d / 2)
        return
    if kind == k.CHAIR and rng.random() < 0.3:
        oval(0, 0, w / 2, d / 2)
        return
    if kind == k.BATHTUB and rng.random() < 0.3:  # standing free
        oval(0, 0, w / 2, d / 2)
        oval(0, 0, w * 0.42, d * 0.38)
        return
    if kind == k.BASIN and rng.random() < 0.3:
        oval(0, 0, w / 2, d / 2)
        return
    box(-w / 2, -d / 2, w / 2, d / 2, soft)
    if kind == k.BED:
        if rng.random() < 0.15:  # coloured pillows
            fill = (rng.randint(60, 200), rng.randint(90, 210), rng.randint(40, 180))
        n = 2 if w > 1.2 else 1
        for i in range(n):
            x = -w / 2 + (i + 0.5) * w / n
            box(x - w / n * 0.38, d * 0.28, x + w / n * 0.38, d * 0.45, soft / 2)
        look = rng.randrange(4)
        if look == 0:
            stroke((-w / 2, d * 0.15), (w / 2, d * 0.15))
        elif look == 1:  # the blanket turned back at a corner
            stroke((-w / 2, d * 0.15), (w * 0.1, d * 0.15), (w / 2, -d * 0.1))
            stroke((w * 0.1, d * 0.15), (w * 0.15, -d * 0.08), (w / 2, -d * 0.1))
        elif look == 2:
            stroke((-w / 2, d * 0.2), (w / 2, d * 0.2))
            stroke((-w / 2, d * 0.1), (w / 2, d * 0.1))
    elif kind in (k.SOFA, k.ARMCHAIR):
        arm = min(0.17, w * 0.2)
        box(-w / 2, d * 0.25, w / 2, d / 2)
        stroke((-w / 2 + arm, -d / 2), (-w / 2 + arm, d / 4))
        stroke((w / 2 - arm, -d / 2), (w / 2 - arm, d / 4))
        if kind == k.SOFA and rng.random() < 0.7:  # its cushions
            n = 3 if w > 1.9 else 2
            for i in range(1, n):
                x = -w / 2 + arm + (w - 2 * arm) * i / n
                stroke((x, -d / 2), (x, d / 4))
    elif kind == k.CHAIR and rng.random() < 0.7:
        box(-w / 2, d * 0.3, w / 2, d / 2)
    elif kind == k.TV_UNIT:
        look = rng.randrange(3)
        if look == 0:
            stroke((-w * 0.375, 0), (w * 0.375, 0))
        elif look == 1:  # the screen from above
            box(-w * 0.35, -d * 0.12, w * 0.35, d * 0.05)
        else:
            stroke((-w * 0.35, d * 0.1), (0, -d * 0.05), (w * 0.35, d * 0.1))
    elif kind in (k.BATHTUB, k.BASIN):
        if rng.random() < 0.6:
            oval(0, 0, w * 0.4, d * 0.36)
        else:
            box(-w * 0.42, -d * 0.38, w * 0.42, d * 0.38, min(w, d) * 0.25)
        if rng.random() < 0.5:
            oval(w * 0.3 if kind == k.BATHTUB else 0, 0, 0.04, 0.04)
    elif kind == k.SHOWER:
        look = rng.randrange(3)
        if look != 1:
            stroke((-w / 2, -d / 2), (w / 2, d / 2))
        if look == 0:
            stroke((-w / 2, d / 2), (w / 2, -d / 2))
        if look:
            oval(0, 0, 0.06, 0.06)
    elif kind == k.KITCHEN_COUNTER and w > 1.5:
        side = 1 if rng.random() < 0.5 else -1
        _cooktop(shape, oval, -side * w / 4, rng)
        u = side * w / 4
        box(u - 0.25, -d * 0.3, u + 0.25, d * 0.3, rng.choice((0.0, 0.08)))
        if rng.random() < 0.4:
            box(u + 0.28, -d * 0.3, u + 0.6, d * 0.3)
    elif kind == k.KITCHEN_ISLAND and rng.random() < 0.6:
        if rng.random() < 0.5:
            _cooktop(shape, oval, rng.uniform(-0.2, 0.2) * w, rng)
        else:
            box(-0.3, -d * 0.25, 0.3, d * 0.25, 0.04)
    elif kind == k.FRIDGE and rng.random() < 0.6:
        stroke((-w / 2, -d / 2), (w / 2, d / 2))
    elif kind in (k.WARDROBE, k.BOOKSHELF):
        look = rng.randrange(4)
        if look == 0:
            stroke((-w / 2, 0), (w / 2, 0))
        elif look == 1:  # clothes on a rail
            stroke((-w / 2, 0), (w / 2, 0))
            for i in range(1, round(w / 0.12)):
                x = -w / 2 + i * 0.12
                lean = rng.uniform(-0.04, 0.04)
                stroke((x - lean, -d * 0.35), (x + lean, d * 0.35))
        elif look == 2:
            stroke((-w / 2, -d / 2), (w / 2, d / 2))
            stroke((-w / 2, d / 2), (w / 2, -d / 2))


Draw = Callable[[list[Point]], None]


def _cooktop(shape: Draw, oval: Callable[..., None], x: float, rng: random.Random) -> None:
    """The rings of a cooktop around a middle, sometimes in rings and with its plate."""
    twice = rng.random() < 0.4
    for u in (-0.15, 0.15):
        for v in (-0.13, 0.13) if rng.random() < 0.8 else (0.0,):
            oval(x + u, v, 0.1, 0.1)
            if twice:
                oval(x + u, v, 0.05, 0.05)


def _corner_piece(
    sheet: _Sheet,
    f: _Piece,
    shape: Draw,
    stroke: Callable[..., None],
    named: int,
    rng: random.Random,
) -> None:
    """A corner sofa, or a bath across the corner of a room."""
    w, d, at = f.w / 2, f.d / 2, f.at
    if f.kind == FurnitureKind.BATHTUB:
        turns = [i * math.pi / 16 for i in range(9)]
        ring = [(-w, d), *((-w + 2 * w * math.cos(a), d - 2 * d * math.sin(a)) for a in turns)]
        shape([at(x, y) for x, y in ring])
        shape([at(-w + (x + w) * 0.8 + 0.08, d + (y - d) * 0.8 - 0.08) for x, y in ring])
    else:
        s = min(0.95, d * 0.9)  # how deep its seats are
        ring = [(-w, d), (w, d), (w, d - s), (-w + s, d - s), (-w + s, -d), (-w, -d)]
        shape([at(x, y) for x, y in ring])
        b = 0.22
        stroke((w, d - b), (-w + b, d - b), (-w + b, -d))
        for i in range(1, n := rng.randint(2, 4)):
            u = -w + s + (2 * w - s) * i / n
            stroke((u, d - b), (u, d - s))
        stroke((-w + b, d - s), (-w + s, d - s), (-w + s, d - b))
    sheet.thing.polygon([sheet.px(at(x, y)) for x, y in ring], fill=named)


def _varied(f: Furniture, rng: random.Random) -> _Piece:
    """A piece of the house in another usual size; its back stays where it is."""
    k = f.properties.furniture_kind
    w, d = f.dimensions.width, f.dimensions.depth
    piece = _Piece(k, f.position.x, f.position.y, f.rotation.z, w, d)
    if k == FurnitureKind.BED and rng.random() < 0.3:
        return replace(piece, w=rng.uniform(0.85, 1.1))
    if k == FurnitureKind.SOFA and rng.random() < 0.3:
        deep = rng.uniform(1.4, 2.0)
        x, y = piece.at(0, (d - deep) / 2)
        return replace(piece, x=x, y=y, d=deep, corner=True)
    if k in (FurnitureKind.KITCHEN_COUNTER, FurnitureKind.TV_UNIT, FurnitureKind.WARDROBE):
        return replace(piece, w=w * rng.uniform(0.7, 1.0))
    return piece


def _more(
    sheet: _Sheet,
    room: Room,
    shape: Polygon,
    taken: list[Polygon],
    look: Callable[[_Piece], None],
    ink: Color,
    wide: float,
    rng: random.Random,
) -> None:
    """Further things in a room, wherever there is place: what the templates never put there,
    and plants, washing machines and rugs, which are no furniture we build."""
    k, kind = FurnitureKind, room.properties.room_type
    wet = kind in (RoomType.BATHROOM, RoomType.EN_SUITE, RoomType.WC, RoomType.LAUNDRY)
    sleep = kind in (RoomType.BEDROOM, RoomType.STUDY)
    choices: list[tuple[FurnitureKind | None, float, float, bool]] = [(None, 0.6, 0.6, False)]
    if wet:
        choices += [(k.BATHTUB, 1.4, 1.4, True), (k.SHOWER, 0.9, 0.9, False)]
        choices += [(k.BASIN, 1.3, 0.5, False), (k.TOILET, 0.4, 0.65, False)]
        choices += [(k.BASIN, 0.55, 0.42, False), (k.BATHTUB, 1.7, 0.75, False)]
    elif sleep:
        choices += [(k.BED, 0.9, 2.0, False), (k.DESK, 1.3, 0.65, False)]
        choices += [(k.ARMCHAIR, 0.8, 0.8, False), (k.BOOKSHELF, 1.2, 0.35, False)]
        choices += [(k.TV_UNIT, 1.5, 0.4, False), (k.WARDROBE, 1.6, 0.6, False)]
    elif kind != RoomType.GARAGE:
        choices += [(k.SOFA, 2.4, 1.9, True), (k.ARMCHAIR, 0.85, 0.85, False)]
        choices += [(k.KITCHEN_COUNTER, 2.0, 0.6, False), (k.BOOKSHELF, 1.4, 0.35, False)]
        choices += [(k.TV_UNIT, 1.8, 0.4, False), (k.SOFA, 1.8, 0.9, False)]
        choices += [(k.DINING_TABLE, 1.2, 1.2, False), (k.KITCHEN_ISLAND, 1.8, 0.9, False)]
    x0, y0, x1, y1 = shape.bounds
    for _ in range(rng.randint(0, 4)):
        what, w, d, corner = rng.choice(choices)
        w, d = w * rng.uniform(0.85, 1.15), d * rng.uniform(0.9, 1.1)
        if corner and what == k.BATHTUB:
            d = w
        for _ in range(12):
            quarter = rng.randrange(4)
            hx, hy = (w / 2, d / 2) if quarter % 2 == 0 else (d / 2, w / 2)
            if hx * 2 > x1 - x0 - 0.4 or hy * 2 > y1 - y0 - 0.4:
                continue
            m = 0.17
            x, y = rng.uniform(x0 + hx + m, x1 - hx - m), rng.uniform(y0 + hy + m, y1 - hy - m)
            if rng.random() < 0.85:  # its back to a wall
                x = (x, x0 + hx + m, x, x1 - hx - m)[quarter]
                y = (y1 - hy - m, y, y0 + hy + m, y)[quarter]
            foot = Polygon([(x - hx, y - hy), (x + hx, y - hy), (x + hx, y + hy), (x - hx, y + hy)])
            if not shape.buffer(-0.1).contains(foot) or any(foot.intersects(o) for o in taken):
                continue
            taken.append(foot.buffer(0.08))
            if what is None:
                _nothing(sheet, x, y, w / 2, ink, wide, wet, rng)
                break
            piece = _Piece(what, x, y, quarter * math.pi / 2, w, d, corner)
            look(piece)
            if what == k.DESK:
                cx, cy = piece.at(0, -d / 2 - 0.2)
                look(_Piece(k.CHAIR, cx, cy, piece.turn + math.pi + rng.uniform(-1, 1), 0.5, 0.5))
            if what in (k.DINING_TABLE, k.KITCHEN_ISLAND):
                for i in range(n := rng.randint(2, 4)):  # chairs or stools along it
                    cx, cy = piece.at((i + 0.5) * w / n - w / 2, -d / 2 - 0.25)
                    look(_Piece(k.CHAIR, cx, cy, piece.turn + math.pi, 0.38, 0.38))
            break


def _nothing(
    sheet: _Sheet,
    x: float,
    y: float,
    size: float,
    ink: Color,
    wide: float,
    wet: bool,
    rng: random.Random,
) -> None:
    """A plant, or a washing machine: drawn, and named nothing."""
    if wet or rng.random() < 0.25:
        ring = _square(x, y, size)
        sheet.line([*ring, ring[0]], ink, wide)
        turns = [i * math.pi / 10 for i in range(21)]
        far = size * 0.65
        sheet.line([(x + far * math.cos(a), y + far * math.sin(a)) for a in turns], ink, wide)
        return
    arms, curl = rng.randint(6, 16), rng.uniform(-0.8, 0.8)
    for i in range(arms):
        a = i * 2 * math.pi / arms + rng.uniform(-0.15, 0.15)
        far = size * rng.uniform(0.7, 1.1)
        middle = (
            x + far * 0.55 * math.cos(a + curl * 0.4),
            y + far * 0.55 * math.sin(a + curl * 0.4),
        )
        tip = (x + far * math.cos(a + curl), y + far * math.sin(a + curl))
        sheet.line([(x, y), middle, tip], ink, wide)


def _car(sheet: _Sheet, room: Room, ink: Color, wide: float) -> None:
    ring = to_absolute(room.properties.boundary, room.position, room.rotation)
    x0, y0, x1, y1 = Polygon(ring).bounds
    long_y = y1 - y0 >= x1 - x0
    n = max(1, int(((x1 - x0) if long_y else (y1 - y0)) / 2.7))
    for i in range(n):
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if long_y:
            cx = x0 + (i + 0.5) * (x1 - x0) / n
        else:
            cy = y0 + (i + 0.5) * (y1 - y0) / n
        for w, d in ((1.8, 4.4), (1.5, 2.2), (1.2, 1.2)):
            if w == 1.8:
                u, v = (0.9, 2.2) if long_y else (2.2, 0.9)
                spot = [(cx - u, cy - v), (cx + u, cy - v), (cx + u, cy + v), (cx - u, cy + v)]
                sheet.thing.polygon([sheet.px(p) for p in spot], fill=THINGS.index("car"))
            a, b = (w / 2, d / 2) if long_y else (d / 2, w / 2)
            shape = Polygon(
                [(cx - a, cy - b), (cx + a, cy - b), (cx + a, cy + b), (cx - a, cy + b)]
            )
            sheet.outline(shape.buffer(-0.2).buffer(0.2), ink, wide)


def plan_picture(
    model: BuildingModel, level: uuid.UUID, seed: int
) -> tuple[Image.Image, Image.Image, Image.Image]:
    """One storey as a plan drawing, with the PLAN_CLASSES and the THINGS number of each pixel."""
    rng = random.Random(seed)  # noqa: S311
    here = [e for e in model.elements if e.level_id == level]
    walls = {w.id: w for w in here if isinstance(w, Wall)}
    bodies = {}
    for w in walls.values():
        frame, half = wall_frame(w), w.dimensions.thickness / 2
        bodies[w.id] = Polygon(frame.footprint(-half, frame.length + half))
    solid: BaseGeometry = unary_union(list(bodies.values())).buffer(0.002)
    rooms = [r for r in here if isinstance(r, Room)]
    shapes = {
        r.id: Polygon(to_absolute(r.properties.boundary, r.position, r.rotation)) for r in rooms
    }
    # Its own dice: the drawings made before keep what they show.
    dice = random.Random(seed * 31 + 7)  # noqa: S311
    outer = max(
        (Polygon(g.exterior) for g in getattr(solid, "geoms", [solid])), key=lambda g: g.area
    )
    outer = Polygon(outer.exterior.simplify(0.01).coords)  # straight corners
    tower = _tower(outer, shapes, dice) if dice.random() < 0.3 else None
    if tower is not None:
        solid = unary_union([solid.difference(tower.inside), tower.wall])
        joined = unary_union([shapes[tower.room], tower.inside]).buffer(0.01).buffer(-0.01)
        shapes[tower.room] = max(getattr(joined, "geoms", [joined]), key=lambda g: g.area)
        around = unary_union([outer, tower.wall, tower.inside]).buffer(0.01).buffer(-0.01)
        outer = max(getattr(around, "geoms", [around]), key=lambda g: g.area)
    # Many real plans have outer walls of half a metre: the house grows outwards.
    extra = dice.uniform(0.05, 0.3) if dice.random() < 0.5 else 0.0
    if extra:
        solid = unary_union([solid, outer.buffer(extra, join_style="mitre").difference(outer)])
        solid = solid.buffer(0.002, join_style="mitre")
    decks = [
        Polygon(to_absolute(e.properties.outline, e.position, e.rotation))
        for e in here
        if isinstance(e, Slab)
        and (e.properties.slab_kind == SlabKind.BALCONY or "terrace" in e.semantic_key)
    ]
    whole = unary_union([solid, *shapes.values(), *decks])
    grey = rng.random() < 0.2  # a pale drawing, everything in light greys
    white = (255, 255, 255)
    paper = rng.choice((white, white, white, (246, 244, 238), (240, 240, 240), (228, 236, 242)))
    v = rng.randint(130, 190) if grey else rng.randint(0, 70)
    ink = (v, v, v)
    pale = tuple(min(235, c + rng.randint(30, 110)) for c in ink)
    soft: Color = (pale[0], pale[1], pale[2])
    dark = ((60, 75, 95), (90, 60, 45), (95, 95, 95), (35, 35, 35))
    wall_look = rng.choice(("solid", "solid", "solid", "tint", "open", "hatch", "pale"))
    faint = dice.random() < 0.3  # walls hardly darker than the paper, between thin lines
    wall_look = "faint" if faint else wall_look
    wall_ink = ink if wall_look != "tint" or grey else rng.choice(dark)
    thin = rng.uniform(0.6, 1.3)
    sheet = _Sheet(whole.bounds, rng, paper)
    # Floors
    floor_look = rng.choice(("plain", "plain", "white", "pastel", "wood"))
    for deck in decks:
        inside = deck.difference(unary_union([solid, *shapes.values()]))
        sheet.fill(inside, rng.choice((paper, (235, 232, 224), (225, 235, 222))), TERRACE)
        sheet.outline(deck, soft, thin)
    # All between the outer walls is inside, also the open space beside a stair.
    for part in solid.geoms if isinstance(solid, MultiPolygon) else [solid]:
        if isinstance(part, Polygon):
            sheet.fill(Polygon(part.exterior), None, FLOOR)
    for r in rooms:
        color: Color = paper if floor_look == "plain" else white
        if floor_look == "pastel":
            color = (rng.randint(190, 255), rng.randint(190, 255), rng.randint(190, 255))
        elif floor_look == "wood":
            t = rng.randint(-12, 12)
            color = (
                (226 + t, 208 + t, 180 + t) if r.properties.zone != "service" else (222, 228, 232)
            )
        outdoor = r.properties.room_type in (RoomType.BALCONY, RoomType.TERRACE)
        sheet.fill(shapes[r.id], color, TERRACE if outdoor else FLOOR)
        if floor_look == "wood" and rng.random() < 0.5:
            x0, y0, x1, y1 = shapes[r.id].bounds
            darker = (color[0] - 14, color[1] - 14, color[2] - 14)
            for i in range(1, int((y1 - y0) / 0.25)):
                sheet.line([(x0, y0 + i * 0.25), (x1, y0 + i * 0.25)], darker, 0.5)
    # Stairs, furniture, cars
    # An upper floor shows the stair that arrives there.
    stairs = [s for s in model.elements if isinstance(s, Stair)]
    for s in stairs:
        if level not in (s.level_id, s.properties.to_level_id) or s.properties.outside:
            continue
        sheet.fill(Polygon(stair_region(s)), None, STAIR)
        if rng.random() < 0.35:
            _turning_stair(sheet, stair_region(s), rng, ink, thin)
            continue
        n = max(3, round(s.dimensions.run_length / s.properties.tread_depth))
        for i in range(n + 1):
            x = s.dimensions.run_length * i / n
            step_line = stair_region(s, x, min(s.dimensions.run_length, x + 0.01))
            sheet.line([step_line[0], step_line[3]], ink, thin)
        sheet.outline(Polygon(stair_region(s)), ink, thin)
        ends = stair_region(s)
        sheet.line([_middle(ends[0], ends[2]), _middle(ends[1], ends[2])], ink, thin)
    if rng.random() < 0.85:
        piece_fill = rng.choice(
            (None, None, white, (238, 230, 216), (196, 170, 138), (170, 190, 150))
        )
        pieces = [_varied(f, rng) for f in here if isinstance(f, Furniture)]

        def look(piece: _Piece) -> None:
            _symbol(sheet, piece, soft if rng.random() < 0.5 else ink, thin, piece_fill, rng)

        for piece in pieces:
            look(piece)
        if rng.random() < 0.7:
            taken = [Polygon(q.ring()).buffer(0.08) for q in pieces]
            taken += [Polygon(stair_region(s)) for s in stairs]
            for o in here:  # and the floor before the doors
                if isinstance(o, Door):
                    for rel in o.relationships:
                        if rel.target_id in walls:
                            gap_ = Polygon(
                                wall_frame(walls[rel.target_id]).footprint(*opening_span(o))
                            )
                            taken.append(gap_.buffer(0.8))
            for r in rooms:
                _more(sheet, r, shapes[r.id], taken, look, ink, thin, rng)
        for r in rooms:
            if r.properties.room_type == RoomType.GARAGE and rng.random() < 0.7:
                _car(sheet, r, ink, thin)
    # Walls, then the gaps of windows and doors in them
    if wall_look in ("solid", "tint"):
        sheet.fill(solid, wall_ink, WALL)
    else:
        sheet.fill(solid, paper if wall_look == "open" else (225, 225, 225), WALL)
        if wall_look == "pale":  # soft grey walls, sometimes with a layer of insulation
            tone = rng.randint(170, 238)
            wall_ink = (tone - rng.randint(25, 110),) * 3
            sheet.fill(solid, (tone, tone, tone), WALL)
            if rng.random() < 0.5:
                sheet.fill(solid.buffer(-0.07), (tone - 22, tone - 22, tone - 22), WALL)
        if wall_look == "faint":
            tone = dice.randint(222, 246)
            wall_ink = (dice.randint(105, 195),) * 3
            sheet.fill(solid, (tone, tone, tone), WALL)
        if wall_look == "hatch":
            x0, y0, x1, y1 = solid.bounds
            step = rng.uniform(0.1, 0.2)
            reach = y1 - y0
            for i in range(int((x1 - x0 + reach) / step)):
                x = x0 - reach + i * step
                cut = solid.intersection(_thin((x, y0), (x + reach, y1)))
                sheet.fill(cut, soft)
        sheet.outline(solid, wall_ink, rng.uniform(0.6, 1.8))
    if dice.random() < 0.35:
        _shaft(sheet, solid, rooms, shapes, ink, dice)
    if tower is not None:
        for pane in tower.panes:
            sheet.fill(pane, white, WINDOW)
            sheet.outline(pane, wall_ink, thin)
    window_look = rng.choice(("lines", "lines", "blue", "white", "thick", "one", "sill"))
    door_look = rng.choice(("arc", "arc", "arc", "slab", "leaf", "gap"))
    for o in here:
        if not isinstance(o, Door | Window):
            continue
        host = next((walls[r.target_id] for r in o.relationships if r.target_id in walls), None)
        if host is None:
            continue
        frame = wall_frame(host)
        u0, u1 = opening_span(o)
        deep0, deep1 = frame.v0, frame.v1
        if extra:  # through the thicker wall, on the side that is outside
            if not outer.contains(ShapelyPoint(frame.at((u0 + u1) / 2, frame.v1 + 0.05))):
                deep1 += extra
            if not outer.contains(ShapelyPoint(frame.at((u0 + u1) / 2, frame.v0 - 0.05))):
                deep0 -= extra
        gap = Polygon(
            [frame.at(u0, deep0), frame.at(u1, deep0), frame.at(u1, deep1), frame.at(u0, deep1)]
        )
        if tower is not None and gap.intersects(tower.whole) and not gap.within(solid.buffer(0.02)):
            continue  # its wall is gone
        if isinstance(o, Window):
            glass = (130, 180, 225) if window_look == "blue" and not grey else white
            sheet.fill(gap, glass, WINDOW)
            sheet.outline(gap, wall_ink, thin * (1.8 if window_look == "thick" else 1))
            if window_look == "sill":  # the sill stands out of the wall
                for deep in (deep0 - 0.06, deep1 + 0.06):
                    sheet.line([frame.at(u0 - 0.05, deep), frame.at(u1 + 0.05, deep)], ink, thin)
            for share in {
                "lines": (0.35, 0.65),
                "thick": (0.5,),
                "one": (0.5,),
                "sill": (0.5,),
            }.get(window_look, ()):
                deep = deep0 + share * (deep1 - deep0)
                sheet.line([frame.at(u0, deep), frame.at(u1, deep)], wall_ink, thin)
            continue
        sheet.fill(gap, paper if floor_look == "plain" else white, DOOR)
        if o.properties.door_kind == DoorKind.GARAGE:
            for deep in (deep0, deep1) if rng.random() < 0.5 else (0.0,):
                sheet.line([frame.at(u0, deep), frame.at(u1, deep)], ink, thin)
        elif o.properties.swing == DoorSwing.SLIDING:
            mid = (u0 + u1) / 2
            sheet.line([frame.at(u0, 0.03), frame.at(mid + 0.1, 0.03)], ink, thin * 1.5)
            sheet.line([frame.at(mid - 0.1, -0.03), frame.at(u1, -0.03)], ink, thin * 1.5)
        elif door_look != "gap":
            side = 1 if rng.random() < 0.5 else -1
            start = deep1 if side > 0 else deep0
            leaves = [(u0, 1, u1 - u0), (u1, -1, u1 - u0)]
            leaves = leaves[rng.randrange(2) :][:1]
            if o.properties.swing == DoorSwing.DOUBLE:
                leaves = [(u0, 1, (u1 - u0) / 2), (u1, -1, (u1 - u0) / 2)]
            for hinge, way, width in leaves:
                tip = start + side * width
                sheet.line([frame.at(hinge, start), frame.at(hinge, tip)], ink, thin * 1.4)
                if door_look == "slab":  # the leaf has a thickness
                    edge = hinge + way * 0.05
                    leaf = [frame.at(edge, start), frame.at(edge, tip), frame.at(hinge, tip)]
                    sheet.line(leaf, ink, thin)
                if door_look in ("arc", "slab"):
                    turns = [i * math.pi / 20 for i in range(11)]
                    arc = [
                        frame.at(
                            hinge + way * width * math.sin(t), start + side * width * math.cos(t)
                        )
                        for t in turns
                    ]
                    sheet.line(arc, soft, thin)
    _around(sheet, whole, solid, ink, thin, rng)
    _texts(sheet, rooms, shapes, whole, ink, rng)
    size = (sheet.size[0] // FINE, sheet.size[1] // FINE)
    image = sheet.image.resize(size, Image.Resampling.LANCZOS)
    named = sheet.named.resize(size, Image.Resampling.NEAREST)
    things = sheet.things.resize(size, Image.Resampling.NEAREST)
    if rng.random() < 0.4:  # a small or blurred picture, made large again
        k = rng.uniform(0.45, 0.85)
        small = image.resize((round(size[0] * k), round(size[1] * k)), Image.Resampling.BILINEAR)
        image = small.resize(size, Image.Resampling.BILINEAR)
    if rng.random() < 0.2:
        image = image.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.9)))
    if rng.random() < 0.3:
        noise = np.random.default_rng(seed).normal(0, rng.uniform(1, 6), (size[1], size[0], 1))
        image = Image.fromarray((np.asarray(image) + noise).clip(0, 255).astype(np.uint8))
    return image, named, things


@dataclass(frozen=True)
class _Tower:
    room: uuid.UUID  # it belongs to this corner room
    whole: Polygon
    inside: BaseGeometry
    wall: BaseGeometry
    panes: list[Polygon]


def _tower(outer: Polygon, shapes: dict[uuid.UUID, Polygon], rng: random.Random) -> _Tower | None:
    """An eight-sided (or round) tower on a corner of the house, open to the room behind it."""
    corners = [(p[0], p[1]) for p in outer.exterior.coords[:-1]]
    rng.shuffle(corners)
    for x, y in corners:
        r, thick, sides = rng.uniform(1.4, 2.6), rng.uniform(0.25, 0.45), rng.choice((8, 8, 24))
        turn = math.pi / sides
        spots = [
            (x + r * math.cos(turn + i * 2 * turn), y + r * math.sin(turn + i * 2 * turn))
            for i in range(sides)
        ]
        whole = Polygon(spots)
        if whole.intersection(outer).area > 0.35 * whole.area:
            continue  # not a corner that stands out
        behind = sorted(shapes, key=lambda k: -shapes[k].intersection(whole).area)
        if len(behind) > 1 and shapes[behind[1]].intersects(whole):
            continue  # it would cut into a second room
        room = shapes[behind[0]]
        inner = whole.buffer(-thick, join_style="mitre")
        # The old corner opens; the tower's wall goes round outside the house.
        inside = inner.difference(outer.difference(room.buffer(0.6, join_style="mitre")))
        wall = whole.difference(inner).difference(room)
        panes = []
        if sides == 8:
            for a, b in zip(spots, [*spots[1:], spots[0]], strict=True):
                mid = _middle(a, b)
                if outer.buffer(0.7).contains(ShapelyPoint(mid)) or rng.random() < 0.3:
                    continue
                long = math.dist(a, b)
                ex, ey = (b[0] - a[0]) / long, (b[1] - a[1]) / long
                w = 0.3 * long
                to_x, to_y = (x - mid[0]), (y - mid[1])
                k = thick / math.hypot(to_x, to_y)
                ring = [(mid[0] - ex * w, mid[1] - ey * w), (mid[0] + ex * w, mid[1] + ey * w)]
                ring += [(p[0] + to_x * k, p[1] + to_y * k) for p in reversed(ring)]
                panes.append(Polygon(ring))
        return _Tower(behind[0], whole, inside, wall, panes)
    return None


def _shaft(
    sheet: _Sheet,
    solid: BaseGeometry,
    rooms: list[Room],
    shapes: dict[uuid.UUID, Polygon],
    ink: Color,
    rng: random.Random,
) -> None:
    """A fireplace against a wall (a thing in the room, no room and no wall) and a hatched strip
    of ducts in the wall behind it."""
    room = rng.choice(rooms)
    x0, y0, x1, y1 = shapes[room.id].buffer(-0.08).bounds
    if min(x1 - x0, y1 - y0) < 2.4:
        return
    wide, deep = rng.uniform(1.0, 1.6), rng.uniform(0.5, 0.9)
    left, at = rng.random() < 0.5, rng.uniform(y0 + 0.3, y1 - 0.3 - wide)
    a, b = (x0, x0 + deep) if left else (x1 - deep, x1)
    body = Polygon([(a, at), (b, at), (b, at + wide), (a, at + wide)])
    if not body.within(shapes[room.id]) or body.intersection(solid).area > 0.3 * body.area:
        return
    sheet.fill(body, (255, 255, 255))
    sheet.outline(body, ink, 1.0)
    back, front = (a, b) if left else (b, a)
    dip = 0.25 * wide
    hearth = [
        (back, at + dip),
        (back, at + wide - dip),
        (front, at + wide - 0.1),
        (front, at + 0.1),
    ]
    sheet.outline(Polygon(hearth), ink, 0.8)
    wall = -0.35 if left else 0.35
    strip = Polygon([(back, at), (back + wall, at), (back + wall, at + wide), (back, at + wide)])
    ducts = strip.intersection(solid)
    n = max(4, round(wide / 0.08))
    for i in range(n):
        v = at + wide * i / n
        sheet.fill(ducts.intersection(_thin((back, v), (back + wall, v + abs(wall)))), ink)


def _turning_stair(
    sheet: _Sheet, ring: list[Point], rng: random.Random, ink: Color, wide: float
) -> None:
    """Steps that fan out around a corner, or two flights with a wall or gap between."""
    x0, y0, x1, y1 = Polygon(ring).bounds
    shape = Polygon(ring)
    if rng.random() < 0.6:
        cx, cy = rng.choice((x0, x1, (x0 + x1) / 2)), rng.choice((y0, y1, (y0 + y1) / 2))
        for i in range(24):
            t = i * math.pi / 12
            ray = _thin((cx, cy), (cx + 9 * math.cos(t), cy + 9 * math.sin(t)))
            sheet.fill(shape.intersection(ray), ink)
    else:
        n = rng.randint(6, 11)
        long_x = x1 - x0 > y1 - y0
        for i in range(n + 1):
            x, y = x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n
            sheet.line([(x, y0), (x, y1)] if long_x else [(x0, y), (x1, y)], ink, wide)
        a, b = ((x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2))
        if not long_x:
            a, b = (((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1))
        sheet.line([a, b], ink, wide * rng.uniform(1, 4))
    sheet.outline(shape, ink, wide)


def _middle(a: Point, b: Point) -> Point:
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def _thin(a: Point, b: Point) -> Polygon:
    dx, dy = b[0] - a[0], b[1] - a[1]
    k = 0.008 / math.hypot(dx, dy)
    n = (-dy * k, dx * k)
    ring = [(a[0] + n[0], a[1] + n[1]), (b[0] + n[0], b[1] + n[1])]
    return Polygon([*ring, (b[0] - n[0], b[1] - n[1]), (a[0] - n[0], a[1] - n[1])])


def _around(
    sheet: _Sheet,
    whole: BaseGeometry,
    solid: BaseGeometry,
    ink: Color,
    wide: float,
    rng: random.Random,
) -> None:
    """What is drawn outside the walls: the roof's edge in dashes, a covered terrace, steps."""
    x0, y0, x1, y1 = whole.bounds
    if rng.random() < 0.3:
        gap = rng.uniform(0.4, 0.9)
        corners = [
            (x0 - gap, y0 - gap),
            (x1 + gap, y0 - gap),
            (x1 + gap, y1 + gap),
            (x0 - gap, y1 + gap),
        ]
        for a, b in zip(corners, [*corners[1:], corners[0]], strict=True):
            n = max(4, round(math.dist(a, b) / 0.35))
            for i in range(0, n, 2):
                ends = [
                    (a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in (i, i + 1)
                ]
                sheet.line(ends, ink, wide * 0.7)
    if rng.random() < 0.45:
        u0 = rng.uniform(x0, (x0 + x1) / 2)
        u1, deep = rng.uniform(u0 + 2, max(u0 + 2.1, x1)), rng.uniform(1.5, 3.5)
        low = rng.random() < 0.5
        v0, v1 = (y0 - deep, y0) if low else (y1, y1 + deep)
        deck = Polygon([(u0, v0), (u1, v0), (u1, v1), (u0, v1)]).difference(whole)
        sheet.fill(deck, None, TERRACE)
        sheet.outline(deck, ink, wide)
        if rng.random() < 0.5:  # its boards
            n = round(deep / 0.2)
            for i in range(1, n):
                sheet.line([(u0, v0 + deep * i / n), (u1, v0 + deep * i / n)], ink, 0.4)
        edge = v0 if low else v1
        for i in range(4):
            post = Polygon(_square(u0 + (u1 - u0) * i / 3, edge, 0.12))
            sheet.fill(post.difference(solid), ink)


def _square(x: float, y: float, half: float) -> list[Point]:
    return [(x - half, y - half), (x + half, y - half), (x + half, y + half), (x - half, y + half)]


def _font(name: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """The named font, or the one that comes with Pillow where it is not installed (Linux, CI)."""
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return ImageFont.load_default(size)


def _texts(
    sheet: _Sheet,
    rooms: list[Room],
    shapes: dict[uuid.UUID, Polygon],
    whole: BaseGeometry,
    ink: Color,
    rng: random.Random,
) -> None:
    """Room names and areas inside; sizes, axis circles and a title on the paper around."""
    size = (rng.uniform(14, 26) if rng.random() < 0.25 else rng.uniform(8, 13)) * FINE
    font = _font(rng.choice(("arial.ttf", "arialbd.ttf", "calibri.ttf")), round(size))
    language, loud = rng.randrange(5), rng.random() < 0.35
    look = rng.choice(("name", "name", "name+area", "number", "none"))
    for i, r in enumerate(rooms):
        if look == "none":
            break
        words = NAMES.get(r.properties.room_type, (r.name,))
        text = str(i + 1) if look == "number" else words[language % len(words)]
        if loud:
            text = text.upper().replace(" ", "\n")
        if look == "name+area":
            text += f"\n{r.dimensions.area:.2f}" + rng.choice(("", " m²"))
        spot = shapes[r.id].representative_point()
        x, y = sheet.px((spot.x, spot.y))
        sheet.draw.multiline_text((x, y), text, ink, font, anchor="mm", align="center")
    if rng.random() < 0.5:
        x0, y0, x1, y1 = whole.bounds
        for gap in (0.6, 1.2)[: rng.randint(1, 2)]:
            for a, b in (
                ((x0, y0 - gap), (x1, y0 - gap)),
                ((x0 - gap, y0), (x0 - gap, y1)),
                ((x0, y1 + gap), (x1, y1 + gap)),
            ):
                sheet.line([a, b], ink, 0.6)
                n = rng.randint(1, 4) if gap < 1 else 1
                for i in range(n + 1):
                    p = (a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n)
                    sheet.line([(p[0] - 0.1, p[1] - 0.1), (p[0] + 0.1, p[1] + 0.1)], ink, 1.0)
                    if i < n:
                        span = math.dist(a, b) / n
                        q = (p[0] + (b[0] - a[0]) / n / 2, p[1] + (b[1] - a[1]) / n / 2)
                        sheet.draw.text(sheet.px(q), f"{span * 1000:.0f}", ink, font, anchor="mb")
    if rng.random() < 0.4:
        title = rng.choice(("FLOOR 1", "First floor", "План 1 этажа", "GROUND FLOOR PLAN"))
        low = (sheet.size[0] / 2, sheet.size[1] - 4 * FINE)
        sheet.draw.text(low, title, ink, font, anchor="mb")


def write(out: Path, seed: int) -> bool:
    path = out / "classes" / f"{seed:06}.png"
    if path.exists():
        return True
    # Laying out a house takes longest: every house gives three drawings.
    model = random_plan_house(seed // 3)
    if model is None:
        return False
    levels = sorted(model.levels, key=lambda v: v.elevation)
    level = levels[(seed % 3) % len(levels)]
    image, named, things = plan_picture(model, level.id, seed)
    image.save(out / "images" / f"{seed:06}.jpg", quality=random.Random(seed).randint(60, 95))  # noqa: S311
    things.save(out / "things" / path.name)
    named.save(path)  # written last: a named picture is a finished one
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--count", type=int, default=99)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    for name in ("images", "classes", "things"):
        (args.out / name).mkdir(parents=True, exist_ok=True)
    seeds = range(args.start, args.start + args.count)
    with ProcessPoolExecutor(args.workers) as pool:
        made = sum(pool.map(partial(write, args.out), seeds, chunksize=3))
    print(f"{made} of {args.count} plans")


if __name__ == "__main__":
    main()
