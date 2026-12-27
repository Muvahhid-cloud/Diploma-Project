"""Complete an imported floor plan into the building its sheet shows (docs/plan-import.md §6.4).

The floor plan gives one storey. The elevations of the same sheet show more: how many storeys
the house has, where its windows are on the upper floors, and its roof. This module turns those
readings into a full BuildingModel — deterministically, from the one-storey model the builder
made (`build_model(..., with_roof=False)`):

1. Upper storeys stand on the house's outline (the plan's rooms without the garage): exterior
   walls along it, one open room per storey (its rooms are not on the sheet — said so), a floor
   slab under each, with an opening over the stair.
2. A straight stair flight (`layout.planner.design_stair`, rules-profile limits) in the plan's
   staircase room, repeated on every storey; omitted, with a note, when it does not fit.
3. Upper windows where the elevations show them (positions are fractions of the drawn building
   width, mapped onto the facade); a facade without an elevation gets its upper windows above the
   ground-floor windows (said so).
4. Roofs over what each storey leaves uncovered: pitched roofs over the rectangles of the outline
   (one per rectangle, like the layout engine's wing roofs), or one flat roof per outline. Walls
   are split where roof rectangles meet, so every roof bears on its own walls.
5. Furniture in the plan's rectangular rooms (`layout.furnish` templates).

Pure: no I/O, no randomness; ids are uuid5 of semantic keys in the caller's namespace.
"""

import itertools
import math
import uuid
from dataclasses import dataclass, field

from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.geometry import box as shapely_box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from app.modules.building.design import GENERIC_FINISHES, DesignRecord, EffectiveColor
from app.modules.building.elements import (
    Door,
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
    Layer,
    Origin,
    RelationshipKind,
    RoofType,
    RoomType,
    SlabKind,
    StairType,
    WallKind,
    WindowKind,
)
from app.modules.building.geometry import to_absolute, wall_frame
from app.modules.building.model import BuildingModel, Level
from app.modules.building.operations.rooms import room_zone
from app.modules.building.primitives import Rotation, Vec2, Vec3
from app.modules.building.specification import Style, WindowStyle
from app.modules.layout.config import DEFAULT_CONFIG, LayoutConfig
from app.modules.layout.furnish import FurnishRoom, furnish_rooms
from app.modules.layout.plan import Rect, StairDesign
from app.modules.layout.planner import PlanningError, design_stair
from app.modules.plan_import.domain.frame import ALONG, Compass, wall_compass
from app.modules.rules.profile import BuildingRulesProfile

Point = tuple[float, float]
#: Window positions read from the elevations: per facade, (storey, u0, u1) as fractions of the
#: drawn building width, left to right as seen from outside.
ElevationWindows = dict[Compass, list[tuple[int, float, float]]]


@dataclass(frozen=True)
class CompleteOptions:
    id_namespace: uuid.UUID
    #: Storeys of the main volume (the plan is the ground floor).
    storeys: int = 1
    roof_type: RoofType = RoofType.FLAT
    roof_pitch_deg: float | None = None
    windows: ElevationWindows = field(default_factory=dict)
    furnish: bool = True
    #: Appearance read from the sheet (library ids, a display colour); None keeps the defaults.
    facade_material_id: str | None = None
    facade_finish_id: str | None = None
    facade_color: str | None = None
    roof_material_id: str | None = None
    frame_material_id: str | None = None
    #: One pitched roof over the outer rectangle when a single-storey outline fills at least
    #: this share of it; the recesses become covered terraces (porches) under it.
    single_roof_fill: float = 0.85


@dataclass
class Completion:
    model: BuildingModel
    notes: list[str]


def _r(v: float) -> float:
    return round(v, 3) + 0.0


def _rel(kind: RelationshipKind, target: uuid.UUID) -> Relationship:
    return Relationship(kind=kind, target_id=target)


def _polygon_rel(pts: list[Point]) -> tuple[Point, list[Vec2]]:
    ox, oy = min(p[0] for p in pts), min(p[1] for p in pts)
    return (ox, oy), [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in pts]


def _simplified(poly: Polygon) -> Polygon:
    out = poly.simplify(0.0005)
    return out if isinstance(out, Polygon) else poly


