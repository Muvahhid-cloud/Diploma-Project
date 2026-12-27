"""ImportedPlan → BuildingModel (docs/plan-import.md §3, I1b). Pure and deterministic.

Modelled on the hand-authored demo house: every element is written out from the recognised
plan; nothing is redesigned (no window placement, no room planning). Ids are uuid5 of the
semantic keys in the project's namespace, so building the same plan twice gives the same model.

Numbers that are not in the drawing come from the same sources the layout engine uses: the
storey height from the specification default (or the caller), slab/roof build-up, door and
window heights from `LayoutConfig`, finishes from the generic design.
"""

import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from app.modules.building.design import GENERIC_FINISHES
from app.modules.building.elements import (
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
    WallKind,
    WindowKind,
)
from app.modules.building.model import (
    SCHEMA_VERSION,
    BuildingInfo,
    BuildingModel,
    Level,
    ModelMetadata,
)
from app.modules.building.operations.rooms import room_zone
from app.modules.building.primitives import Rotation, Vec2, Vec3
from app.modules.building.specification import FacadeMaterial, Style, Targets, WindowStyle
from app.modules.layout.build import FLOORS
from app.modules.layout.config import DEFAULT_CONFIG, LayoutConfig
from app.modules.plan_import.domain.recognize import (
    ImportedPlan,
    Point,
    RecognizedOpening,
    RecognizedWall,
)

IMPORTER_VERSION = "plan-import@1"
WET_ROOMS = frozenset(
    {RoomType.BATHROOM, RoomType.EN_SUITE, RoomType.WC, RoomType.LAUNDRY, RoomType.KITCHEN}
)


@dataclass(frozen=True)
class BuildOptions:
    id_namespace: uuid.UUID
    name: str = "Imported plan"
    #: Floor-to-floor height; None = the specification default.
    storey_height: float | None = None
    #: Roof shape read from the sheet's elevations (I3). A pitched roof is built only over a
    #: rectangular outline (`pitched_roof_fits`); otherwise the roof stays flat.
    roof_type: RoofType = RoofType.FLAT
    #: Written pitch; None = the layout default.
    roof_pitch_deg: float | None = None
    #: False: no roof (the storey completion adds storeys and roofs, §6.4).
    with_roof: bool = True


def pitched_roof_fits(outline: Polygon) -> bool:
    """A pitched roof is built over a rectangle only (as in the layout engine, v1)."""
    return abs(outline.envelope.area - outline.area) <= 1e-3 * max(outline.area, 1.0)


def _r(v: float) -> float:
    return round(v, 3) + 0.0


def _rel(kind: RelationshipKind, target: uuid.UUID) -> Relationship:
    return Relationship(kind=kind, target_id=target)


def _polygon_rel(pts: list[Point]) -> tuple[Point, list[Vec2]]:
    ox, oy = min(p[0] for p in pts), min(p[1] for p in pts)
    return (ox, oy), [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in pts]


def _oriented(wall: RecognizedWall, outline: Polygon | None) -> tuple[RecognizedWall, bool]:
    """Exterior walls run counter-clockwise around the house (the outside on their right)."""
    if not wall.exterior or outline is None:
        return wall, False
    (x0, y0), (x1, y1) = wall.start, wall.end
    length = math.hypot(x1 - x0, y1 - y0)
    nx, ny = -(y1 - y0) / length, (x1 - x0) / length  # left normal
    probe = Polygon(outline).buffer(0)
    mx, my = (x0 + x1) / 2 + nx * 0.05, (y0 + y1) / 2 + ny * 0.05
    if probe.contains(ShapelyPoint(mx, my)):
        return wall, False
    return (
        RecognizedWall(wall.key, wall.end, wall.start, wall.thickness, wall.exterior),
        True,
    )


def _flip(o: RecognizedOpening, length: float) -> RecognizedOpening:
    hinge: Literal["start", "end"] | None = (
        None if o.hinge is None else ("end" if o.hinge == "start" else "start")
    )
    return RecognizedOpening(
        o.key, o.wall_key, _r(length - o.offset - o.width), o.width, o.kind, hinge, o.double
    )


