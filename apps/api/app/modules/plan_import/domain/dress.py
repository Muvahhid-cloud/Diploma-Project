"""Dress a designed house in what its elevations show (docs/plan-import.md §6.7).

The layout engine designs the rooms of the main block (`from_picture.py`); this module makes the
outside match the drawing, deterministically:

1. Covered terraces and porches beside the block: a terrace floor, posts (`column`, 1.4.0) and
   a pitched roof on them, at the depth the elevations give.
2. Windows and doors where the elevations draw them, per storey: the engine's windows on that
   facade give way, the drawn ones are placed at their positions (narrowed or shifted only to
   clear partitions and other openings). A habitable room left without a window gets its
   engine window back (said so).
3. Flat canopies over the drawn doors.

The massing is in drawing meters; the engine's block may differ by a few percent, so positions
along a facade are scaled to the block actually built and depths stay as drawn. Pure: no I/O,
no randomness; ids are uuid5 of semantic keys in the caller's namespace.
"""

import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as ShapelyPoint

from app.modules.building.elements import (
    Chimney,
    ChimneyDimensions,
    ChimneyProperties,
    Column,
    ColumnDimensions,
    ColumnProperties,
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
    Wall,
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
    WallKind,
    WindowKind,
    Zone,
)
from app.modules.building.geometry import to_absolute
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Rotation, Vec2, Vec3
from app.modules.building.specification import WindowStyle
from app.modules.layout.config import LayoutConfig
from app.modules.plan_import.domain.massing import SIDE, Compass, Massing, Rect, Volume
from app.modules.plan_import.domain.sheet import ElevationReading, SheetReading

POST = 0.2  # square post, meters (construction default, not a rule)
POST_SPACING = 3.6  # largest gap between posts along a terrace edge
MIN_WINDOW = 0.6
MAX_WINDOW = 3.0
WIDE_DOOR = 1.4  # a drawn door at least this wide is a glazed sliding door
#: Room of an enclosed wing per its drawn use (type, zone, name).
WING_USE: dict[str | None, tuple[RoomType, Zone, str]] = {
    None: (RoomType.LIVING, Zone.PUBLIC, "Wing room"),
    "living": (RoomType.LIVING, Zone.PUBLIC, "Living room (wing)"),
    "dining": (RoomType.DINING, Zone.PUBLIC, "Dining room (wing)"),
    "kitchen": (RoomType.KITCHEN, Zone.SERVICE, "Kitchen (wing)"),
    "bedroom": (RoomType.BEDROOM, Zone.PRIVATE, "Bedroom (wing)"),
    "study": (RoomType.STUDY, Zone.PRIVATE, "Study (wing)"),
    "storage": (RoomType.STORAGE, Zone.SERVICE, "Storage (wing)"),
    "utility": (RoomType.UTILITY, Zone.SERVICE, "Utility room (wing)"),
}
CHIMNEY = 0.6  # default stack size, meters
CHIMNEY_ABOVE_RIDGE = 0.6
TERRACE_GAP = 1.2  # opening left in a terrace railing, centred on its front
TALL_SILL = 0.3  # sill of each storey's part of a tall strip window
HABITABLE = frozenset(
    {
        RoomType.LIVING,
        RoomType.BEDROOM,
        RoomType.KITCHEN,
        RoomType.DINING,
        RoomType.STUDY,
        RoomType.OPEN_KITCHEN_LIVING,
    }
)
NO_OUTSIDE_DOOR = frozenset(
    {RoomType.BATHROOM, RoomType.WC, RoomType.STORAGE, RoomType.PLANT_ROOM, RoomType.LAUNDRY}
)


def _r(v: float) -> float:
    return round(v, 3)


@dataclass
class Dressed:
    model: BuildingModel
    applied: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Bounds:
    x0: float
    y0: float
    x1: float
    y1: float