def clean_ring(poly: Polygon) -> list[Point]:
    """Counter-clockwise vertices without collinear points, rounded to the millimetre."""
    poly = orient(_simplified(poly), sign=1.0)
    pts: list[Point] = []
    for x, y in list(poly.exterior.coords)[:-1]:
        q = (_r(x), _r(y))
        if not pts or q != pts[-1]:
            pts.append(q)
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    out: list[Point] = []
    n = len(pts)
    for i, p in enumerate(pts):
        a, c = pts[i - 1], pts[(i + 1) % n]
        if abs((p[0] - a[0]) * (c[1] - p[1]) - (p[1] - a[1]) * (c[0] - p[0])) > 1e-9:
            out.append(p)
    return out


def rectangles(poly: Polygon) -> list[tuple[float, float, float, float]]:
    """A rectilinear polygon as rectangles: the largest first, then the largest of the rest,
    on the grid of its vertex coordinates (ties broken by position: deterministic)."""
    xs = sorted({_r(x) for x, _ in poly.exterior.coords})
    ys = sorted({_r(y) for _, y in poly.exterior.coords})
    cells = {
        (i, j)
        for i, j in itertools.product(range(len(xs) - 1), range(len(ys) - 1))
        if poly.contains(shapely_box(xs[i], ys[j], xs[i + 1], ys[j + 1]).centroid)
    }
    out = []
    while cells:
        best: tuple[float, int, int, int, int] | None = None
        for i0, j0 in sorted(cells):
            for i1 in range(i0, len(xs) - 1):
                if (i1, j0) not in cells:
                    break
                for j1 in range(j0, len(ys) - 1):
                    if any((i, j1) not in cells for i in range(i0, i1 + 1)):
                        break
                    area = (xs[i1 + 1] - xs[i0]) * (ys[j1 + 1] - ys[j0])
                    if best is None or area > best[0] + 1e-9:
                        best = (area, i0, j0, i1, j1)
        if best is None:  # pragma: no cover - every remaining cell is a 1x1 rectangle
            break
        _, i0, j0, i1, j1 = best
        out.append((xs[i0], ys[j0], xs[i1 + 1], ys[j1 + 1]))
        cells -= {(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)}
    return out


def _largest(geom: object) -> Polygon | None:
    if isinstance(geom, Polygon) and not geom.is_empty:
        return geom
    if isinstance(geom, MultiPolygon):
        return max(geom.geoms, key=lambda g: (g.area, g.bounds))
    return None


def _wall_line(w: Wall) -> tuple[Point, Point]:
    f = wall_frame(w)
    return f.at(0.0, 0.0), f.at(f.length, 0.0)