def build_model(
    plan: ImportedPlan, options: BuildOptions, config: LayoutConfig = DEFAULT_CONFIG
) -> BuildingModel:
    ns = options.id_namespace

    def uid(key: str) -> uuid.UUID:
        return uuid.uuid5(ns, key)

    storey = options.storey_height or float(Targets.model_fields["floor_to_floor_height_m"].default)
    wall_h = _r(storey - config.floor_slab_thickness)
    level = Level(
        id=uid("level:L0"),
        name="Floor 1",
        index=0,
        elevation=0,
        height=storey,
        semantic_key="level:L0",
    )
    finishes = GENERIC_FINISHES
    rooms_poly = {r.key: Polygon(r.polygon) for r in plan.rooms}
    outline = None
    if rooms_poly:
        merged = unary_union(list(rooms_poly.values()))
        outline = merged if isinstance(merged, Polygon) else None

    walls: dict[str, RecognizedWall] = {}
    flipped: dict[str, bool] = {}
    for w in plan.walls:
        oriented, flip = _oriented(w, outline)
        walls[w.key] = oriented
        flipped[w.key] = flip

    def wall_line(w: RecognizedWall) -> LineString:
        return LineString([w.start, w.end])

    def rooms_on(p: Point) -> list[str]:
        q = ShapelyPoint(*p)
        return sorted(k for k, poly in rooms_poly.items() if poly.exterior.distance(q) < 1e-3)

    elements: list[Element] = []
    roof_key = "roof:main"

    # Rooms.
    for r in plan.rooms:
        poly = rooms_poly[r.key]
        (ox, oy), boundary = _polygon_rel(r.polygon)
        floor = FLOORS.get(r.room_type, "floor")
        floor = {"parquet": finishes.dry_floor, "tile": finishes.wet_floor}.get(floor, floor)
        adjacent = sorted(
            o.key
            for o in plan.rooms
            if o.key != r.key
            and poly.exterior.intersection(rooms_poly[o.key].exterior).length > 1e-3
        )
        elements.append(
            Room(
                id=uid(f"room:{r.key}"),
                name=r.name,
                layer=Layer.ARCHITECTURE,
                level_id=level.id,
                position=Vec3(x=_r(ox), y=_r(oy), z=0),
                rotation=Rotation(),
                material_id=floor,
                relationships=[
                    _rel(RelationshipKind.ADJACENT_TO, uid(f"room:{k}")) for k in adjacent
                ],
                origin=Origin.USER,
                semantic_key=f"room:{r.key}",
                dimensions=RoomDimensions(
                    area=_r(poly.area), perimeter=_r(poly.length), height=wall_h
                ),
                properties=RoomProperties(
                    room_type=r.room_type,
                    zone=room_zone(r.room_type),
                    boundary=boundary,
                    floor_material_id=floor,
                ),
            )
        )

    # Walls.
    room_of = {r.key: r for r in plan.rooms}
    for w in walls.values():
        line = wall_line(w)
        bounds = sorted(
            k for k, poly in rooms_poly.items() if poly.exterior.intersection(line).length > 1e-3
        )
        wet = {k for k in bounds if room_of[k].room_type in WET_ROOMS}
        exterior = w.exterior
        (x0, y0), (x1, y1) = w.start, w.end
        left_room = right_room = None
        if not exterior and bounds:
            nx, ny = -(y1 - y0), x1 - x0
            n = math.hypot(nx, ny) or 1.0
            mid = ((x0 + x1) / 2, (y0 + y1) / 2)
            left_pt = ShapelyPoint(mid[0] + nx / n * 0.1, mid[1] + ny / n * 0.1)
            right_pt = ShapelyPoint(mid[0] - nx / n * 0.1, mid[1] - ny / n * 0.1)
            left_room = next((k for k in bounds if rooms_poly[k].contains(left_pt)), None)
            right_room = next((k for k in bounds if rooms_poly[k].contains(right_pt)), None)
        if exterior:
            material = config.facade_materials[_default_facade()]
            left, right = finishes.interior_wall, config.facade_finishes[_default_facade()]
        else:
            material = "interior_wall"
            left = finishes.wet_wall if left_room in wet else finishes.interior_wall
            right = finishes.wet_wall if right_room in wet else finishes.interior_wall
        elements.append(
            Wall(
                id=uid(f"wall:{w.key}"),
                name=f"Wall {w.key[1:]}",
                layer=Layer.STRUCTURE if exterior else Layer.ARCHITECTURE,
                level_id=level.id,
                position=Vec3(x=x0, y=y0, z=0),
                rotation=Rotation(z=math.atan2(y1 - y0, x1 - x0)),
                material_id=material,
                relationships=[_rel(RelationshipKind.BOUNDS, uid(f"room:{k}")) for k in bounds]
                + (
                    [_rel(RelationshipKind.SUPPORTS, uid(roof_key))]
                    if exterior and options.with_roof
                    else []
                ),
                origin=Origin.USER,
                semantic_key=f"wall:{w.key}",
                dimensions=WallDimensions(
                    length=_r(line.length), thickness=w.thickness, height=wall_h
                ),
                properties=WallProperties(
                    wall_kind=WallKind.EXTERIOR if exterior else WallKind.INTERIOR,
                    load_bearing=exterior,
                    finish_left_id=left,
                    finish_right_id=right,
                ),
            )
        )

    # Doors and windows, hosted on their wall at the recognised offset.
    preset = config.window_presets[WindowStyle.STANDARD]
    n_door = n_window = 0
    for o in plan.openings:
        w = walls[o.wall_key]
        length = wall_line(w).length
        op = _flip(o, length) if flipped[o.wall_key] else o
        host = [_rel(RelationshipKind.HOSTED_BY, uid(f"wall:{w.key}"))]
        if op.kind == "window":
            n_window += 1
            height = min(preset.height, wall_h - preset.sill - 0.05)
            elements.append(
                Window(
                    id=uid(f"window:{op.key}"),
                    name=f"Window {n_window}",
                    layer=Layer.ARCHITECTURE,
                    level_id=level.id,
                    position=Vec3(x=op.offset, y=0, z=preset.sill),
                    rotation=Rotation(),
                    material_id="glass",
                    relationships=host,
                    origin=Origin.USER,
                    semantic_key=f"window:{op.key}",
                    dimensions=WindowDimensions(width=op.width, height=_r(height)),
                    properties=WindowProperties(
                        window_kind=WindowKind.CASEMENT,
                        frame_material_id="window_frame",
                        mullions=max(0, math.ceil(op.width / preset.mullion_spacing) - 1),
                    ),
                )
            )
            continue
        n_door += 1
        t = op.offset + op.width / 2
        ux, uy = (w.end[0] - w.start[0]) / length, (w.end[1] - w.start[1]) / length
        mid = (_r(w.start[0] + ux * t), _r(w.start[1] + uy * t))
        if w.exterior and op.width >= 2.2:
            kind, height = DoorKind.GARAGE, config.garage_door_height
        elif w.exterior:
            kind, height = DoorKind.ENTRANCE, config.entrance_door[1]
        else:
            kind, height = DoorKind.INTERIOR, config.interior_door[1]
        swing = (
            DoorSwing.DOUBLE
            if op.double
            else (DoorSwing.RIGHT if op.hinge == "end" else DoorSwing.LEFT)
        )
        elements.append(
            Door(
                id=uid(f"door:{op.key}"),
                name=f"Door {n_door}",
                layer=Layer.ARCHITECTURE,
                level_id=level.id,
                position=Vec3(x=op.offset, y=0, z=0),
                rotation=Rotation(),
                material_id="wood",
                relationships=host
                + [_rel(RelationshipKind.CONNECTS, uid(f"room:{k}")) for k in rooms_on(mid)],
                origin=Origin.USER,
                semantic_key=f"door:{op.key}",
                dimensions=DoorDimensions(
                    width=op.width, height=min(height, wall_h), thickness=config.door_thickness
                ),
                properties=DoorProperties(
                    door_kind=kind, swing=swing, frame_material_id="window_frame"
                ),
            )
        )

    # Ground slab under the outer faces; over them a flat roof with a parapet, or the pitched
    # roof the elevations show (rectangular outlines only).
    if outline is not None:
        # The rooms plus every wall's footprint: each wall stands on the slab and under the
        # roof by construction (a buffered room outline can miss corners by millimetres).
        footprints = [_reaching(w, list(walls.values())) for w in walls.values()]
        merged_outer = unary_union([outline, *footprints])
        outer = (
            Polygon(merged_outer.exterior).simplify(0.0005)
            if isinstance(merged_outer, Polygon)
            else None
        )
        if isinstance(outer, Polygon):
            outer = orient(outer, sign=1.0)  # counter-clockwise (model invariant)
            pts = [(_r(x), _r(y)) for x, y in list(outer.exterior.coords)[:-1]]
            (ox, oy), rel = _polygon_rel(pts)
            elements.append(
                Slab(
                    id=uid("slab:ground"),
                    name="Ground slab",
                    layer=Layer.STRUCTURE,
                    level_id=level.id,
                    position=Vec3(x=ox, y=oy, z=0),
                    rotation=Rotation(),
                    material_id="concrete",
                    relationships=[],
                    origin=Origin.USER,
                    semantic_key="slab:ground",
                    # The outline's own area (an unread space inside the house stays slab).
                    dimensions=SlabDimensions(
                        thickness=config.ground_slab_thickness,
                        area=_r(Polygon(pts).area),
                    ),
                    properties=SlabProperties(slab_kind=SlabKind.GROUND, outline=rel, holes=[]),
                )
            )
            if not options.with_roof:
                return _model(options, uid, level, elements)
            pitched = options.roof_type != RoofType.FLAT and pitched_roof_fits(Polygon(pts))
            if pitched:
                pitch = options.roof_pitch_deg or config.roof_pitch_deg
                over = config.roof_overhang
                minx, miny, maxx, maxy = Polygon(pts).bounds
                eaves = [
                    (_r(minx - over), _r(miny - over)),
                    (_r(maxx + over), _r(miny - over)),
                    (_r(maxx + over), _r(maxy + over)),
                    (_r(minx - over), _r(maxy + over)),
                ]
                (rx, ry), roof_rel = _polygon_rel(eaves)
                roof_z = _r(wall_h - over * math.tan(math.radians(pitch)) + config.roof_thickness)
                roof_props = RoofProperties(
                    roof_type=options.roof_type,
                    outline=roof_rel,
                    pitch_deg=pitch,
                    ridge_axis="x" if maxx - minx >= maxy - miny else "y",
                    parapet_height=0.0,
                )
            else:
                over, (rx, ry), roof_z = 0.0, (ox, oy), _r(wall_h + config.roof_thickness)
                roof_props = RoofProperties(
                    roof_type=RoofType.FLAT,
                    outline=rel,
                    pitch_deg=0.0,
                    ridge_axis="x",
                    parapet_height=config.parapet_height,
                )
            elements.append(
                Roof(
                    id=uid(roof_key),
                    name="Roof",
                    layer=Layer.ARCHITECTURE,
                    level_id=level.id,
                    position=Vec3(x=rx, y=ry, z=roof_z),
                    rotation=Rotation(),
                    material_id=config.roof_materials[roof_props.roof_type],
                    relationships=[],
                    origin=Origin.USER,
                    semantic_key=roof_key,
                    dimensions=RoofDimensions(thickness=config.roof_thickness, overhang=over),
                    properties=roof_props,
                )
            )

    return _model(options, uid, level, elements)