class _Dresser:
    def __init__(
        self,
        model: BuildingModel,
        massing: Massing,
        config: LayoutConfig,
        namespace: uuid.UUID,
        clearance: float,
        roof_material: str | None,
        frame_material: str | None,
    ) -> None:
        self.model = model
        self.m = massing
        self.cfg = config
        self.ns = namespace
        self.clearance = clearance
        self.roof_material = roof_material
        self.frame_material = frame_material or "window_frame"
        self.els: list[Element] = list(model.elements)
        self.applied: list[str] = []
        self.level0 = model.levels[0]
        self.t = config.exterior_wall_thickness
        ground = [
            w for w in self.walls(self.level0.id) if w.properties.wall_kind == WallKind.EXTERIOR
        ]
        pts = [p for w in ground for p in self.line(w)]
        h = self.t / 2
        self.b = _Bounds(
            min(x for x, _ in pts) - h,
            min(y for _, y in pts) - h,
            max(x for x, _ in pts) + h,
            max(y for _, y in pts) + h,
        )
        self.wall_h = max(w.position.z + w.dimensions.height for w in ground)
        main = massing.main
        self.sx = (self.b.x1 - self.b.x0) / main.width
        self.sy = (self.b.y1 - self.b.y0) / main.depth
        # Enclosed wings built here: (side, range along that side, outer walls by the facade
        # each faces, room). Ground openings in that range belong to the wing, not the block.
        self.wings: list[tuple[Compass, float, float, dict[Compass, Wall], Room]] = []
        self.terrace_rects: list[tuple[Rect, Compass, bool]] = []
        self.tall_windows = 0
        self.guard_sill = 0.0

    # --- geometry helpers -------------------------------------------------------------------

    def uid(self, key: str) -> uuid.UUID:
        return uuid.uuid5(self.ns, key)

    def walls(self, level: uuid.UUID) -> list[Wall]:
        return [e for e in self.els if isinstance(e, Wall) and e.level_id == level]

    @staticmethod
    def line(w: Wall) -> tuple[tuple[float, float], tuple[float, float]]:
        c, s = math.cos(w.rotation.z), math.sin(w.rotation.z)
        x, y, length = w.position.x, w.position.y, w.dimensions.length
        return (x, y), (x + c * length, y + s * length)

    def map_x(self, x: float) -> float:
        return self.b.x0 + (x - self.m.main.x0) * self.sx

    def map_y(self, y: float) -> float:
        return self.b.y0 + (y - self.m.main.y0) * self.sy

    def along(self, side: Compass, v: float) -> float:
        """A drawing coordinate along `side`, mapped onto the block that was built."""
        return self.map_x(v) if side in ("S", "N") else self.map_y(v)

    def side_walls(self, level: uuid.UUID, side: Compass) -> list[Wall]:
        h = self.t / 2
        line = {"S": self.b.y0 + h, "N": self.b.y1 - h, "W": self.b.x0 + h, "E": self.b.x1 - h}[
            side
        ]
        out = []
        for w in self.walls(level):
            if w.properties.wall_kind != WallKind.EXTERIOR:
                continue
            (sx, sy), (ex, ey) = self.line(w)
            if side in ("S", "N") and abs(sy - line) < 0.02 and abs(ey - line) < 0.02:
                out.append(w)
            if side in ("W", "E") and abs(sx - line) < 0.02 and abs(ex - line) < 0.02:
                out.append(w)
        return out

    def hosted(self, wall: Wall) -> list[Door | Window]:
        return [
            e
            for e in self.els
            if isinstance(e, Door | Window)
            and any(
                r.kind == RelationshipKind.HOSTED_BY and r.target_id == wall.id
                for r in e.relationships
            )
        ]

    def wall_offset(self, wall: Wall, side: Compass, coord: float) -> float | None:
        """Offset along `wall` of the plan coordinate `coord` along its side; None if off it."""
        (sx, sy), _ = self.line(wall)
        c, s = math.cos(wall.rotation.z), math.sin(wall.rotation.z)
        d = c if side in ("S", "N") else s
        start = sx if side in ("S", "N") else sy
        t = (coord - start) / d
        return t if -1e-6 <= t <= wall.dimensions.length + 1e-6 else None

    def room_behind(self, wall: Wall, offset: float) -> Room | None:
        c, s = math.cos(wall.rotation.z), math.sin(wall.rotation.z)
        (sx, sy), _ = self.line(wall)
        inward = self.t / 2 + 0.15  # left of a counter-clockwise exterior wall = inside
        p = ShapelyPoint(sx + c * offset - s * inward, sy + s * offset + c * inward)
        for r in self.els:
            if (
                isinstance(r, Room)
                and r.level_id == wall.level_id
                and Polygon(to_absolute(r.properties.boundary, r.position, r.rotation)).contains(p)
            ):
                return r
        return None

    def blocked(self, wall: Wall, ignore: set[uuid.UUID]) -> list[tuple[float, float]]:
        """Intervals along `wall` an opening may not use: other openings and partitions."""
        gap = self.clearance
        out = [
            (o.position.x - gap, o.position.x + o.dimensions.width + gap)
            for o in self.hosted(wall)
            if o.id not in ignore
        ]
        (sx, sy), _ = self.line(wall)
        c, s = math.cos(wall.rotation.z), math.sin(wall.rotation.z)
        for w in self.walls(wall.level_id or self.level0.id):
            if w.id == wall.id:
                continue  # every other wall meeting this one: partitions, wing walls
            for px, py in self.line(w):
                across = abs((px - sx) * -s + (py - sy) * c)
                if across > self.t / 2 + 0.05:
                    continue
                t = (px - sx) * c + (py - sy) * s
                half = w.dimensions.thickness / 2 + gap
                out.append((t - half, t + half))
        return out

    def fit(
        self, wall: Wall, centre: float, width: float, ignore: set[uuid.UUID]
    ) -> tuple[float, float] | None:
        """(start, width) of an opening as close to `centre` as the wall allows: in the free
        stretch around it, or — when a partition or another opening stands right there — in
        the nearest free stretch, narrowed only as far as that stretch requires."""
        margin = self.t / 2 + self.clearance + 0.1
        free = [(margin, wall.dimensions.length - margin)]
        for a, b in sorted(self.blocked(wall, ignore)):
            free = [
                piece
                for lo, hi in free
                for piece in ((lo, min(hi, a)), (max(lo, b), hi))
                if piece[1] - piece[0] > 1e-9
            ]
        usable = [(lo, hi) for lo, hi in free if hi - lo >= MIN_WINDOW - 1e-9]
        if not usable:
            return None

        def distance(seg: tuple[float, float]) -> float:
            lo, hi = seg
            return 0.0 if lo <= centre <= hi else min(abs(centre - lo), abs(centre - hi))

        lo, hi = min(usable, key=lambda seg: (distance(seg), -(seg[1] - seg[0])))
        if distance((lo, hi)) > max(width, 1.0):
            return None  # too far from where it is drawn
        w = min(width, hi - lo)
        start = min(max(centre - w / 2, lo), hi - w)
        return _r(start), _r(w)

    # --- 1. covered terraces ----------------------------------------------------------------

    def terraces(self) -> None:
        n = 0
        for v in self.m.volumes:
            if v.kind != "covered_terrace":
                self.wing(v)
                continue
            rect = self.place(v.rect, v.side)
            if rect is None or rect.width < 2 * self.cfg.roof_overhang + POST + 0.6:
                continue
            if rect.depth < 2 * self.cfg.roof_overhang + POST + 0.6:
                continue
            n += 1
            self.terrace(n, rect)
            self.terrace_rects.append((rect, v.side, v.railing))
            self.applied.append(
                f"Covered terrace {rect.width:.1f} x {rect.depth:.1f} m on the {_NAME[v.side]} "
                "side: floor, posts and its own roof, as drawn."
            )

    def place(self, r: Rect, side: Compass) -> Rect | None:
        """The drawing rectangle of a volume beside the block, on the block that was built."""
        b = self.b
        if side == "S":
            return Rect(self.map_x(r.x0), b.y0 - r.depth, self.map_x(r.x1), b.y0)
        if side == "N":
            return Rect(self.map_x(r.x0), b.y1, self.map_x(r.x1), b.y1 + r.depth)
        if side == "W":
            return Rect(b.x0 - r.width, self.map_y(r.y0), b.x0, self.map_y(r.y1))
        return Rect(b.x1, self.map_y(r.y0), b.x1 + r.width, self.map_y(r.y1))

    def terrace(self, n: int, rect: Rect) -> None:
        cfg = self.cfg
        over = cfg.roof_overhang
        pitch = cfg.roof_pitch_deg
        # The terrace floor: the roof's footprint, beside the house's ground slab.
        floor = [(rect.x0, rect.y0), (rect.x1, rect.y0), (rect.x1, rect.y1), (rect.x0, rect.y1)]
        (ox, oy), rel = _rel_polygon(floor)
        key = f"slab:terrace:elev:{n}"
        self.els.append(
            Slab(
                id=self.uid(key),
                name="Covered terrace",
                layer=Layer.STRUCTURE,
                level_id=self.level0.id,
                position=Vec3(x=ox, y=oy, z=0),
                rotation=Rotation(),
                material_id="stone_tile",
                relationships=[],
                origin=Origin.USER,
                semantic_key=key,
                dimensions=SlabDimensions(
                    thickness=cfg.terrace_slab_thickness, area=_r(rect.width * rect.depth)
                ),
                properties=SlabProperties(slab_kind=SlabKind.GROUND, outline=rel, holes=[]),
            )
        )
        # Posts: the roof overhangs them by `over` on the three open sides.
        px0, py0 = rect.x0 + over + POST / 2, rect.y0 + over + POST / 2
        px1, py1 = rect.x1 - over - POST / 2, rect.y1 - over - POST / 2
        spots: set[tuple[float, float]] = set()
        for (ax, ay), (bx, by) in (
            ((px0, py0), (px1, py0)),
            ((px1, py0), (px1, py1)),
            ((px1, py1), (px0, py1)),
            ((px0, py1), (px0, py0)),
        ):
            length = math.hypot(bx - ax, by - ay)
            k = max(1, math.ceil(length / POST_SPACING))
            for i in range(k + 1):
                spots.add((_r(ax + (bx - ax) * i / k), _r(ay + (by - ay) * i / k)))
        # No posts along the house: the roof meets the wall there (roof.overhang, abutting side).
        house = self._house_edge(rect)
        spots = {p for p in spots if not house(p)}
        roof_key = f"roof:terrace:elev:{n}"
        roof_id = self.uid(roof_key)
        for i, (x, y) in enumerate(sorted(spots)):
            ckey = f"column:terrace:{n}:{i + 1}"
            self.els.append(
                Column(
                    id=self.uid(ckey),
                    name=f"Post {n}.{i + 1}",
                    layer=Layer.STRUCTURE,
                    level_id=self.level0.id,
                    position=Vec3(x=x, y=y, z=0),
                    rotation=Rotation(),
                    material_id="roof_trim",
                    relationships=[Relationship(kind=RelationshipKind.SUPPORTS, target_id=roof_id)],
                    origin=Origin.USER,
                    semantic_key=ckey,
                    dimensions=ColumnDimensions(width=POST, depth=POST, height=_r(self.wall_h)),
                    properties=ColumnProperties(shape="square"),
                )
            )
        t = cfg.roof_thickness
        (rx, ry), outline = _rel_polygon(floor)
        self.els.append(
            Roof(
                id=roof_id,
                name="Terrace roof",
                layer=Layer.ARCHITECTURE,
                level_id=self.level0.id,
                position=Vec3(
                    x=rx, y=ry, z=_r(self.wall_h - over * math.tan(math.radians(pitch)) + t)
                ),
                rotation=Rotation(),
                material_id=self.roof_material or cfg.roof_materials[RoofType.HIP],
                relationships=[],
                origin=Origin.USER,
                semantic_key=roof_key,
                dimensions=RoofDimensions(thickness=t, overhang=over),
                properties=RoofProperties(
                    roof_type=RoofType.HIP,
                    outline=outline,
                    pitch_deg=pitch,
                    ridge_axis="x" if rect.width >= rect.depth else "y",
                    parapet_height=0.0,
                ),
            )
        )

    def _house_edge(self, rect: Rect):  # type: ignore[no-untyped-def]
        b, over = self.b, self.cfg.roof_overhang + POST / 2
        if abs(rect.y1 - b.y0) < 1e-6:
            return lambda p: abs(p[1] - (rect.y1 - over)) < 1e-6
        if abs(rect.y0 - b.y1) < 1e-6:
            return lambda p: abs(p[1] - (rect.y0 + over)) < 1e-6
        if abs(rect.x1 - b.x0) < 1e-6:
            return lambda p: abs(p[0] - (rect.x1 - over)) < 1e-6
        return lambda p: abs(p[0] - (rect.x0 + over)) < 1e-6

    # --- 2. openings ------------------------------------------------------------------------

    def openings(self, sheet: SheetReading) -> None:
        removed: list[Window] = []
        placed = 0
        for e in sheet.elevations:
            if e.facade is None or not e.openings:
                continue
            side = SIDE[e.facade]
            length = self.m.width if side in ("S", "N") else self.m.depth
            lo, hi = (
                (self.m.main.x0, self.m.main.x1)
                if side in ("S", "N")
                else (self.m.main.y0, self.m.main.y1)
            )
            for k, level in enumerate(self.model.levels):
                drawn = [o for o in e.openings if o.storey == k and o.kind != "garage_door"]
                if not drawn:
                    continue
                walls = self.side_walls(level.id, side)
                if not walls:
                    continue
                old = [o for w in walls for o in self.hosted(w) if isinstance(o, Window)]
                removed += old
                gone = {o.id for o in old}
                self.els = [el for el in self.els if el.id not in gone]
                for i, o in enumerate(sorted(drawn, key=lambda o: o.span.u0)):
                    a = _drawn(e, o.span.u0, length, e.facade in self.m.mirrored)
                    b = _drawn(e, o.span.u1, length, e.facade in self.m.mirrored)
                    a, b = min(a, b), max(a, b)
                    mid = (a + b) / 2
                    scale = self.sx if side in ("S", "N") else self.sy
                    width = (b - a) * scale
                    tag = f"{side}:L{k}:{i + 1}"
                    if k == 0 and self.wing_opening(side, mid, width, o.kind, tag):
                        placed += 1
                        continue
                    if not lo - 0.05 <= mid <= hi + 0.05:
                        continue  # on a terrace beside the block
                    coord = self.along(side, mid)
                    if k == 0 and self.in_wing(side, coord):
                        continue  # behind a wing: that wall is inside the house now
                    if o.kind == "tall_window":
                        placed += self.tall_window(side, k, coord, width, tag)
                    elif self.opening(walls, side, coord, width, o.kind, tag):
                        placed += 1
        if placed:
            self.applied.append(
                f"{placed} windows and doors placed where the elevations draw them."
            )
        self.restore(removed)

    def opening(
        self, walls: list[Wall], side: Compass, coord: float, width: float, kind: str, tag: str
    ) -> bool:
        for wall in walls:
            offset = self.wall_offset(wall, side, coord)
            if offset is None:
                continue
            room = self.room_behind(wall, offset)
            ground = wall.level_id == self.level0.id
            if (
                kind == "door"
                and ground
                and room is not None
                and room.properties.room_type not in NO_OUTSIDE_DOOR
            ):
                door = self.door(wall, offset, width, room, tag)
                if door is not None:
                    self.els.append(door)
                    return True
                return False
            window = self.window(wall, offset, min(max(width, MIN_WINDOW), MAX_WINDOW), tag)
            if window is not None:
                self.els.append(window)
                return True
            return False
        return False

    def window(
        self,
        wall: Wall,
        centre: float,
        width: float,
        tag: str,
        *,
        sill: float | None = None,
        height: float | None = None,
    ) -> Window | None:
        spot = self.fit(wall, centre, width, set())
        if spot is None:
            return None
        start, w = spot
        preset = self.cfg.window_presets[WindowStyle.STANDARD]
        sill = preset.sill if sill is None else sill
        height = min(height or preset.height, wall.dimensions.height - sill - 0.05)
        key = f"window:elev:{tag}"
        return Window(
            id=self.uid(key),
            name=f"Window {tag}",
            layer=Layer.ARCHITECTURE,
            level_id=wall.level_id,
            position=Vec3(x=start, y=0, z=_r(sill)),
            rotation=Rotation(),
            material_id="glass",
            relationships=[Relationship(kind=RelationshipKind.HOSTED_BY, target_id=wall.id)],
            origin=Origin.USER,
            semantic_key=key,
            dimensions=WindowDimensions(width=w, height=_r(height)),
            properties=WindowProperties(
                window_kind=WindowKind.CASEMENT,
                frame_material_id=self.frame_material,
                mullions=max(0, math.ceil(w / preset.mullion_spacing) - 1),
            ),
        )

    def door(self, wall: Wall, centre: float, width: float, room: Room, tag: str) -> Door | None:
        wide = width >= WIDE_DOOR
        w0, h0 = self.cfg.sliding_door if wide else self.cfg.entrance_door
        spot = self.fit(wall, centre, min(width, w0) if wide else w0, set())
        if spot is None or (not wide and spot[1] < w0 - 1e-6):
            return None
        start, w = spot
        key = f"door:elev:{tag}"
        return Door(
            id=self.uid(key),
            name=f"Door {tag}",
            layer=Layer.ARCHITECTURE,
            level_id=wall.level_id,
            position=Vec3(x=start, y=0, z=0),
            rotation=Rotation(),
            material_id="glass" if wide else "wood_dark",
            relationships=[
                Relationship(kind=RelationshipKind.HOSTED_BY, target_id=wall.id),
                Relationship(kind=RelationshipKind.CONNECTS, target_id=room.id),
            ],
            origin=Origin.USER,
            semantic_key=key,
            dimensions=DoorDimensions(
                width=w, height=_r(min(h0, wall.dimensions.height - 0.1)), thickness=0.06
            ),
            properties=DoorProperties(
                door_kind=DoorKind.SLIDING if wide else DoorKind.ENTRANCE,
                swing=DoorSwing.SLIDING if wide else DoorSwing.LEFT,
                frame_material_id=self.frame_material,
            ),
        )

    def restore(self, removed: list[Window]) -> None:
        """Habitable rooms the drawing left without a window get their engine window back."""
        lit: set[uuid.UUID] = set()
        for el in self.els:
            if isinstance(el, Window) or (
                isinstance(el, Door) and el.properties.door_kind == DoorKind.SLIDING
            ):
                wall = self._host(el)
                if wall is not None and wall.properties.wall_kind == WallKind.EXTERIOR:
                    room = self.room_behind(wall, el.position.x + el.dimensions.width / 2)
                    if room is not None:
                        lit.add(room.id)
        back = 0
        for win in removed:
            wall = self._host(win)
            if wall is None:
                continue
            room = self.room_behind(wall, win.position.x + win.dimensions.width / 2)
            if room is None or room.id in lit or room.properties.room_type not in HABITABLE:
                continue
            centre = win.position.x + win.dimensions.width / 2
            spot = self.fit(wall, centre, win.dimensions.width, set())
            if spot is None:
                continue
            start, w = spot
            self.els.append(
                win.model_copy(
                    update={
                        "position": win.position.model_copy(update={"x": start}),
                        "dimensions": win.dimensions.model_copy(update={"width": w}),
                    }
                )
            )
            lit.add(room.id)
            back += 1
        if back:
            self.applied.append(
                f"{back} room(s) the elevations show no window for kept a window of their own "
                "(every habitable room needs daylight)."
            )

    def _host(self, el: Door | Window) -> Wall | None:
        ids = {r.target_id for r in el.relationships if r.kind == RelationshipKind.HOSTED_BY}
        return next((w for w in self.els if isinstance(w, Wall) and w.id in ids), None)

    def tall_window(self, side: Compass, k: int, coord: float, width: float, tag: str) -> int:
        """A glazed strip from storey `k` up through `k + 1`: one window per storey, each
        from a low sill up to just under its wall head, aligned (§6.9)."""
        n = 0
        levels = self.model.levels
        for j in range(2):
            if k + j >= len(levels):
                break
            for wall in self.side_walls(levels[k + j].id, side):
                offset = self.wall_offset(wall, side, coord)
                if offset is None:
                    continue
                # Upper floors keep the rules profile's guard sill (never relaxed for looks).
                sill = TALL_SILL if k + j == 0 else max(TALL_SILL, self.guard_sill)
                w = self.window(
                    wall,
                    offset,
                    min(max(width, MIN_WINDOW), MAX_WINDOW),
                    f"{tag}:tall{j}",
                    sill=sill,
                    height=wall.dimensions.height - sill - 0.05,
                )
                if w is not None:
                    self.els.append(w)
                    n += 1
                break
        if n:
            self.tall_windows += 1
        return n

    # --- enclosed wings ---------------------------------------------------------------------

    def in_wing(self, side: Compass, coord: float) -> bool:
        return any(s_ == side and lo <= coord <= hi for s_, lo, hi, _, _ in self.wings)

    def wing_opening(self, side: Compass, drawn: float, width: float, kind: str, tag: str) -> bool:
        """A ground opening drawn on a wing's outer wall that faces `side`."""
        for _, _, _, walls, room in self.wings:
            wall = walls.get(side)
            if wall is None:
                continue
            coord = self.along(side, drawn)
            offset = self.wall_offset(wall, side, coord)
            if offset is None:
                continue
            if kind == "door" and room.properties.room_type not in NO_OUTSIDE_DOOR:
                door = self.door(wall, offset, width, room, tag)
                if door is not None:
                    self.els.append(door)
                    return True
                return False
            window = self.window(wall, offset, min(max(width, MIN_WINDOW), MAX_WINDOW), tag)
            if window is not None:
                self.els.append(window)
                return True
            return False
        return False

    def wing(self, v: Volume) -> None:
        """An enclosed one-storey wing against a taller block (§6.9): walls on its three outer
        sides, a floor, a room, its own hip roof meeting the house wall, a door through the
        house wall. Taller lower wings are noted, not built."""
        if v.storeys != 1 or self.m.storeys < 2:
            self.applied.append(
                f"The {v.storeys}-storey wing on the {_NAME[v.side]} side is not built yet "
                "(one-storey wings beside a taller house are)."
            )
            return
        rect = self.place(v.rect, v.side)
        if rect is None or min(rect.width, rect.depth) < 2.0:
            return
        n = len(self.wings) + 1
        h = self.t / 2
        b = self.b
        template = next(
            w for w in self.walls(self.level0.id) if w.properties.wall_kind == WallKind.EXTERIOR
        )
        # Centreline rectangle; its house side runs on the block's wall centreline.
        cx0, cx1, cy0, cy1 = rect.x0 + h, rect.x1 - h, rect.y0 + h, rect.y1 - h
        if v.side == "S":
            cy1 = b.y0 + h
        elif v.side == "N":
            cy0 = b.y1 - h
        elif v.side == "W":
            cx1 = b.x0 + h
        else:
            cx0 = b.x1 - h
        corners = [(cx0, cy0), (cx1, cy0), (cx1, cy1), (cx0, cy1)]  # counter-clockwise
        faces: list[Compass] = ["S", "E", "N", "W"]  # the side each edge faces
        house = {"S": "N", "N": "S", "W": "E", "E": "W"}[v.side]
        room_key = f"room:wing:{n}"
        room_id = self.uid(room_key)
        roof_key = f"roof:wing:{n}"
        roof_id = self.uid(roof_key)
        walls: dict[Compass, Wall] = {}
        for i, face in enumerate(faces):
            if face == house:
                continue
            (ax, ay), (bx, by) = corners[i], corners[(i + 1) % 4]
            key = f"wall:wing:{n}:{face}"
            walls[face] = template.model_copy(
                update={
                    "id": self.uid(key),
                    "name": f"Wing wall {n}{face}",
                    "semantic_key": key,
                    "position": Vec3(x=_r(ax), y=_r(ay), z=template.position.z),
                    "rotation": Rotation(z=round(math.atan2(by - ay, bx - ax), 6)),
                    "dimensions": template.dimensions.model_copy(
                        update={"length": _r(math.hypot(bx - ax, by - ay))}
                    ),
                    "relationships": [
                        Relationship(kind=RelationshipKind.BOUNDS, target_id=room_id),
                        Relationship(kind=RelationshipKind.SUPPORTS, target_id=roof_id),
                    ],
                    "origin": Origin.USER,
                    "type_ref": None,
                }
            )
        rtype, zone, name = WING_USE.get(v.use, WING_USE[None])
        ground_rooms = [r for r in self.els if isinstance(r, Room) and r.level_id == self.level0.id]
        like = next((r for r in ground_rooms if r.properties.room_type == rtype), ground_rooms[0])
        (ox, oy), rel = _rel_polygon(corners)
        room = Room(
            id=room_id,
            name=name,
            layer=Layer.ARCHITECTURE,
            level_id=self.level0.id,
            position=Vec3(x=ox, y=oy, z=0),
            rotation=Rotation(),
            material_id=like.material_id,
            relationships=[],
            origin=Origin.USER,
            semantic_key=room_key,
            dimensions=RoomDimensions(
                area=_r((cx1 - cx0) * (cy1 - cy0)),
                perimeter=_r(2 * ((cx1 - cx0) + (cy1 - cy0))),
                height=like.dimensions.height,
            ),
            properties=RoomProperties(
                room_type=rtype,
                zone=zone,
                boundary=rel,
                floor_material_id=like.properties.floor_material_id,
            ),
        )
        # The floor: from the wing's outer faces to the block's outer face.
        floor = [(rect.x0, rect.y0), (rect.x1, rect.y0), (rect.x1, rect.y1), (rect.x0, rect.y1)]
        ground_slab = next(
            (
                e
                for e in self.els
                if isinstance(e, Slab)
                and e.level_id == self.level0.id
                and e.properties.slab_kind == SlabKind.GROUND
            ),
            None,
        )
        (fx, fy), frel = _rel_polygon(floor)
        slab_key = f"slab:wing:{n}"
        slab = Slab(
            id=self.uid(slab_key),
            name=f"Wing floor {n}",
            layer=Layer.STRUCTURE,
            level_id=self.level0.id,
            position=Vec3(x=fx, y=fy, z=ground_slab.position.z if ground_slab else 0),
            rotation=Rotation(),
            material_id=ground_slab.material_id if ground_slab else "concrete",
            relationships=[],
            origin=Origin.USER,
            semantic_key=slab_key,
            dimensions=SlabDimensions(
                thickness=ground_slab.dimensions.thickness if ground_slab else 0.25,
                area=_r(rect.width * rect.depth),
            ),
            properties=SlabProperties(slab_kind=SlabKind.GROUND, outline=frel, holes=[]),
        )
        # The roof overhangs the wing walls on the three outer sides; its house edge runs on the
        # block's wall centreline, where it meets the wall (roof.overhang, abutting side).
        over = self.cfg.roof_overhang
        pitch = self.cfg.roof_pitch_deg
        ox0, oy0, ox1, oy1 = rect.x0 - over, rect.y0 - over, rect.x1 + over, rect.y1 + over
        if v.side == "S":
            oy1 = b.y0 + h
        elif v.side == "N":
            oy0 = b.y1 - h
        elif v.side == "W":
            ox1 = b.x0 + h
        else:
            ox0 = b.x1 - h
        outline = [(ox0, oy0), (ox1, oy0), (ox1, oy1), (ox0, oy1)]
        (rx, ry), orel = _rel_polygon(outline)
        wall_top = template.position.z + template.dimensions.height
        tk = self.cfg.roof_thickness
        roof = Roof(
            id=roof_id,
            name=f"Wing roof {n}",
            layer=Layer.ARCHITECTURE,
            level_id=self.level0.id,
            position=Vec3(x=rx, y=ry, z=_r(wall_top - over * math.tan(math.radians(pitch)) + tk)),
            rotation=Rotation(),
            material_id=self.roof_material or self.cfg.roof_materials[RoofType.GABLE],
            relationships=[],
            origin=Origin.USER,
            semantic_key=roof_key,
            dimensions=RoofDimensions(thickness=tk, overhang=over),
            # A gable whose ridge runs away from the house: the side walls carry the eaves, the
            # house end needs no slope (a hip would dip into the side walls there).
            properties=RoofProperties(
                roof_type=RoofType.GABLE,
                outline=orel,
                pitch_deg=pitch,
                ridge_axis="y" if v.side in ("S", "N") else "x",
                parapet_height=0.0,
            ),
        )
        # The block's wall behind the wing is inside the house now: its windows go, its doors
        # lead into the wing (an entrance among them moves to the wing's outer wall).
        lo, hi = (rect.x0, rect.x1) if v.side in ("S", "N") else (rect.y0, rect.y1)
        inner = self.side_walls(self.level0.id, v.side)
        inner_ids = {w.id for w in inner}
        moved_entrance = False
        connected = False
        kept: list[Element] = []
        for el in self.els:
            if isinstance(el, Door | Window):
                host = self._host(el)
                if host is not None and host.id in inner_ids:
                    coord = self._coord(host, v.side, el.position.x + el.dimensions.width / 2)
                    if lo + 0.05 < coord < hi - 0.05:
                        if isinstance(el, Window):
                            continue
                        entrance = el.properties.door_kind == DoorKind.ENTRANCE
                        moved_entrance |= entrance
                        connected = True
                        props = el.properties.model_copy(
                            update={"door_kind": DoorKind.INTERIOR} if entrance else {}
                        )
                        el = el.model_copy(
                            update={
                                "properties": props,
                                "relationships": [
                                    *el.relationships,
                                    Relationship(kind=RelationshipKind.CONNECTS, target_id=room_id),
                                ],
                            }
                        )
            if isinstance(el, Slab) and el.properties.slab_kind == SlabKind.CANOPY:
                poly = Polygon(to_absolute(el.properties.outline, el.position, el.rotation))
                if poly.intersection(Polygon(floor)).area > 1e-3:
                    continue  # a canopy now inside the wing
            kept.append(el)
        self.els = [*kept, *walls.values(), room, slab, roof]
        self.wings.append((v.side, lo, hi, walls, room))
        if not connected:
            self.connect(inner, v.side, lo, hi, room, n)
        outer = walls[v.side]
        mid = outer.dimensions.length / 2
        if moved_entrance:
            door = self.door(outer, mid, self.cfg.entrance_door[0], room, f"wing:{n}:entrance")
            if door is not None:
                self.els.append(door)
        elif rtype in HABITABLE:
            w = self.window(outer, mid, 1.5, f"wing:{n}:window")
            if w is not None:
                self.els.append(w)
        self.applied.append(
            f"{name}: a one-storey wing {rect.width:.1f} x {rect.depth:.1f} m on the "
            f"{_NAME[v.side]} side with its own roof, as drawn."
        )

    def _coord(self, wall: Wall, side: Compass, offset: float) -> float:
        (sx, sy), _ = self.line(wall)
        c, s = math.cos(wall.rotation.z), math.sin(wall.rotation.z)
        return sx + c * offset if side in ("S", "N") else sy + s * offset

    def connect(
        self, inner: list[Wall], side: Compass, lo: float, hi: float, room: Room, n: int
    ) -> None:
        """A door from the block into the wing, from a room behind the middle of the wing."""
        best: tuple[float, Wall, float, Room] | None = None
        for wall in inner:
            for k in range(1, 20):
                coord = lo + (hi - lo) * k / 20
                off = self.wall_offset(wall, side, coord)
                if off is None:
                    continue
                behind = self.room_behind(wall, off)
                if behind is None or behind.properties.room_type in NO_OUTSIDE_DOOR:
                    continue
                score = -abs(coord - (lo + hi) / 2)
                if best is None or score > best[0]:
                    best = (score, wall, off, behind)
        if best is None:
            return
        _, wall, off, behind = best
        w, hgt = self.cfg.interior_door
        spot = self.fit(wall, off, w, set())
        if spot is None or spot[1] < w - 1e-6:
            return
        key = f"door:wing:{n}"
        self.els.append(
            Door(
                id=self.uid(key),
                name=f"Door to wing {n}",
                layer=Layer.ARCHITECTURE,
                level_id=wall.level_id,
                position=Vec3(x=spot[0], y=0, z=0),
                rotation=Rotation(),
                material_id="wood",
                relationships=[
                    Relationship(kind=RelationshipKind.HOSTED_BY, target_id=wall.id),
                    Relationship(kind=RelationshipKind.CONNECTS, target_id=behind.id),
                    Relationship(kind=RelationshipKind.CONNECTS, target_id=room.id),
                ],
                origin=Origin.USER,
                semantic_key=key,
                dimensions=DoorDimensions(width=w, height=hgt, thickness=0.06),
                properties=DoorProperties(
                    door_kind=DoorKind.INTERIOR, swing=DoorSwing.LEFT, frame_material_id=None
                ),
            )
        )

    # --- daylight ---------------------------------------------------------------------------

    def daylight(self, ratio: float, needs: frozenset[RoomType]) -> None:
        """Rooms the rules profile wants daylight for get at least `ratio` of their floor area
        in glazing (rules.model_checks counts windows and glazed sliding doors): their windows
        are widened first, then windows are added on their free outside walls, then a door into
        a wing becomes a glazed sliding door. Never a rule relaxed."""
        fixed = 0
        for room in [e for e in self.els if isinstance(e, Room)]:
            if room.properties.room_type not in needs:
                continue
            need = ratio * room.dimensions.area
            if self.glazing(room) + 1e-6 >= need:
                continue
            for step in (self._widen, self._add_window, self._glaze_wing_door):
                step(room, need)
                if self.glazing(room) + 1e-6 >= need:
                    fixed += 1
                    break
        if fixed:
            self.applied.append(f"{fixed} room(s) got wider or extra windows for daylight.")

    def _room_walls(self, room: Room) -> list[tuple[Wall, Compass]]:
        """Exterior walls bounding `room` on its level, with the facade each faces."""
        edge = Polygon(to_absolute(room.properties.boundary, room.position, room.rotation)).boundary
        out: list[tuple[Wall, Compass]] = []
        for w in self.walls(room.level_id or self.level0.id):
            if w.properties.wall_kind != WallKind.EXTERIOR:
                continue
            (ax, ay), (bx, by) = self.line(w)
            if edge.intersection(LineString([(ax, ay), (bx, by)]).buffer(0.02)).length < 0.5:
                continue
            c, s_ = math.cos(w.rotation.z), math.sin(w.rotation.z)
            nx, ny = s_, -c  # outward: the right side of a counter-clockwise exterior wall
            face: Compass = (
                ("E" if nx > 0 else "W") if abs(nx) > abs(ny) else ("N" if ny > 0 else "S")
            )
            out.append((w, face))
        return out

    def glazing(self, room: Room) -> float:
        total = 0.0
        for el in self.els:
            glazed = isinstance(el, Window) or (
                isinstance(el, Door) and el.properties.door_kind == DoorKind.SLIDING
            )
            if not glazed or not isinstance(el, Door | Window):
                continue
            host = self._host(el)
            if host is None or host.level_id != room.level_id:
                continue
            centre = el.position.x + el.dimensions.width / 2
            if isinstance(el, Door) and any(
                r.kind == RelationshipKind.CONNECTS and r.target_id == room.id
                for r in el.relationships
            ):
                total += el.dimensions.width * el.dimensions.height
            elif host.properties.wall_kind == WallKind.EXTERIOR:
                behind = self.room_behind(host, centre)
                if behind is not None and behind.id == room.id:
                    total += el.dimensions.width * el.dimensions.height
        return total

    def _windows_of(self, room: Room) -> list[Window]:
        out = []
        for el in self.els:
            if not isinstance(el, Window):
                continue
            host = self._host(el)
            if host is None or host.properties.wall_kind != WallKind.EXTERIOR:
                continue
            behind = self.room_behind(host, el.position.x + el.dimensions.width / 2)
            if behind is not None and behind.id == room.id:
                out.append(el)
        return out

    def _widen(self, room: Room, need: float) -> None:
        for win in self._windows_of(room):
            short = need - self.glazing(room)
            if short <= 0:
                return
            host = self._host(win)
            if host is None:
                continue
            want = min(MAX_WINDOW, win.dimensions.width + short / win.dimensions.height)
            centre = win.position.x + win.dimensions.width / 2
            spot = self.fit(host, centre, want, {win.id})
            if spot is None or spot[1] <= win.dimensions.width + 1e-6:
                continue
            self.els = [
                win.model_copy(
                    update={
                        "position": win.position.model_copy(update={"x": spot[0]}),
                        "dimensions": win.dimensions.model_copy(update={"width": spot[1]}),
                    }
                )
                if e.id == win.id
                else e
                for e in self.els
            ]

    def _add_window(self, room: Room, need: float) -> None:
        for n, (wall, face) in enumerate(self._room_walls(room)):
            short = need - self.glazing(room)
            if short <= 0:
                return
            best: tuple[float, float] | None = None
            for k in range(1, 40):
                offset = wall.dimensions.length * k / 40
                if wall.level_id == self.level0.id and self.in_wing(
                    face, self._coord(wall, face, offset)
                ):
                    continue
                behind = self.room_behind(wall, offset)
                if behind is None or behind.id != room.id:
                    continue
                spot = self.fit(wall, offset, MAX_WINDOW, set())
                if spot is not None and (best is None or spot[1] > best[1]):
                    best = spot
            if best is None:
                continue
            window = self.window(
                wall, best[0] + best[1] / 2, best[1], f"daylight:{room.semantic_key}:{n}"
            )
            if window is not None:
                self.els.append(window)

    def _glaze_wing_door(self, room: Room, need: float) -> None:
        w0, h0 = self.cfg.sliding_door
        for el in list(self.els):
            if not isinstance(el, Door) or el.properties.door_kind == DoorKind.SLIDING:
                continue
            links = {r.target_id for r in el.relationships if r.kind == RelationshipKind.CONNECTS}
            wing_rooms = {wr.id for *_, wr in self.wings}
            if room.id not in links or not links & wing_rooms:
                continue
            host = self._host(el)
            if host is None:
                continue
            spot = self.fit(host, el.position.x + el.dimensions.width / 2, w0, {el.id})
            if spot is None or spot[1] < 1.5:
                continue
            glazed = el.model_copy(
                update={
                    "position": el.position.model_copy(update={"x": spot[0]}),
                    "dimensions": el.dimensions.model_copy(
                        update={"width": spot[1], "height": min(h0, host.dimensions.height - 0.1)}
                    ),
                    "material_id": "glass",
                    "properties": el.properties.model_copy(
                        update={"door_kind": DoorKind.SLIDING, "swing": DoorSwing.SLIDING}
                    ),
                }
            )
            self.els = [glazed if e.id == el.id else e for e in self.els]
            return

    # --- railings and chimneys --------------------------------------------------------------

    def railings(self) -> None:
        made = 0
        over = self.cfg.roof_overhang + POST / 2
        for rect, side, wanted in self.terrace_rects:
            if not wanted:
                continue
            x0, y0, x1, y1 = rect.x0 + over, rect.y0 + over, rect.x1 - over, rect.y1 - over
            # The open sides along the post lines, the front first; none along the house.
            runs = {
                "S": [((x0, y0), (x1, y0)), ((x1, y0), (x1, rect.y1)), ((x0, rect.y1), (x0, y0))],
                "N": [((x1, y1), (x0, y1)), ((x0, y1), (x0, rect.y0)), ((x1, rect.y0), (x1, y1))],
                "W": [((x0, y1), (x0, y0)), ((x0, y0), (rect.x1, y0)), ((rect.x1, y1), (x0, y1))],
                "E": [((x1, y0), (x1, y1)), ((x1, y1), (rect.x0, y1)), ((rect.x0, y0), (x1, y0))],
            }[side]
            (fx, fy), (gx, gy) = runs[0]
            flen = math.hypot(gx - fx, gy - fy)
            ux, uy = (gx - fx) / flen, (gy - fy) / flen
            a = (flen - TERRACE_GAP) / 2
            pieces = [
                ((fx, fy), (fx + ux * a, fy + uy * a)),
                ((gx - ux * a, gy - uy * a), (gx, gy)),
                *runs[1:],
            ]
            for (sx_, sy_), (ex, ey) in pieces:
                length = math.hypot(ex - sx_, ey - sy_)
                if length < 0.5:
                    continue
                made += 1
                key = f"railing:terrace:{made}"
                self.els.append(
                    Railing(
                        id=self.uid(key),
                        name=f"Terrace railing {made}",
                        layer=Layer.ARCHITECTURE,
                        level_id=self.level0.id,
                        position=Vec3(x=_r(sx_), y=_r(sy_), z=0),
                        rotation=Rotation(z=round(math.atan2(ey - sy_, ex - sx_), 6)),
                        material_id="metal",
                        relationships=[],
                        origin=Origin.USER,
                        semantic_key=key,
                        dimensions=RailingDimensions(
                            length=_r(length), height=self.cfg.balcony_railing_height
                        ),
                        properties=RailingProperties(
                            railing_kind=RailingKind.GLASS,
                            rise=0.0,
                            post_spacing=self.cfg.railing_post_spacing,
                        ),
                    )
                )
        if made:
            self.applied.append("Glass railing along the terrace, open at its front, as drawn.")

    def chimneys(self, facade_color: str | None, facade_material: str | None) -> None:
        """Chimney stacks where the elevations show them, from the ground up through the main
        roof to above its ridge (§6.9). A position seen on one elevation only stands just
        inside that facade."""
        if not self.m.chimneys:
            return
        top_level = self.model.levels[-1]
        roofs = [e for e in self.els if isinstance(e, Roof) and e.level_id == top_level.id]
        if not roofs:
            return
        top = 0.0
        for r in roofs:
            pts = to_absolute(r.properties.outline, r.position, r.rotation)
            w = max(x for x, _ in pts) - min(x for x, _ in pts)
            d = max(y for _, y in pts) - min(y for _, y in pts)
            rise = min(w, d) / 2 * math.tan(math.radians(r.properties.pitch_deg))
            top = max(top, top_level.elevation + r.position.z + rise)
        along_x = [c for c in self.m.chimneys if c.side in ("S", "N")]
        along_y = [c for c in self.m.chimneys if c.side in ("W", "E")]
        inset = self.t + CHIMNEY / 2 + 0.05
        made = 0
        for i in range(max(len(along_x), len(along_y))):
            cx_ = along_x[i] if i < len(along_x) else None
            cy_ = along_y[i] if i < len(along_y) else None
            seen = cx_ or cy_
            if seen is None:
                continue
            if cx_ is not None:
                x = self.map_x(cx_.along)
            else:
                x = self.b.x0 + inset if seen.side == "W" else self.b.x1 - inset
            if cy_ is not None:
                y = self.map_y(cy_.along)
            else:
                y = self.b.y0 + inset if seen.side == "S" else self.b.y1 - inset
            x = min(max(x, self.b.x0 + inset), self.b.x1 - inset)
            y = min(max(y, self.b.y0 + inset), self.b.y1 - inset)
            width = min(max(seen.width, 0.45), 1.0)
            made += 1
            key = f"chimney:{made}"
            self.els.append(
                Chimney(
                    id=self.uid(key),
                    name=f"Chimney {made}",
                    layer=Layer.ARCHITECTURE,
                    level_id=self.level0.id,
                    position=Vec3(x=_r(x), y=_r(y), z=0),
                    rotation=Rotation(),
                    material_id=facade_material or "brick",
                    relationships=[],
                    origin=Origin.USER,
                    semantic_key=key,
                    dimensions=ChimneyDimensions(
                        width=_r(width), depth=CHIMNEY, height=_r(top + CHIMNEY_ABOVE_RIDGE)
                    ),
                    properties=ChimneyProperties(finish_color=facade_color),
                )
            )
        if made:
            self.applied.append(f"{made} chimney(s) where the elevations show them.")

    # --- 3. canopies ------------------------------------------------------------------------

    def canopies(self) -> None:
        c = self.cfg.entrance_canopy
        if c is None:
            return
        made = 0
        for at in self.m.canopies:
            if at.storey != 0:
                continue
            walls = self.side_walls(self.level0.id, at.side)
            lo, hi = sorted((self.along(at.side, at.a), self.along(at.side, at.b)))
            for wall in walls:
                doors = [
                    d
                    for d in self.hosted(wall)
                    if isinstance(d, Door) and d.properties.door_kind == DoorKind.ENTRANCE
                ]
                for d in doors:
                    a = self.wall_offset(wall, at.side, lo)
                    b = self.wall_offset(wall, at.side, hi)
                    d0, d1 = d.position.x, d.position.x + d.dimensions.width
                    span = sorted(x for x in (a, b) if x is not None)
                    if span and not (span[0] - 0.3 <= (d0 + d1) / 2 <= span[-1] + 0.3):
                        continue
                    if any(
                        isinstance(e, Slab)
                        and e.properties.slab_kind == SlabKind.CANOPY
                        and self._over(e, wall, d)
                        for e in self.els
                    ):
                        continue
                    made += self.canopy(wall, d, made + 1)
        if made:
            self.applied.append(f"{made} canopy(ies) over the doors, as drawn.")

    def _over(self, canopy: Slab, wall: Wall, door: Door) -> bool:
        poly = Polygon(to_absolute(canopy.properties.outline, canopy.position, canopy.rotation))
        return poly.buffer(0.05).contains(
            ShapelyPoint(self._outside(wall, door.position.x + door.dimensions.width / 2, 0.1))
        )

    def _outside(self, wall: Wall, t: float, d: float) -> tuple[float, float]:
        (sx, sy), _ = self.line(wall)
        c, s = math.cos(wall.rotation.z), math.sin(wall.rotation.z)
        off = self.t / 2 + d  # right face = exterior of counter-clockwise walls
        return (_r(sx + c * t + s * off), _r(sy + s * t - c * off))

    def canopy(self, wall: Wall, door: Door, n: int) -> int:
        c = self.cfg.entrance_canopy
        if c is None:
            return 0
        underside = door.dimensions.height + c.clearance
        top = underside + c.thickness
        if top > wall.dimensions.height + 1e-6:
            return 0
        lo = max(0.0, door.position.x - c.side)
        hi = min(wall.dimensions.length, door.position.x + door.dimensions.width + c.side)
        outline = [
            self._outside(wall, lo, 0.0),
            self._outside(wall, hi, 0.0),
            self._outside(wall, hi, c.depth),
            self._outside(wall, lo, c.depth),
        ]
        poly = Polygon(outline)
        if not poly.exterior.is_ccw:
            outline.reverse()
        # Never into a terrace roof or its posts.
        terraces = [
            Polygon(to_absolute(e.properties.outline, e.position, e.rotation))
            for e in self.els
            if isinstance(e, Slab) and e.semantic_key.startswith("slab:terrace:elev")
        ]
        if any(t.intersection(poly).area > 1e-3 for t in terraces):
            return 0
        (ox, oy), rel = _rel_polygon(outline)
        key = f"slab:canopy:elev:{n}"
        self.els.append(
            Slab(
                id=self.uid(key),
                name="Door canopy",
                layer=Layer.ARCHITECTURE,
                level_id=wall.level_id,
                position=Vec3(x=ox, y=oy, z=_r(top)),
                rotation=Rotation(),
                material_id="roof_trim",
                relationships=[],
                origin=Origin.USER,
                semantic_key=key,
                dimensions=SlabDimensions(thickness=c.thickness, area=_r(poly.area)),
                properties=SlabProperties(slab_kind=SlabKind.CANOPY, outline=rel, holes=[]),
            )
        )
        return 1