class Builder:
    clearance: float

    def __init__(
        self,
        model: BuildingModel,
        options: CompleteOptions,
        profile: BuildingRulesProfile,
        config: LayoutConfig,
    ) -> None:
        self.model = model
        self.o = options
        self.profile = profile
        self.cfg = config
        self.notes: list[str] = []
        self.level0 = model.levels[0]
        self.storey = self.level0.height
        self.wall_h = _r(self.storey - config.floor_slab_thickness)
        self.els: list[Element] = list(model.elements)
        self.clearance = profile.openings.min_clearance_m if profile.openings else 0.1

    def uid(self, key: str) -> uuid.UUID:
        return uuid.uuid5(self.o.id_namespace, key)

    # --- outlines ---------------------------------------------------------------------------

    def room_polys(self) -> list[tuple[Room, Polygon]]:
        out = []
        for el in self.els:
            if isinstance(el, Room):
                pts = to_absolute(el.properties.boundary, el.position, el.rotation)
                out.append((el, Polygon(pts)))
        return out

    # --- walls --------------------------------------------------------------------------------

    def split_walls(self, level: uuid.UUID, rects: list[tuple[float, float, float, float]]) -> None:
        """Split the level's exterior walls where roof rectangles meet, so each roof bears on
        walls of its own; openings move to the piece they stand in (cuts avoid openings)."""
        xs = sorted({c for r in rects for c in (r[0], r[2])})
        ys = sorted({c for r in rects for c in (r[1], r[3])})
        hosted: dict[uuid.UUID, list[Door | Window]] = {}
        for el in self.els:
            if isinstance(el, Door | Window):
                host = next(r.target_id for r in el.relationships if r.kind == "hosted_by")
                hosted.setdefault(host, []).append(el)
        replaced: dict[uuid.UUID, list[Element]] = {}
        rooms = self.room_polys()
        for el in self.els:
            if not (
                isinstance(el, Wall)
                and el.level_id == level
                and el.properties.wall_kind == WallKind.EXTERIOR
            ):
                continue
            (sx, sy), (ex, ey) = _wall_line(el)
            length = el.dimensions.length
            ux, uy = (ex - sx) / length, (ey - sy) / length
            cuts = [(c - sx) / ux for c in xs] if abs(ux) > 0.5 else [(c - sy) / uy for c in ys]
            openings = hosted.get(el.id, [])
            spans = [(o.position.x, o.position.x + o.dimensions.width) for o in openings]
            ts = sorted(
                {
                    _r(t)
                    for t in cuts
                    if 0.05 < t < length - 0.05
                    and not any(a - 0.05 < t < b + 0.05 for a, b in spans)
                }
            )
            if not ts:
                continue
            bounds = [0.0, *ts, length]
            pieces: list[Wall] = []
            for k, (t0, t1) in enumerate(itertools.pairwise(bounds)):
                key = f"{el.semantic_key}:{k + 1}"
                line = LineString([(sx + ux * t0, sy + uy * t0), (sx + ux * t1, sy + uy * t1)])
                rels = [r for r in el.relationships if r.kind != RelationshipKind.BOUNDS] + [
                    _rel(RelationshipKind.BOUNDS, room.id)
                    for room, poly in rooms
                    if room.level_id == level and poly.exterior.intersection(line).length > 1e-3
                ]
                pieces.append(
                    el.model_copy(
                        update={
                            "id": self.uid(key),
                            "name": f"{el.name}.{k + 1}",
                            "semantic_key": key,
                            "relationships": rels,
                            "position": Vec3(
                                x=_r(sx + ux * t0), y=_r(sy + uy * t0), z=el.position.z
                            ),
                            "dimensions": el.dimensions.model_copy(update={"length": _r(t1 - t0)}),
                        }
                    )
                )
            replaced[el.id] = list(pieces)
            for o in openings:
                k = next(i for i in range(len(pieces)) if o.position.x < bounds[i + 1])
                rels = [
                    _rel(RelationshipKind.HOSTED_BY, pieces[k].id) if r.kind == "hosted_by" else r
                    for r in o.relationships
                ]
                replaced[o.id] = [
                    o.model_copy(
                        update={
                            "position": o.position.model_copy(
                                update={"x": _r(o.position.x - bounds[k])}
                            ),
                            "relationships": rels,
                        }
                    )
                ]
        self.els = [x for e in self.els for x in replaced.get(e.id, [e])]

    def upper_walls(
        self,
        level: Level,
        ring: list[Point],
        rects: list[tuple[float, float, float, float]],
        room: Room,
    ) -> list[Wall]:
        finishes = GENERIC_FINISHES
        facade = Style().facade_material
        xs = sorted({c for r in rects for c in (r[0], r[2])})
        ys = sorted({c for r in rects for c in (r[1], r[3])})
        out: list[Wall] = []
        n = 0
        for a, b in zip(ring, ring[1:] + ring[:1], strict=True):
            horizontal = abs(a[1] - b[1]) < 1e-9
            lo, hi = sorted((a[0], b[0]) if horizontal else (a[1], b[1]))
            stops = [lo, *[c for c in (xs if horizontal else ys) if lo + 0.05 < c < hi - 0.05], hi]
            forward = (b[0] > a[0]) if horizontal else (b[1] > a[1])
            if not forward:
                stops = stops[::-1]
            for s0, s1 in itertools.pairwise(stops):
                if abs(s1 - s0) < 0.01:
                    continue
                n += 1
                p0 = (s0, a[1]) if horizontal else (a[0], s0)
                p1 = (s1, a[1]) if horizontal else (a[0], s1)
                key = f"wall:L{level.index}:{n}"
                out.append(
                    Wall(
                        id=self.uid(key),
                        name=f"Wall {level.index + 1}.{n}",
                        layer=Layer.STRUCTURE,
                        level_id=level.id,
                        position=Vec3(x=_r(p0[0]), y=_r(p0[1]), z=0),
                        rotation=Rotation(z=math.atan2(p1[1] - p0[1], p1[0] - p0[0])),
                        material_id=self.cfg.facade_materials[facade],
                        relationships=[_rel(RelationshipKind.BOUNDS, room.id)],
                        origin=Origin.USER,
                        semantic_key=key,
                        dimensions=WallDimensions(
                            length=_r(abs(s1 - s0)),
                            thickness=self.cfg.exterior_wall_thickness,
                            height=self.wall_h,
                        ),
                        properties=WallProperties(
                            wall_kind=WallKind.EXTERIOR,
                            load_bearing=True,
                            finish_left_id=finishes.interior_wall,
                            finish_right_id=self.cfg.facade_finishes[facade],
                        ),
                    )
                )
        return out

    # --- slabs and stairs ---------------------------------------------------------------------

    def outer(self, poly: Polygon, walls: list[Wall]) -> list[Point]:
        footprints = [Polygon(wall_frame(w).footprint()) for w in walls]
        merged = _largest(unary_union([poly, *footprints])) or poly
        outer = orient(_simplified(Polygon(merged.exterior)), sign=1.0)
        return [(_r(x), _r(y)) for x, y in list(outer.exterior.coords)[:-1]]

    def stair(self) -> tuple[Point, float, float, float, StairDesign] | None:
        """(position, yaw, run, width, design) of a flight in the plan's staircase room."""
        rooms = [
            (r, p)
            for r, p in self.room_polys()
            if r.level_id == self.level0.id and r.properties.room_type == RoomType.STAIRCASE
        ]
        if not rooms:
            self.notes.append("The plan has no stair room: the upper storeys get no stair.")
            return None
        try:
            design = design_stair(self.storey, self.profile, self.cfg)
        except PlanningError as exc:
            self.notes.append(f"No stair: {'; '.join(exc.reasons)}.")
            return None
        room, poly = max(rooms, key=lambda rp: (rp[1].area, rp[1].bounds))
        x0, y0, x1, y1 = poly.bounds
        inset = self.cfg.exterior_wall_thickness / 2 + self.cfg.stair_clearance
        x0, y0, x1, y1 = x0 + inset, y0 + inset, x1 - inset, y1 - inset
        along_x = (x1 - x0) >= (y1 - y0)
        length, across = (x1 - x0, y1 - y0) if along_x else (y1 - y0, x1 - x0)
        if design.run > length + 1e-6 or design.width > across + 1e-6:
            self.notes.append(
                f"The stair room ({room.name}) is too small for a straight flight of "
                f"{design.run:.2f} x {design.width:.2f} m: the upper storeys get no stair."
            )
            return None
        if along_x:
            yc = (y0 + y1) / 2
            pos, yaw = (_r(x0 + (length - design.run) / 2), _r(yc - design.width / 2)), 0.0
        else:
            xc = (x0 + x1) / 2
            pos, yaw = (_r(xc + design.width / 2), _r(y0 + (length - design.run) / 2)), math.pi / 2
        return pos, yaw, design.run, design.width, design

    @staticmethod
    def flight_rect(pos: Point, yaw: float, run: float, width: float) -> list[Point]:
        if yaw == 0.0:
            x0, y0, x1, y1 = pos[0], pos[1], pos[0] + run, pos[1] + width
        else:  # runs along +y, spans local +y = world -x
            x0, y0, x1, y1 = pos[0] - width, pos[1], pos[0], pos[1] + run
        return [(_r(x0), _r(y0)), (_r(x1), _r(y0)), (_r(x1), _r(y1)), (_r(x0), _r(y1))]

    # --- windows ------------------------------------------------------------------------------

    def place_window(self, wall: Wall, centre: float, width: float, key: str) -> Window | None:
        preset = self.cfg.window_presets[WindowStyle.STANDARD]
        margin = self.cfg.exterior_wall_thickness / 2 + self.clearance + 0.1
        length = wall.dimensions.length
        width = min(max(width, 0.6), 2.4)
        if width > length - 2 * margin:
            width = length - 2 * margin
        if width < 0.6:
            return None
        offset = min(max(centre - width / 2, margin), length - margin - width)
        taken = [
            (e.position.x, e.position.x + e.dimensions.width)
            for e in self.els
            if isinstance(e, Window | Door)
            and any(r.kind == "hosted_by" and r.target_id == wall.id for r in e.relationships)
        ]
        gap = self.clearance
        if any(offset < b + gap and a - gap < offset + width for a, b in taken):
            return None
        height = min(preset.height, self.wall_h - preset.sill - 0.05)
        return Window(
            id=self.uid(key),
            name=f"Window {key.split(':', 1)[1]}",
            layer=Layer.ARCHITECTURE,
            level_id=wall.level_id,
            position=Vec3(x=_r(offset), y=0, z=preset.sill),
            rotation=Rotation(),
            material_id="glass",
            relationships=[_rel(RelationshipKind.HOSTED_BY, wall.id)],
            origin=Origin.USER,
            semantic_key=key,
            dimensions=WindowDimensions(width=_r(width), height=_r(height)),
            properties=WindowProperties(
                window_kind=WindowKind.CASEMENT,
                frame_material_id="window_frame",
                mullions=max(0, math.ceil(width / preset.mullion_spacing) - 1),
            ),
        )

    # --- roofs --------------------------------------------------------------------------------

    def appearance(self) -> None:
        _appearance(self)

    def roof(
        self,
        key: str,
        name: str,
        level: Level,
        outline_poly: Polygon,
        pitched: bool,
    ) -> Roof | None:
        """A roof over `outline_poly` (a rectangle when pitched), bearing on the level's
        exterior walls along its boundary."""
        boundary = outline_poly.boundary
        walls = [
            e
            for e in self.els
            if isinstance(e, Wall)
            and e.level_id == level.id
            and e.properties.wall_kind == WallKind.EXTERIOR
            and boundary.buffer(1e-3).contains(LineString(_wall_line(e)))
        ]
        if not walls:
            return None
        bx0, by0, bx1, by1 = unary_union([Polygon(wall_frame(w).footprint()) for w in walls]).bounds
        t = self.cfg.roof_thickness
        if pitched:
            shed = self.o.roof_type == RoofType.SHED
            pitch = self.o.roof_pitch_deg or (
                self.cfg.shed_pitch_deg if shed else self.cfg.roof_pitch_deg
            )
            over = self.cfg.roof_overhang
            pts = [
                (_r(bx0 - over), _r(by0 - over)),
                (_r(bx1 + over), _r(by0 - over)),
                (_r(bx1 + over), _r(by1 + over)),
                (_r(bx0 - over), _r(by1 + over)),
            ]
            z = _r(self.wall_h - over * math.tan(math.radians(pitch)) + t)
            roof_type = self.o.roof_type
            ridge = "x" if bx1 - bx0 >= by1 - by0 else "y"
            props: dict[str, object] = {
                "pitch_deg": pitch,
                "ridge_axis": ridge,
                "parapet_height": 0.0,
                # A shed rises toward the garden (north) or the east: the drawing gives no side.
                "high_side": ("N" if ridge == "x" else "E") if shed else None,
            }
        else:
            over = 0.0
            pts = self.outer(outline_poly, walls)
            z = _r(self.wall_h + t)
            roof_type = RoofType.FLAT
            props = {
                "pitch_deg": 0.0,
                "ridge_axis": "x",
                "parapet_height": self.cfg.parapet_height,
            }
        (ox, oy), rel = _polygon_rel(pts)
        roof = Roof(
            id=self.uid(key),
            name=name,
            layer=Layer.ARCHITECTURE,
            level_id=level.id,
            position=Vec3(x=ox, y=oy, z=z),
            rotation=Rotation(),
            material_id=(
                self.o.roof_material_id
                if pitched and self.o.roof_material_id
                else self.cfg.roof_materials[roof_type]
            ),
            relationships=[],
            origin=Origin.USER,
            semantic_key=key,
            dimensions=RoofDimensions(thickness=t, overhang=over),
            properties=RoofProperties.model_validate(
                {**props, "roof_type": roof_type, "outline": rel}
            ),
        )
        ids = {w.id for w in walls}
        self.els = [
            e.model_copy(
                update={
                    "relationships": [*e.relationships, _rel(RelationshipKind.SUPPORTS, roof.id)]
                }
            )
            if e.id in ids
            else e
            for e in self.els
        ]
        return roof


