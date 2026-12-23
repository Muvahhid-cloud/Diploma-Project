"""An integrated garage (spec 1.5.0, features.garage.integrated, docs/3d-engine.md §16.26):
the garage inside the house, under the upper storey, instead of a low annex beside it.

The layout engine plans every storey on one rectangle and puts the garage beside it on the
ground floor. On the chosen, valid model this step brings it into the house:

- the garage deepens to the house's full depth (its far wall moves, its side wall lengthens,
  its floor and the ground slab follow); a window of the house wall it now covers is left out,
  so the rules check that every room keeps its daylight;
- on a house of two or more storeys, every upper storey gets a room above the garage: new
  outside walls over the garage's, the storey's side wall between it and the house (now an
  inside wall, its windows left out), a door from the landing or corridor beside it, windows
  sized for the profile's glazing ratio in the storey's window style; the floor slab grows
  over it, the main roof's edge moves out over the top one and the garage walls carry the
  floor above;
- on a one-storey house, the main roof's edge moves out over the garage and the garage walls
  carry it;
- either way the garage's own roof is removed.

Kept only if the model stays valid and adds no rules finding; otherwise the garage stays a
side annex and `LAYOUT_GARAGE_KEPT_SIDE` says why. Pure and deterministic.
"""

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry import box

from app.modules.building.elements import (
    Door,
    Element,
    Relationship,
    Roof,
    Room,
    Slab,
    Wall,
    Window,
)
from app.modules.building.enums import (
    DoorKind,
    RelationshipKind,
    RoomType,
    SlabKind,
    WallKind,
    Zone,
)
from app.modules.building.geometry import to_absolute
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Vec2
from app.modules.building.specification import BuildingSpecification, FacadeSide
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.layout.massing import _RefusedError
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile

TOL = 1e-3
STORE_MIN_DEPTH = 1.5  # m: behind the garage, less only deepens it


@dataclass
class Integrated:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


def _r(v: float) -> float:
    return round(v + 0.0, 3)


def integrate_garage(
    model: BuildingModel,
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    materials: Iterable[str] | None,
    id_namespace: uuid.UUID,
) -> Integrated:
    garage_req = spec.features.garage
    result = Integrated(model)
    if garage_req is None or not garage_req.integrated:
        return result
    path = "/features/garage/integrated"
    try:
        elements = _Integrate(
            model, config, id_namespace, profile.windows.min_glazing_to_floor_ratio
        ).run()
    except _RefusedError as exc:
        result.warnings.append(_kept(path, str(exc)))
        return result
    candidate = model.model_copy(update={"elements": elements})
    known = error_keys(validate_model(model, material_ids=materials))
    findings = {(i.code, i.path) for i in check_model(model, profile)}
    bad = new_errors(validate_model(candidate, material_ids=materials), known)
    new = [f for f in check_model(candidate, profile) if (f.code, f.path) not in findings]
    if bad or new:
        result.warnings.append(_kept(path, (bad or new)[0].message))
        return result
    result.model = candidate
    upper = len(model.levels) > 1
    result.notes.append(
        "The garage is inside the house"
        + (", under the upper storey." if upper else ", under the main roof.")
    )
    return result


def _kept(path: str, why: str) -> Issue:
    return Issue(
        severity="warning",
        code="LAYOUT_GARAGE_KEPT_SIDE",
        path=path,
        message=f"The garage could not be brought into the house ({why}); it stays beside it.",
    )


def _grown_slab(slab: Slab, extra: "ShapelyPolygon") -> Slab:
    pts = to_absolute(slab.properties.outline, slab.position, slab.rotation)
    grown = ShapelyPolygon(pts).union(extra).simplify(0.0005)
    if not isinstance(grown, ShapelyPolygon):
        raise _RefusedError(f"{slab.name} would split")
    coords = [(_r(x), _r(y)) for x, y in grown.exterior.coords[:-1]]
    if ShapelyPolygon(coords).exterior.is_ccw is False:
        coords.reverse()
    ox, oy = min(x for x, _ in coords), min(y for _, y in coords)
    outline = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in coords]
    holes = [
        [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in to_absolute(h, slab.position, slab.rotation)]
        for h in slab.properties.holes
    ]
    area = ShapelyPolygon(
        [(v.x, v.y) for v in outline], [[(v.x, v.y) for v in h] for h in holes]
    ).area
    return slab.model_copy(
        update={
            "position": slab.position.model_copy(update={"x": ox, "y": oy}),
            "properties": slab.properties.model_copy(update={"outline": outline, "holes": holes}),
            "dimensions": slab.dimensions.model_copy(update={"area": _r(area)}),
        }
    )


