"""Facts measured on a built BuildingModel (roadmap S6: picture fidelity).

The picture test set compares a built house with the photo it came from. These facts are
measured on the model only (never on the spec or the plan), so the engine never grades itself.
Pure: no I/O, no FastAPI / database / AI imports.

Frame (building/facades.py): Z-up, plan XY, the street (front) is south (-y), left = west (-x),
right = east (+x). Exterior walls are authored counter-clockwise, so the outward normal of a
wall with yaw θ is (sin θ, -cos θ) and its right face (`finish_right_id`) is the outside.

Measurement choices:
- Storey areas are the gross area of the union of a level's ground/floor slab outlines (stair
  holes are not subtracted); canopy and balcony slabs are left out.
- Width/depth are the ground slab's bounding box (the slab reaches the outer wall faces); a model
  without a ground slab falls back to the union of the ground storey's exterior wall bodies.
- Offsets compare the bounding boxes of the top and the ground storey's slabs per facade.
- The footprint shape is `building.evaluation.measure_footprint` (ground rooms without the
  garage and outdoor rooms).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from app.modules.building.elements import (
    Chimney,
    Column,
    Door,
    Roof,
    Room,
    Slab,
    Wall,
    Window,
)
from app.modules.building.enums import DoorKind, RelationshipKind, RoomType, SlabKind, WallKind
from app.modules.building.evaluation import measure_footprint
from app.modules.building.facades import FACADE_OF_PLAN_SIDE, facade_of_wall
from app.modules.building.geometry import to_absolute, wall_frame
from app.modules.building.model import BuildingModel

FLOOR_SLABS = frozenset({SlabKind.GROUND, SlabKind.FLOOR})
FLOOR_GLASS_SILL_M = 0.05
RIBBON_MIN_WIDTH_M = 2.5
RIBBON_MAX_HEIGHT_M = 1.0
UNDER_UPPER_SHARE = 0.5
PORCH_ROOF_KEY = "roof:porch"
BALCONY_ROOF_PREFIX = "roof:balcony"
_OPPOSITE_SIDE = {"N": "S", "S": "N", "E": "W", "W": "E"}


def _r(value: float) -> float:
    return round(value, 2)


@dataclass(frozen=True)
class RoofFact:
    type: str
    pitch_deg: float
    ridge: str | None  # "along_street" | "across_street"; None for flat roofs
    level: int
    plan_area_m2: float
    overhang_m: float
    band: bool
    gable_end: bool
    key: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "pitch_deg": _r(self.pitch_deg),
            "ridge": self.ridge,
            "level": self.level,
            "plan_area_m2": _r(self.plan_area_m2),
            "overhang_m": _r(self.overhang_m),
            "band": self.band,
            "gable_end": self.gable_end,
            "key": self.key,
        }


@dataclass(frozen=True)
class HouseFacts:
    storeys: int
    footprint_shape: str
    width_m: float
    depth_m: float
    storey_areas_m2: list[float]
    offsets: dict[str, float]
    roofs: list[RoofFact]
    main_roof: str | None
    roof_types: list[str]
    roof_volumes: int
    roof_bands: list[str]
    garage: bool
    garage_doors: int
    garage_door_facades: list[str]
    garage_under_upper: bool
    entrance_facades: list[str]
    porch: bool
    balconies: int
    covered_balconies: int
    chimney: bool
    plinth: bool
    skins: dict[str, list[str]]
    skins_by_storey: dict[str, dict[str, list[str]]]
    windows: dict[str, int]
    windows_by_storey: dict[str, dict[str, int]]
    floor_glass: list[int]
    ribbon_windows: int
    glazing_ratio: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "storeys": self.storeys,
            "footprint_shape": self.footprint_shape,
            "width_m": _r(self.width_m),
            "depth_m": _r(self.depth_m),
            "storey_areas_m2": [_r(a) for a in self.storey_areas_m2],
            "offsets": {k: _r(v) for k, v in sorted(self.offsets.items())},
            "roofs": [roof.to_dict() for roof in self.roofs],
            "main_roof": self.main_roof,
            "roof_types": sorted(self.roof_types),
            "roof_volumes": self.roof_volumes,
            "roof_bands": sorted(self.roof_bands),
            "garage": self.garage,
            "garage_doors": self.garage_doors,
            "garage_door_facades": sorted(self.garage_door_facades),
            "garage_under_upper": self.garage_under_upper,
            "entrance_facades": sorted(self.entrance_facades),
            "porch": self.porch,
            "balconies": self.balconies,
            "covered_balconies": self.covered_balconies,
            "chimney": self.chimney,
            "plinth": self.plinth,
            "skins": {k: sorted(v) for k, v in sorted(self.skins.items())},
            "skins_by_storey": {
                lv: {k: sorted(v) for k, v in sorted(by.items())}
                for lv, by in sorted(self.skins_by_storey.items())
            },
            "windows": dict(sorted(self.windows.items())),
            "windows_by_storey": {
                lv: dict(sorted(by.items())) for lv, by in sorted(self.windows_by_storey.items())
            },
            "floor_glass": sorted(self.floor_glass),
            "ribbon_windows": self.ribbon_windows,
            "glazing_ratio": {k: _r(v) for k, v in sorted(self.glazing_ratio.items())},
        }


def _slab_polygon(slab: Slab) -> ShapelyPolygon:
    return ShapelyPolygon(to_absolute(slab.properties.outline, slab.position, slab.rotation))


def _roof_polygon(roof: Roof) -> ShapelyPolygon:
    return ShapelyPolygon(to_absolute(roof.properties.outline, roof.position, roof.rotation))


def _room_polygon(room: Room) -> ShapelyPolygon:
    return ShapelyPolygon(to_absolute(room.properties.boundary, room.position, room.rotation))


def _host_id(element: Door | Window) -> uuid.UUID | None:
    return next(
        (r.target_id for r in element.relationships if r.kind == RelationshipKind.HOSTED_BY),
        None,
    )


def _is_cover_key(key: str) -> bool:
    """Porch roof or balcony cover: a roof over no building volume."""
    return key == PORCH_ROOF_KEY or key.startswith(BALCONY_ROOF_PREFIX)


def measure_house(model: BuildingModel) -> HouseFacts:
    level_index = {lv.id: lv.index for lv in model.levels}

    def index_of(level_id: uuid.UUID | None) -> int:
        return level_index.get(level_id, 0) if level_id is not None else 0

    elements = model.elements
    walls = {el.id: el for el in elements if isinstance(el, Wall)}
    exterior = {wid: w for wid, w in walls.items() if w.properties.wall_kind == WallKind.EXTERIOR}
    facade_of: dict[uuid.UUID, str] = {}
    for wid, w in exterior.items():
        side = facade_of_wall(w.properties.wall_kind, w.rotation.z)
        if side is not None:
            facade_of[wid] = str(side)

    # Storey outlines (floor and ground slabs only).
    by_level: dict[int, list[BaseGeometry]] = defaultdict(list)
    ground_slab: Slab | None = None
    for el in elements:
        if isinstance(el, Slab) and el.properties.slab_kind in FLOOR_SLABS:
            by_level[index_of(el.level_id)].append(_slab_polygon(el))
            if el.properties.slab_kind == SlabKind.GROUND and (
                ground_slab is None or el.semantic_key == "slab:ground"
            ):
                ground_slab = el
    outlines: dict[int, BaseGeometry] = {i: unary_union(p) for i, p in by_level.items()}
    level_indices = sorted(lv.index for lv in model.levels)
    storey_areas = [outlines[i].area if i in outlines else 0.0 for i in level_indices]

    ground_index = level_indices[0] if level_indices else 0
    if ground_slab is not None:
        sunken = [  # a raised house's garages lie on slabs of their own (1.7.0)
            _slab_polygon(e)
            for e in elements
            if isinstance(e, Slab) and e.semantic_key.startswith("slab:garage:")
        ]
        ground_shape: BaseGeometry = unary_union([_slab_polygon(ground_slab), *sunken])
    else:
        ground_shape = unary_union(
            [
                ShapelyPolygon(wall_frame(w).footprint())
                for w in exterior.values()
                if index_of(w.level_id) == ground_index
            ]
        )
    if ground_shape.is_empty:
        width = depth = 0.0
    else:
        gx0, gy0, gx1, gy1 = ground_shape.bounds
        width, depth = gx1 - gx0, gy1 - gy0

    offsets: dict[str, float] = {}
    if len(outlines) > 1:
        bottom, top = outlines[min(outlines)], outlines[max(outlines)]
        bx0, by0, bx1, by1 = bottom.bounds
        tx0, ty0, tx1, ty1 = top.bounds
        offsets = {
            "front": by0 - ty0,
            "rear": ty1 - by1,
            "left": bx0 - tx0,
            "right": tx1 - bx1,
        }

    # Roofs.
    roofs = [el for el in elements if isinstance(el, Roof)]
    facts = [
        RoofFact(
            type=str(r.properties.roof_type),
            pitch_deg=r.properties.pitch_deg,
            ridge=None
            if r.properties.roof_type == "flat"
            else ("along_street" if r.properties.ridge_axis == "x" else "across_street"),
            level=index_of(r.level_id),
            plan_area_m2=_roof_polygon(r).area,
            overhang_m=r.dimensions.overhang,
            band=r.properties.role == "band",
            gable_end=r.properties.gable_end is not None,
            key=r.semantic_key,
        )
        for r in roofs
    ]
    facts.sort(key=lambda f: (f.band, -round(f.plan_area_m2, 6), f.key))
    volume_roofs = [f for f in facts if not f.band and not _is_cover_key(f.key)]
    main_roof = volume_roofs[0].type if volume_roofs else None
    roof_types = sorted({f.type for f in facts if not f.band})
    roof_bands = sorted(
        {
            str(FACADE_OF_PLAN_SIDE[_OPPOSITE_SIDE[r.properties.high_side]])
            for r in roofs
            if r.properties.role == "band" and r.properties.high_side is not None
        }
    )

    # Rooms, doors, windows.
    rooms = [el for el in elements if isinstance(el, Room)]
    garages = [r for r in rooms if r.properties.room_type == RoomType.GARAGE]
    garage_under_upper = False
    for g in garages:
        poly = _room_polygon(g)
        gi = index_of(g.level_id)
        above = [outlines[i] for i in outlines if i > gi]
        if poly.area > 0 and above:
            covered = unary_union(above).intersection(poly).area
            if covered / poly.area > UNDER_UPPER_SHARE:
                garage_under_upper = True

    doors = [el for el in elements if isinstance(el, Door)]
    garage_door_facades: list[str] = []
    entrance_facades: set[str] = set()
    for d in doors:
        host = _host_id(d)
        facade = facade_of.get(host) if host is not None else None
        if d.properties.door_kind == DoorKind.GARAGE and facade is not None:
            garage_door_facades.append(facade)
        if d.properties.door_kind == DoorKind.ENTRANCE and facade is not None:
            entrance_facades.add(facade)
    garage_doors = sum(1 for d in doors if d.properties.door_kind == DoorKind.GARAGE)

    windows: dict[str, int] = defaultdict(int)
    windows_by_storey: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    window_area: dict[str, float] = defaultdict(float)
    floor_glass: set[int] = set()
    ribbons = 0
    for el in elements:
        if not isinstance(el, Window):
            continue
        host = _host_id(el)
        facade = facade_of.get(host) if host is not None else None
        if facade is None or host is None:
            continue
        lv = index_of(exterior[host].level_id)
        windows[facade] += 1
        windows_by_storey[str(lv)][facade] += 1
        window_area[facade] += el.dimensions.width * el.dimensions.height
        if el.position.z < FLOOR_GLASS_SILL_M:
            floor_glass.add(lv)
        if (
            el.dimensions.width >= RIBBON_MIN_WIDTH_M
            and el.dimensions.height <= RIBBON_MAX_HEIGHT_M
        ):
            ribbons += 1

    skins: dict[str, set[str]] = defaultdict(set)
    skins_by_storey: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    wall_area: dict[str, float] = defaultdict(float)
    for wid, w in exterior.items():
        facade = facade_of.get(wid)
        if facade is None:
            continue
        wall_area[facade] += w.dimensions.length * w.dimensions.height
        finish = w.properties.finish_right_id
        if finish is not None:
            skins[facade].add(str(finish))
            skins_by_storey[str(index_of(w.level_id))][facade].add(str(finish))

    return HouseFacts(
        storeys=len(model.levels),
        footprint_shape=measure_footprint(model).shape,
        width_m=width,
        depth_m=depth,
        storey_areas_m2=storey_areas,
        offsets=offsets,
        roofs=facts,
        main_roof=main_roof,
        roof_types=roof_types,
        roof_volumes=len(volume_roofs),
        roof_bands=roof_bands,
        garage=bool(garages),
        garage_doors=garage_doors,
        garage_door_facades=sorted(garage_door_facades),
        garage_under_upper=garage_under_upper,
        entrance_facades=sorted(entrance_facades),
        porch=any(r.semantic_key == PORCH_ROOF_KEY for r in roofs)
        or any(isinstance(el, Column) for el in elements),
        balconies=sum(1 for r in rooms if r.properties.room_type == RoomType.BALCONY),
        covered_balconies=sum(1 for r in roofs if r.semantic_key.startswith(BALCONY_ROOF_PREFIX)),
        chimney=any(isinstance(el, Chimney) for el in elements),
        plinth=any(w.properties.plinth_height is not None for w in exterior.values()),
        skins={k: sorted(v) for k, v in skins.items()},
        skins_by_storey={
            lv: {k: sorted(v) for k, v in by.items()} for lv, by in skins_by_storey.items()
        },
        windows=dict(windows),
        windows_by_storey={lv: dict(by) for lv, by in windows_by_storey.items()},
        floor_glass=sorted(floor_glass),
        ribbon_windows=ribbons,
        glazing_ratio={
            k: (window_area[k] / area if area > 0 else 0.0) for k, area in wall_area.items()
        },
    )