def complete_building(
    model: BuildingModel,
    options: CompleteOptions,
    profile: BuildingRulesProfile,
    config: LayoutConfig = DEFAULT_CONFIG,
) -> Completion:
    """The one-storey imported model (no roof yet) → the building of the sheet (see module doc)."""
    b = Builder(model, options, profile, config)
    level0 = b.level0
    polys = [(r, p) for r, p in b.room_polys() if r.level_id == level0.id]
    ground = _largest(unary_union([p for _, p in polys]))
    if ground is None:
        return Completion(model, [])
    garage = [p for r, p in polys if r.properties.room_type == RoomType.GARAGE]
    house = _largest(ground.difference(unary_union(garage))) if garage else ground
    if house is None:
        house = ground
    storeys = max(1, min(options.storeys, 3))
    if options.storeys > 3:
        b.notes.append(f"The sheet shows {options.storeys} storeys; at most 3 are built (v1).")
    pitched = options.roof_type != RoofType.FLAT
    levels = [level0]
    for k in range(1, storeys):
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

    # What each storey leaves uncovered gets a roof: the garage at ground level, the house on top.
    covered = {0: ground.difference(house) if storeys > 1 else ground}
    if storeys > 1:
        covered[storeys - 1] = house
    roof_parts: dict[int, list[Polygon]] = {}
    single = (
        pitched
        and storeys == 1
        and ground.area >= options.single_roof_fill * ground.envelope.area - 1e-6
        and ground.area < ground.envelope.area - 0.5
    )
    if single:
        roof_parts[0] = [Polygon(shapely_box(*ground.bounds))]
        covered = {}
    for k, geom in covered.items():
        parts = [geom] if isinstance(geom, Polygon) else list(getattr(geom, "geoms", []))
        parts = [p for p in parts if p.area > 0.5]
        if pitched:
            roof_parts[k] = [
                shapely_box(*r) for p in parts for r in rectangles(Polygon(clean_ring(p)))
            ]
        else:
            roof_parts[k] = parts
    if pitched:
        b.split_walls(level0.id, [rp.bounds for rp in roof_parts.get(0, [])])

    # Upper storeys.
    ring = clean_ring(house)
    upper_rects = [rp.bounds for rp in roof_parts.get(storeys - 1, [])] if pitched else []
    stair = b.stair() if storeys > 1 else None
    flight = b.flight_rect(*stair[:4]) if stair else None
    for k in range(1, storeys):
        lv = levels[k]
        (ox, oy), boundary = _polygon_rel(ring)
        room = Room(
            id=b.uid(f"room:L{k}"),
            name=f"Floor {k + 1} (rooms not on the sheet)",
            layer=Layer.ARCHITECTURE,
            level_id=lv.id,
            position=Vec3(x=ox, y=oy, z=0),
            rotation=Rotation(),
            material_id=GENERIC_FINISHES.dry_floor,
            relationships=[],
            origin=Origin.USER,
            semantic_key=f"room:L{k}",
            dimensions=RoomDimensions(
                area=_r(Polygon(ring).area), perimeter=_r(Polygon(ring).length), height=b.wall_h
            ),
            properties=RoomProperties(
                room_type=RoomType.HALL,
                zone=room_zone(RoomType.HALL),
                boundary=boundary,
                floor_material_id=GENERIC_FINISHES.dry_floor,
            ),
        )
        walls = b.upper_walls(lv, ring, upper_rects if k == storeys - 1 else [], room)
        outline = b.outer(Polygon(ring), walls)
        (sx, sy), srel = _polygon_rel(outline)
        holes = [[Vec2(x=_r(x - sx), y=_r(y - sy)) for x, y in flight]] if flight else []
        slab_area = Polygon(outline, [flight] if flight else []).area
        b.els += [
            room,
            *walls,
            Slab(
                id=b.uid(f"slab:L{k}"),
                name=f"Floor {k + 1} slab",
                layer=Layer.STRUCTURE,
                level_id=lv.id,
                position=Vec3(x=sx, y=sy, z=0),
                rotation=Rotation(),
                material_id="concrete",
                relationships=[],
                origin=Origin.USER,
                semantic_key=f"slab:L{k}",
                dimensions=SlabDimensions(
                    thickness=config.floor_slab_thickness, area=_r(slab_area)
                ),
                properties=SlabProperties(slab_kind=SlabKind.FLOOR, outline=srel, holes=holes),
            ),
        ]
    if stair:
        pos, yaw, run, width, design = stair
        for k in range(storeys - 1):
            b.els.append(
                Stair(
                    id=b.uid(f"stair:flight_{k}"),
                    name=f"Stair {k + 1}-{k + 2}",
                    layer=Layer.STRUCTURE,
                    level_id=levels[k].id,
                    position=Vec3(x=pos[0], y=pos[1], z=0),
                    rotation=Rotation(z=yaw),
                    material_id="wood",
                    relationships=[],
                    origin=Origin.USER,
                    semantic_key=f"stair:flight_{k}",
                    dimensions=StairDimensions(width=width, run_length=run, rise_total=b.storey),
                    properties=StairProperties(
                        stair_type=StairType.STRAIGHT,
                        risers=design.risers,
                        riser_height=_r(design.riser),
                        tread_depth=design.tread,
                        from_level_id=levels[k].id,
                        to_level_id=levels[k + 1].id,
                    ),
                )
            )
    if storeys > 1:
        _upper_windows(b, levels, ground)

    # Roofs.
    n_roof = 0
    for k, parts in sorted(roof_parts.items(), reverse=True):  # the top roof is the main one
        for part in sorted(parts, key=lambda p: (-p.area, p.bounds)):
            n_roof += 1
            key = "roof:main" if n_roof == 1 else f"roof:{n_roof}"
            name = (
                "Roof"
                if n_roof == 1
                else ("Garage roof" if k == 0 and storeys > 1 else f"Roof {n_roof}")
            )
            roof = b.roof(key, name, levels[k], part, pitched)
            if roof is None:
                b.notes.append(f"{name}: no walls to bear on; left out.")
                continue
            b.els.append(roof)

    if single:
        b.els += _terraces(b)
        b.notes.append(
            "One roof covers the whole house, its terrace and porch recesses included (as on "
            "the renders); the posts under it are not modelled yet."
        )
    _appearance(b)
    if options.furnish:
        b.els += _furniture(b, polys)

    update: dict[str, object] = {"levels": levels, "elements": b.els}
    if options.facade_color:
        update["design"] = painted(options.facade_color)
    done = model.model_copy(update=update)
    return Completion(done, b.notes)