def _line(w: Wall) -> tuple[tuple[float, float], tuple[float, float]]:
    a = (w.position.x, w.position.y)
    b = (
        w.position.x + math.cos(w.rotation.z) * w.dimensions.length,
        w.position.y + math.sin(w.rotation.z) * w.dimensions.length,
    )
    return (_r(a[0]), _r(a[1])), (_r(b[0]), _r(b[1]))


class _Integrate:
    def __init__(
        self, model: BuildingModel, config: LayoutConfig, ns: uuid.UUID, ratio: float
    ) -> None:
        self.model = model
        self.ratio = ratio
        self.extra: list[Element] = []
        self.cfg = config
        self.ns = ns

    def run(self) -> list[Element]:
        els = list(self.model.elements)
        garage = next(
            (e for e in els if isinstance(e, Room) and e.properties.room_type == RoomType.GARAGE),
            None,
        )
        if garage is None:
            raise _RefusedError("the house has no garage")
        gpts = to_absolute(garage.properties.boundary, garage.position, garage.rotation)
        gx0, gy0 = min(x for x, _ in gpts), min(y for _, y in gpts)
        gx1, gy1 = max(x for x, _ in gpts), max(y for _, y in gpts)
        ground = self.model.levels[0].id
        house = [
            e
            for e in els
            if isinstance(e, Room)
            and e.level_id == ground
            and e.properties.room_type != RoomType.GARAGE
            and e.properties.zone.value != "exterior"
        ]
        hpts = [
            p for r in house for p in to_absolute(r.properties.boundary, r.position, r.rotation)
        ]
        hx0, hy0 = min(x for x, _ in hpts), min(y for _, y in hpts)
        hx1, hy1 = max(x for x, _ in hpts), max(y for _, y in hpts)
        if gx1 <= hx0 + TOL:
            side, width = FacadeSide.LEFT, gx1 - gx0
        elif gx0 >= hx1 - TOL:
            side, width = FacadeSide.RIGHT, gx1 - gx0
        else:
            raise _RefusedError("the garage does not stand beside the house")
        if gy0 > hy0 + TOL:
            raise _RefusedError("the garage does not start at the front")
        depth = _r(hy1 - gy1)  # how much deeper the garage gets
        out: dict[uuid.UUID, Element | None] = {}

        # 1. The garage reaches the house's full depth.
        if depth > TOL:
            self.deepen(els, garage, (gx0, gy0, gx1, gy1), hy1, out)
        # 2. Above it: a room on every upper storey, or the main roof.
        garage_roof = next(
            (e for e in els if isinstance(e, Roof) and e.semantic_key == "roof:garage"), None
        )
        kept = [out.get(e.id, e) for e in els]
        merged: list[Element] = [e for e in kept if e is not None] + self.extra
        model = self.model.model_copy(update={"elements": merged})
        carried: Slab | Roof | None
        if len(self.model.levels) > 1:
            edge = gx1 if side == FacadeSide.LEFT else gx0
            for level in range(1, len(self.model.levels)):
                model = self.room_above(model, level, side, (gx0, gx1), gy0, hy1, edge)
            roof = self.widen_roof(model, side, width)
            model = model.model_copy(
                update={"elements": [roof if e.id == roof.id else e for e in model.elements]}
            )
            carried = next(
                (e for e in model.elements if isinstance(e, Slab) and e.semantic_key == "slab:L1"),
                None,
            )
        else:
            roof = self.widen_roof(model, side, width)
            carried = roof
            model = model.model_copy(
                update={"elements": [roof if e.id == roof.id else e for e in model.elements]}
            )
        if carried is None:
            raise _RefusedError("there is no floor above the garage")
        # 3. The garage walls carry what is above them; its own roof goes.
        final: list[Element] = []
        for e in model.elements:
            if garage_roof is not None and e.id == garage_roof.id:
                continue
            if isinstance(e, Wall) and (e.semantic_key or "").startswith("wall:garage"):
                rels = [
                    r
                    for r in e.relationships
                    if not (
                        r.kind == RelationshipKind.SUPPORTS
                        and garage_roof is not None
                        and r.target_id == garage_roof.id
                    )
                ] + [Relationship(kind=RelationshipKind.SUPPORTS, target_id=carried.id)]
                e = e.model_copy(update={"relationships": rels})
            final.append(e)
        return final

    def deepen(
        self,
        els: list[Element],
        garage: Room,
        g: tuple[float, float, float, float],
        far: float,
        out: dict[uuid.UUID, Element | None],
    ) -> None:
        gx0, gy0, gx1, gy1 = g
        # A normal garage keeps its depth; behind it a store room (reached through the garage)
        # fills the rest of the house's depth. A thin strip only deepens the garage.
        store = far - gy1 >= STORE_MIN_DEPTH
        store_id = uuid.uuid5(self.ns, "room:garage_store")
        for e in els:
            if not isinstance(e, Wall) or not (e.semantic_key or "").startswith("wall:garage"):
                continue
            a, b = _line(e)
            if abs(a[1] - gy1) < TOL and abs(b[1] - gy1) < TOL:  # the far wall
                moved = e.model_copy(
                    update={"position": e.position.model_copy(update={"y": _r(far)})}
                )
                if not store:
                    out[e.id] = moved
                    continue
                out[e.id] = e.model_copy(
                    update={
                        "properties": e.properties.model_copy(
                            update={
                                "wall_kind": WallKind.INTERIOR,
                                "finish_right_id": e.properties.finish_left_id,
                                "finish_right_color": e.properties.finish_left_color,
                                "plinth_height": None,
                                "plinth_material_id": None,
                            }
                        ),
                        "relationships": [
                            *e.relationships,
                            Relationship(kind=RelationshipKind.BOUNDS, target_id=store_id),
                        ],
                    }
                )
                key = f"{e.semantic_key}:store"
                self.extra.append(
                    moved.model_copy(
                        update={
                            "id": uuid.uuid5(self.ns, key),
                            "semantic_key": key,
                            "name": f"{e.name} (store)",
                            "relationships": [
                                *[r for r in e.relationships if r.kind != RelationshipKind.BOUNDS],
                                Relationship(kind=RelationshipKind.BOUNDS, target_id=store_id),
                            ],
                        }
                    )
                )
                door = self.door_between(els, e, garage, store_id, "door:garage_store")
                if door is not None:
                    self.extra.append(door)
            elif abs(a[0] - b[0]) < TOL:  # the side wall lengthens
                y0, y1 = min(a[1], b[1]), max(a[1], b[1])
                if abs(y1 - gy1) > TOL:
                    continue
                start = (a[0], far) if a[1] > b[1] else a
                out[e.id] = e.model_copy(
                    update={
                        "position": e.position.model_copy(update={"x": start[0], "y": start[1]}),
                        "dimensions": e.dimensions.model_copy(update={"length": _r(far - y0)}),
                    }
                )
        if store:
            rect = box(gx0, gy1, gx1, far)
            self.extra.append(
                garage.model_copy(
                    update={
                        "id": store_id,
                        "name": "Store",
                        "semantic_key": "room:garage_store",
                        "position": garage.position.model_copy(update={"x": _r(gx0), "y": _r(gy1)}),
                        "relationships": [],
                        "properties": garage.properties.model_copy(
                            update={
                                "room_type": RoomType.STORAGE,
                                "boundary": [
                                    Vec2(x=0.0, y=0.0),
                                    Vec2(x=_r(gx1 - gx0), y=0.0),
                                    Vec2(x=_r(gx1 - gx0), y=_r(far - gy1)),
                                    Vec2(x=0.0, y=_r(far - gy1)),
                                ],
                            }
                        ),
                        "dimensions": garage.dimensions.model_copy(
                            update={"area": _r(rect.area), "perimeter": _r(rect.length)}
                        ),
                    }
                )
            )
        else:
            rect = box(gx0, gy0, gx1, far)
            rel = [
                Vec2(x=0.0, y=0.0),
                Vec2(x=_r(gx1 - gx0), y=0.0),
                Vec2(x=_r(gx1 - gx0), y=_r(far - gy0)),
                Vec2(x=0.0, y=_r(far - gy0)),
            ]
            out[garage.id] = garage.model_copy(
                update={
                    "position": garage.position.model_copy(update={"x": _r(gx0), "y": _r(gy0)}),
                    "properties": garage.properties.model_copy(update={"boundary": rel}),
                    "dimensions": garage.dimensions.model_copy(
                        update={"area": _r(rect.area), "perimeter": _r(rect.length)}
                    ),
                }
            )
        # The ground slab under the deeper garage, and the windows now facing into it.
        half = max(
            (
                e.dimensions.thickness / 2
                for e in els
                if isinstance(e, Wall) and (e.semantic_key or "").startswith("wall:garage")
            ),
            default=0.15,
        )
        for e in els:
            if isinstance(e, Slab) and e.properties.slab_kind == SlabKind.GROUND:
                if e.semantic_key != "slab:ground":
                    continue
                pts = to_absolute(e.properties.outline, e.position, e.rotation)
                grown = ShapelyPolygon(pts).union(
                    box(gx0 - half, gy0 - half, gx1 + half, far + half)
                )
                grown = grown.simplify(0.0005)
                if not isinstance(grown, ShapelyPolygon):
                    raise _RefusedError("the ground slab would split")
                coords = [(_r(x), _r(y)) for x, y in grown.exterior.coords[:-1]]
                if ShapelyPolygon(coords).exterior.is_ccw is False:
                    coords.reverse()
                ox, oy = min(x for x, _ in coords), min(y for _, y in coords)
                outline = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in coords]
                holes = [
                    [
                        Vec2(x=_r(x - ox), y=_r(y - oy))
                        for x, y in to_absolute(h, e.position, e.rotation)
                    ]
                    for h in e.properties.holes
                ]
                area = ShapelyPolygon(
                    [(v.x, v.y) for v in outline], [[(v.x, v.y) for v in h] for h in holes]
                ).area
                out[e.id] = e.model_copy(
                    update={
                        "position": e.position.model_copy(update={"x": ox, "y": oy}),
                        "properties": e.properties.model_copy(
                            update={"outline": outline, "holes": holes}
                        ),
                        "dimensions": e.dimensions.model_copy(update={"area": _r(area)}),
                    }
                )
        walls = {e.id: e for e in els if isinstance(e, Wall)}
        for o in els:
            if not isinstance(o, Window | Door) or o.level_id != self.model.levels[0].id:
                continue
            host = next(
                (
                    walls[r.target_id]
                    for r in o.relationships
                    if r.kind == RelationshipKind.HOSTED_BY and r.target_id in walls
                ),
                None,
            )
            if host is None or (host.semantic_key or "").startswith("wall:garage"):
                continue
            a, b = _line(host)
            if abs(a[0] - b[0]) > TOL or not (gx0 - TOL <= a[0] <= gx1 + TOL):
                continue  # not the house wall the garage stands against
            u = o.position.x + o.dimensions.width / 2
            y = a[1] + (u if b[1] >= a[1] else -u)
            if gy1 - TOL <= y <= far + TOL:
                if isinstance(o, Door):
                    continue  # a door onto the garage is fine
                out[o.id] = None

    def door_between(
        self, els: list[Element], wall: Wall, a: Room, b_id: uuid.UUID, key: str
    ) -> Door | None:
        """An inside door in the middle of `wall` between room `a` and room `b_id`."""
        template = next(
            (
                e
                for e in els
                if isinstance(e, Door)
                and e.level_id == wall.level_id
                and e.properties.door_kind == DoorKind.INTERIOR
            ),
            None,
        )
        if template is None or wall.dimensions.length < template.dimensions.width + 1.0:
            return None
        return template.model_copy(
            update={
                "id": uuid.uuid5(self.ns, key),
                "name": "Door to the store",
                "semantic_key": key,
                "position": template.position.model_copy(
                    update={"x": _r((wall.dimensions.length - template.dimensions.width) / 2)}
                ),
                "relationships": [
                    Relationship(kind=RelationshipKind.HOSTED_BY, target_id=wall.id),
                    Relationship(kind=RelationshipKind.CONNECTS, target_id=a.id),
                    Relationship(kind=RelationshipKind.CONNECTS, target_id=b_id),
                ],
            }
        )

    def room_above(
        self,
        model: BuildingModel,
        level: int,
        side: FacadeSide,
        g: tuple[float, float],
        front: float,
        far: float,
        edge: float,
    ) -> BuildingModel:
        """A room above the garage on storey `level` (see the module docstring)."""
        gx0, gx1 = g
        lv = model.levels[level]
        els = list(model.elements)
        old = next(
            (
                e
                for e in els
                if isinstance(e, Wall)
                and e.level_id == lv.id
                and e.properties.wall_kind == WallKind.EXTERIOR
                and abs(_line(e)[0][0] - edge) < TOL
                and abs(_line(e)[1][0] - edge) < TOL
            ),
            None,
        )
        if old is None:
            raise _RefusedError(f"storey {level + 1} has no side wall above the garage's")
        top = level == len(model.levels) - 1
        roof = next((e for e in els if isinstance(e, Roof) and e.semantic_key == "roof:main"), None)
        above = next(
            (e for e in els if isinstance(e, Slab) and e.semantic_key == f"slab:L{level + 1}"),
            None,
        )
        carries = roof if top else above
        if carries is None:
            raise _RefusedError(f"nothing above storey {level + 1}")
        room_id = uuid.uuid5(self.ns, f"room:L{level}:above_garage")
        ns = f"wall:ext:L{level}:garage"
        if side == FacadeSide.LEFT:
            loop = [
                ("S", (gx0, front), (edge, front)),
                ("W", (gx0, far), (gx0, front)),
                ("N", (edge, far), (gx0, far)),
            ]
        else:
            loop = [
                ("S", (edge, front), (gx1, front)),
                ("E", (gx1, front), (gx1, far)),
                ("N", (gx1, far), (edge, far)),
            ]
        new_walls: list[Wall] = []
        for tag, a, b in loop:
            key = f"{ns}:{tag}"
            new_walls.append(
                old.model_copy(
                    update={
                        "id": uuid.uuid5(self.ns, key),
                        "name": f"{old.name} ({tag}, above the garage)",
                        "semantic_key": key,
                        "position": old.position.model_copy(update={"x": a[0], "y": a[1]}),
                        "rotation": old.rotation.model_copy(
                            update={"z": round(math.atan2(b[1] - a[1], b[0] - a[0]), 6)}
                        ),
                        "dimensions": old.dimensions.model_copy(
                            update={"length": _r(math.hypot(b[0] - a[0], b[1] - a[1]))}
                        ),
                        "relationships": [
                            Relationship(kind=RelationshipKind.SUPPORTS, target_id=carries.id),
                            Relationship(kind=RelationshipKind.BOUNDS, target_id=room_id),
                        ],
                    }
                )
            )
        # The old side wall is now between the house and the new room.
        inner = old.properties.finish_left_id
        partition = old.model_copy(
            update={
                "properties": old.properties.model_copy(
                    update={
                        "wall_kind": WallKind.INTERIOR,
                        "finish_right_id": inner,
                        "finish_right_color": old.properties.finish_left_color,
                        "plinth_height": None,
                        "plinth_material_id": None,
                    }
                ),
                "relationships": [
                    *old.relationships,
                    Relationship(kind=RelationshipKind.BOUNDS, target_id=room_id),
                ],
            }
        )
        x0, x1 = gx0, gx1
        rect = box(x0, front, x1, far)
        template_room = next(
            (
                e
                for e in els
                if isinstance(e, Room)
                and e.level_id == lv.id
                and e.properties.room_type == RoomType.BEDROOM
            ),
            next(e for e in els if isinstance(e, Room) and e.level_id == lv.id),
        )
        room = template_room.model_copy(
            update={
                "id": room_id,
                "name": "Room above the garage",
                "semantic_key": f"room:L{level}:above_garage",
                "position": template_room.position.model_copy(update={"x": _r(x0), "y": _r(front)}),
                "relationships": [],
                "dimensions": template_room.dimensions.model_copy(
                    update={"area": _r(rect.area), "perimeter": _r(rect.length)}
                ),
                "properties": template_room.properties.model_copy(
                    update={
                        "room_type": RoomType.STUDY,
                        "zone": Zone.PRIVATE,
                        "boundary": [
                            Vec2(x=0.0, y=0.0),
                            Vec2(x=_r(x1 - x0), y=0.0),
                            Vec2(x=_r(x1 - x0), y=_r(far - front)),
                            Vec2(x=0.0, y=_r(far - front)),
                        ],
                    }
                ),
            }
        )
        # The windows of the old side wall face the new room now: left out (rules check).
        hosted = {
            o.id
            for o in els
            if isinstance(o, Window)
            and any(
                r.kind == RelationshipKind.HOSTED_BY and r.target_id == old.id
                for r in o.relationships
            )
        }
        # A door from the landing or corridor beside it.
        (_, ay), _ = _line(old)
        # Preferably from the landing or a corridor; else from a bedroom or study beside it.
        circulation = sorted(
            (
                e
                for e in els
                if isinstance(e, Room)
                and e.level_id == lv.id
                and e.properties.room_type
                in (
                    RoomType.CORRIDOR,
                    RoomType.HALL,
                    RoomType.BEDROOM,
                    RoomType.STUDY,
                )
            ),
            key=lambda r: (r.properties.zone != Zone.CIRCULATION, r.semantic_key or ""),
        )
        template_door = next(
            (
                e
                for e in els
                if isinstance(e, Door)
                and e.level_id == lv.id
                and e.properties.door_kind == DoorKind.INTERIOR
            ),
            None,
        )
        if template_door is None:
            raise _RefusedError(f"storey {level + 1} has no inside door to copy")
        dw = template_door.dimensions.width
        door = None
        for c in circulation:
            pts = to_absolute(c.properties.boundary, c.position, c.rotation)
            ys = sorted({y for x, y in pts if abs(x - edge) < TOL})
            if len(ys) < 2 or ys[-1] - ys[0] < dw + 0.4:
                continue
            mid = (ys[0] + ys[-1]) / 2
            along = abs(mid - ay) - dw / 2  # the old wall runs from (ax, ay) toward (bx, by)
            door = template_door.model_copy(
                update={
                    "id": uuid.uuid5(self.ns, f"door:L{level}:above_garage"),
                    "name": "Door to the room above the garage",
                    "semantic_key": f"door:L{level}:above_garage",
                    "position": template_door.position.model_copy(update={"x": _r(along)}),
                    "relationships": [
                        Relationship(kind=RelationshipKind.HOSTED_BY, target_id=old.id),
                        Relationship(kind=RelationshipKind.CONNECTS, target_id=c.id),
                        Relationship(kind=RelationshipKind.CONNECTS, target_id=room_id),
                    ],
                }
            )
            break
        if door is None:
            raise _RefusedError(
                f"no landing or corridor on storey {level + 1} reaches the garage side"
            )
        # Windows on the new outside walls, in the storey's window style, for its daylight.
        template_window = next(
            (o for o in els if isinstance(o, Window) and o.level_id == lv.id and o.id in hosted),
            next((o for o in els if isinstance(o, Window) and o.level_id == lv.id), None),
        )
        windows: list[Element] = []
        if template_window is not None:
            need = self.ratio * rect.area
            h = template_window.dimensions.height
            outer = new_walls  # front, side and back: it is lit like a corner room
            share = need / max(len(outer), 1) / h + 0.05
            for w in outer:
                usable = w.dimensions.length - 2 * (w.dimensions.thickness / 2 + 0.45)
                width = _r(min(max(share, template_window.dimensions.width), usable))
                if width < 0.6:
                    continue
                key = f"window:L{level}:above_garage:{w.semantic_key[-1]}"
                windows.append(
                    template_window.model_copy(
                        update={
                            "id": uuid.uuid5(self.ns, key),
                            "name": "Window of the room above the garage",
                            "semantic_key": key,
                            "position": template_window.position.model_copy(
                                update={"x": _r((w.dimensions.length - width) / 2)}
                            ),
                            "dimensions": template_window.dimensions.model_copy(
                                update={"width": width}
                            ),
                            "relationships": [
                                Relationship(kind=RelationshipKind.HOSTED_BY, target_id=w.id)
                            ],
                        }
                    )
                )
        # The floor of this storey grows over the garage.
        out: list[Element] = []
        half = old.dimensions.thickness / 2
        for e in els:
            if e.id in hosted:
                continue
            if e.id == old.id:
                out.append(partition)
                continue
            if isinstance(e, Slab) and e.semantic_key == f"slab:L{level}":
                e = _grown_slab(e, box(x0 - half, front - half, x1 + half, far + half))
            out.append(e)
        out += [*new_walls, room, door, *windows]
        return model.model_copy(update={"elements": out})

    def widen_roof(self, model: BuildingModel, side: FacadeSide, width: float) -> Roof:
        """One storey: the main roof's edge on the garage side moves out over the garage."""
        roof = next(
            (e for e in model.elements if isinstance(e, Roof) and e.semantic_key == "roof:main"),
            None,
        )
        if roof is None:
            raise _RefusedError("the house has no main roof")
        pts = to_absolute(roof.properties.outline, roof.position, roof.rotation)
        edge = min(x for x, _ in pts) if side == FacadeSide.LEFT else max(x for x, _ in pts)
        shift = -width if side == FacadeSide.LEFT else width
        moved = [(_r(x + shift) if abs(x - edge) < TOL else x, y) for x, y in pts]
        ox, oy = min(x for x, _ in moved), min(y for _, y in moved)
        return roof.model_copy(
            update={
                "position": roof.position.model_copy(update={"x": _r(ox), "y": _r(oy)}),
                "properties": roof.properties.model_copy(
                    update={"outline": [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in moved]}
                ),
            }
        )