def _reaching(wall: RecognizedWall, walls: list[RecognizedWall]) -> Polygon:
    """A wall's footprint with its ends out to the far face of the walls it meets there (not by
    its own half thickness: a slightly thicker wall would stand out past the corner)."""
    (x0, y0), (x1, y1) = wall.start, wall.end
    long = math.dist(wall.start, wall.end)
    ux, uy = (x1 - x0) / long, (y1 - y0) / long

    def reach(x: float, y: float) -> float:
        met = [
            o.thickness / 2
            for o in walls
            if o is not wall
            and LineString([o.start, o.end]).distance(ShapelyPoint(x, y)) < 0.002
            and abs(ux * (o.end[0] - o.start[0]) + uy * (o.end[1] - o.start[1])) < 0.001
        ]
        return max(met, default=wall.thickness / 2)

    a, b, half = reach(x0, y0), reach(x1, y1), wall.thickness / 2
    line = LineString([(x0 - ux * a, y0 - uy * a), (x1 + ux * b, y1 + uy * b)])
    return line.buffer(half, cap_style="flat", join_style="mitre")


def _model(
    options: BuildOptions,
    uid: Callable[[str], uuid.UUID],
    level: Level,
    elements: list[Element],
) -> BuildingModel:
    return BuildingModel(
        schema_version=SCHEMA_VERSION,
        id=uid("model"),
        building=BuildingInfo(
            name=options.name,
            building_type="single_family_house",
            description="Imported from a floor-plan drawing.",
        ),
        units="m",
        engine_version=IMPORTER_VERSION,
        seed=None,
        levels=[level],
        elements=elements,
        metadata=ModelMetadata(source="import", generator=IMPORTER_VERSION),
    )


def _default_facade() -> FacadeMaterial:
    return Style().facade_material