def _terraces(b: Builder) -> list[Element]:
    """Covered terraces in the recesses of the outer rectangle under a single roof: ground
    slabs filling the rectangle around the house's ground slab (never overlapping it)."""
    ground = next(
        (e for e in b.els if isinstance(e, Slab) and e.properties.slab_kind == SlabKind.GROUND),
        None,
    )
    if ground is None:
        return []
    poly = Polygon(to_absolute(ground.properties.outline, ground.position, ground.rotation))
    rest = poly.envelope.difference(poly)
    parts = [rest] if isinstance(rest, Polygon) else list(getattr(rest, "geoms", []))
    out: list[Element] = []
    for part in sorted(parts, key=lambda g: (-g.area, g.bounds)):
        x0, y0, x1, y1 = part.bounds
        if part.area < 1.0 or min(x1 - x0, y1 - y0) < 0.8:
            continue
        pts = clean_ring(part)
        (ox, oy), rel = _polygon_rel(pts)
        key = f"slab:terrace:{len(out) + 1}"
        out.append(
            Slab(
                id=b.uid(key),
                name="Covered terrace",
                layer=Layer.STRUCTURE,
                level_id=b.level0.id,
                position=Vec3(x=ox, y=oy, z=0),
                rotation=Rotation(),
                material_id="stone_tile",
                relationships=[],
                origin=Origin.USER,
                semantic_key=key,
                dimensions=SlabDimensions(
                    thickness=b.cfg.terrace_slab_thickness, area=_r(Polygon(pts).area)
                ),
                properties=SlabProperties(slab_kind=SlabKind.GROUND, outline=rel, holes=[]),
            )
        )
    return out