def _drawn(e: ElevationReading, u: float, length: float, mirrored: bool = False) -> float:
    reverse = (e.facade in ("rear", "left")) != mirrored
    return (1 - u if reverse else u) * length


def _rel_polygon(pts: list[tuple[float, float]]) -> tuple[tuple[float, float], list[Vec2]]:
    ox, oy = _r(min(x for x, _ in pts)), _r(min(y for _, y in pts))
    return (ox, oy), [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in pts]


_NAME = {"S": "front", "N": "rear", "W": "left", "E": "right"}


def dress(
    model: BuildingModel,
    massing: Massing,
    sheet: SheetReading,
    config: LayoutConfig,
    *,
    id_namespace: uuid.UUID,
    clearance: float,
    roof_material: str | None,
    frame_material: str | None,
    facade_color: str | None = None,
    facade_material: str | None = None,
    check: Callable[[BuildingModel], list[str]] | None = None,
    glazing_ratio: float = 0.0,
    daylit: frozenset[RoomType] = frozenset(),
    guard_sill: float = 0.0,
) -> Dressed:
    """Dress `model` step by step; with `check` (the model errors of a candidate), a step that
    would make the model invalid is left out and the review says which and why."""
    d = _Dresser(model, massing, config, id_namespace, clearance, roof_material, frame_material)
    d.guard_sill = guard_sill
    steps: list[tuple[str, Callable[[], None]]] = [
        ("the terraces and wings", d.terraces),
        ("the drawn windows and doors", lambda: d.openings(sheet)),
        ("the terrace railings", d.railings),
        ("the canopies", d.canopies),
        ("the daylight fixes", lambda: d.daylight(glazing_ratio, daylit)),
        ("the chimneys", lambda: d.chimneys(facade_color, facade_material)),
    ]
    for what, step in steps:
        before = (
            list(d.els),
            list(d.applied),
            d.tall_windows,
            list(d.wings),
            list(d.terrace_rects),
        )
        step()
        if check is None:
            continue
        problems = check(model.model_copy(update={"elements": d.els}))
        if problems:
            d.els, d.applied, d.tall_windows, d.wings, d.terrace_rects = before
            d.applied.append(f"Left out {what}: {'; '.join(problems[:2])}.")
    if d.tall_windows:
        d.applied.append(f"{d.tall_windows} tall window(s) running through two storeys, as drawn.")
    return Dressed(model.model_copy(update={"elements": d.els}), d.applied)