def painted(color: str) -> DesignRecord:
    """The model's effective facade colour (K3): every exterior face is drawn in it."""
    return DesignRecord(
        design_system=None, facade_color=EffectiveColor(hex=color, source="user"), windows=None
    )


def _appearance(b: Builder) -> None:
    """Facade material/colour on every exterior wall, frame material on every window."""
    o = b.o
    out: list[Element] = []
    for e in b.els:
        if isinstance(e, Wall) and e.properties.wall_kind == WallKind.EXTERIOR:
            props = e.properties.model_copy(
                update={
                    "finish_right_id": o.facade_finish_id or e.properties.finish_right_id,
                    "finish_right_color": o.facade_color or e.properties.finish_right_color,
                }
            )
            e = e.model_copy(
                update={"material_id": o.facade_material_id or e.material_id, "properties": props}
            )
        elif isinstance(e, Window) and o.frame_material_id:
            e = e.model_copy(
                update={
                    "properties": e.properties.model_copy(
                        update={"frame_material_id": o.frame_material_id}
                    )
                }
            )
        out.append(e)
    b.els = out


def _upper_windows(b: Builder, levels: list[Level], ground: Polygon) -> None:
    """Upper windows from the elevations; facades without one: above the ground windows."""
    gx0, gy0, gx1, gy1 = ground.bounds
    span = {"south": (gx0, gx1), "north": (gx0, gx1), "east": (gy0, gy1), "west": (gy0, gy1)}

    def coord(c: Compass, f: float) -> float:
        lo, hi = span[c]
        return lo + f * (hi - lo) if ALONG[c][0] + ALONG[c][1] > 0 else hi - f * (hi - lo)

    walls_by = {
        (lv.index, c): [
            w
            for w in b.els
            if isinstance(w, Wall)
            and w.level_id == lv.id
            and w.properties.wall_kind == WallKind.EXTERIOR
            and wall_compass(*_wall_line(w)) == c
        ]
        for lv in levels
        for c in ALONG
    }

    def host(level: int, c: Compass, m: float, line: float | None) -> tuple[Wall, float] | None:
        for w in walls_by[(level, c)]:
            (sx, sy), (ex, ey) = _wall_line(w)
            along_x = abs(ex - sx) > abs(ey - sy)
            if line is not None and abs((sy if along_x else sx) - line) > 1e-3:
                continue
            a, z = (sx, ex) if along_x else (sy, ey)
            if min(a, z) + 1e-6 < m < max(a, z) - 1e-6:
                return w, abs(m - a)
        return None

    n = 0
    stacked: list[str] = []
    for c in ALONG:
        read = [(s, u0, u1) for s, u0, u1 in b.o.windows.get(c, []) if 1 <= s < len(levels)]
        if read:
            for s, u0, u1 in read:
                a, z = coord(c, u0), coord(c, u1)
                found = host(s, c, (a + z) / 2, None)
                if found is None:
                    continue
                n += 1
                win = b.place_window(found[0], found[1], abs(z - a), f"window:U{n}")
                if win is not None:
                    b.els.append(win)
            continue
        # No elevation of this facade: the upper windows stack on the ground-floor windows.
        below = [
            (e, w)
            for w in walls_by[(0, c)]
            for e in b.els
            if isinstance(e, Window)
            and any(r.kind == "hosted_by" and r.target_id == w.id for r in e.relationships)
        ]
        if below:
            stacked.append(c)
        for win0, w0 in below:
            (sx, sy), (ex, ey) = _wall_line(w0)
            ux, uy = (ex - sx) / w0.dimensions.length, (ey - sy) / w0.dimensions.length
            t = win0.position.x + win0.dimensions.width / 2
            mx, my = sx + ux * t, sy + uy * t
            along_x = abs(ux) > 0.5
            for s in range(1, len(levels)):
                found = host(s, c, mx if along_x else my, sy if along_x else sx)
                if found is None:
                    continue
                n += 1
                win = b.place_window(found[0], found[1], win0.dimensions.width, f"window:U{n}")
                if win is not None:
                    b.els.append(win)
    if stacked:
        b.notes.append(
            f"No elevation shows the {', '.join(stacked)} facade(s): their upper windows were "
            "placed above the ground-floor windows."
        )


def _furniture(b: Builder, polys: list[tuple[Room, Polygon]]) -> list[Element]:
    doors = [e for e in b.els if isinstance(e, Door)]
    walls = {e.id: e for e in b.els if isinstance(e, Wall)}
    zones: list[tuple[Rect, Point]] = []
    for d in doors:
        host = next(r.target_id for r in d.relationships if r.kind == "hosted_by")
        w = walls.get(host)
        if w is None:
            continue
        (sx, sy), (ex, ey) = _wall_line(w)
        ux, uy = (ex - sx) / w.dimensions.length, (ey - sy) / w.dimensions.length
        a, z = d.position.x - 0.1, d.position.x + d.dimensions.width + 0.1
        pa, pz = (sx + ux * a, sy + uy * a), (sx + ux * z, sy + uy * z)
        c = 1.0  # clearance in front of and behind the door
        if abs(uy) < 0.5:
            zones.append(
                (
                    Rect(min(pa[0], pz[0]), sy - c, max(pa[0], pz[0]), sy + c),
                    ((pa[0] + pz[0]) / 2, sy),
                )
            )
        else:
            zones.append(
                (
                    Rect(sx - c, min(pa[1], pz[1]), sx + c, max(pa[1], pz[1])),
                    (sx, (pa[1] + pz[1]) / 2),
                )
            )
    rooms: list[FurnishRoom] = []
    for room, poly in polys:
        x0, y0, x1, y1 = poly.bounds
        if poly.area < 0.98 * (x1 - x0) * (y1 - y0):
            continue  # templates need a rectangle
        rect = Rect(x0, y0, x1, y1)
        here = [(z, c) for z, c in zones if z.x0 < x1 and x0 < z.x1 and z.y0 < y1 and y0 < z.y1]
        high = sum(1 for _, (cx, cy) in here if abs(cy - y1) < 0.05)
        low = sum(1 for _, (cx, cy) in here if abs(cy - y0) < 0.05)
        rooms.append(
            FurnishRoom(
                key=room.semantic_key.split(":", 1)[1],
                room=room,
                rect=rect,
                room_type=room.properties.room_type,
                doors=tuple(z for z, _ in here),
                door_high=high > low,
            )
        )
    items = furnish_rooms(b.level0, rooms, b.uid)
    return [i.model_copy(update={"origin": Origin.USER}) for i in items]
