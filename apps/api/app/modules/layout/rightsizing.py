"""Leftover space in service rooms becomes storage (layout@1.16.0, docs/3d-engine.md §16.19).

The planner divides each band among its rooms, so a room the program wants small can end up
large where a band has space to spare: a 14 m² guest WC, a 25 m² entrance hall. An architect
would put that space to use. On the chosen model, a room of a type in `RIGHT_SIZE` that is
larger than its cap is split with the existing `add_wall` operation (building/operations): the
part with every door of the room keeps it at about its sensible size; the rest becomes a store,
a cloakroom or a walk-in closet with a door from the kept part. Bedrooms far above their size
get a walk-in closet the same way.

Each split is kept only if the model stays valid, adds no rules finding and no unreachable
room; the furniture of both parts is laid out again with the usual templates. Rectangular
rooms only. Pure and deterministic.
"""

import itertools
import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from shapely.geometry import LineString
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import Door, Element, Furniture, Room, Wall, Window
from app.modules.building.enums import RelationshipKind, RoomType
from app.modules.building.geometry import to_absolute, wall_axis
from app.modules.building.model import BuildingModel
from app.modules.building.operations.apply import apply_operation
from app.modules.building.operations.relationships import refresh_level_relationships
from app.modules.building.operations.schemas import (
    AddWall,
    OperationRejected,
    RenameRoom,
)
from app.modules.building.validation import errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.layout.furnish import FurnishRoom, furnish_rooms
from app.modules.layout.plan import Rect
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile


@dataclass(frozen=True)
class SizeRule:
    cap: float  # split above this area (m²)
    keep: float  # the kept part's area
    new_type: RoomType
    new_name: str


#: Design defaults (not rules: minimums stay in the rules profile).
RIGHT_SIZE: dict[RoomType, SizeRule] = {
    RoomType.WC: SizeRule(4.5, 2.6, RoomType.STORAGE, "Storage"),
    RoomType.EN_SUITE: SizeRule(9.0, 5.5, RoomType.STORAGE, "Linen store"),
    RoomType.BATHROOM: SizeRule(12.0, 8.0, RoomType.STORAGE, "Linen store"),
    RoomType.LAUNDRY: SizeRule(10.0, 6.0, RoomType.STORAGE, "Storage"),
    RoomType.UTILITY: SizeRule(10.0, 6.0, RoomType.STORAGE, "Storage"),
    RoomType.ENTRANCE: SizeRule(14.0, 9.0, RoomType.STORAGE, "Cloakroom"),
    RoomType.BEDROOM: SizeRule(26.0, 20.0, RoomType.WALK_IN_CLOSET, "Walk-in closet"),
}
MIN_PART = 1.2  # the new room's depth (m): a usable store or closet


@dataclass
class RightSized:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)


def _openings_of(model: BuildingModel, room: Room) -> list[tuple[float, float, bool]]:
    """(x, y, is_door) at the centre of each opening on the room's boundary (plan)."""
    poly = ShapelyPolygon(to_absolute(room.properties.boundary, room.position, room.rotation))
    walls = {e.id: e for e in model.elements if isinstance(e, Wall)}
    out = []
    for e in model.elements:
        if not isinstance(e, Door | Window) or e.level_id != room.level_id:
            continue
        host = next(
            (
                walls.get(r.target_id)
                for r in e.relationships
                if r.kind == RelationshipKind.HOSTED_BY
            ),
            None,
        )
        if host is None:
            continue
        (ax, ay), (bx, by) = wall_axis(host)
        length = math.hypot(bx - ax, by - ay) or 1.0
        t = e.position.x + e.dimensions.width / 2
        p = (ax + (bx - ax) * t / length, ay + (by - ay) * t / length)
        if poly.boundary.distance(ShapelyPoint(p)) < 0.05:
            out.append((p[0], p[1], isinstance(e, Door)))
    # Open sides (no wall: a hall open to its corridor) are passages too.
    axes = [
        LineString(wall_axis(w)).buffer(0.02) for w in walls.values() if w.level_id == room.level_id
    ]
    ring = list(poly.exterior.coords)
    for (ax, ay), (bx, by) in itertools.pairwise(ring):
        edge = LineString([(ax, ay), (bx, by)])
        covered = sum(edge.intersection(a).length for a in axes)
        if edge.length - covered > 0.5:
            out.append(((ax + bx) / 2, (ay + by) / 2, True))
    return out


def _cut(
    room: Room,
    rule: SizeRule,
    openings: list[tuple[float, float, bool]],
    door: tuple[float, float],
) -> AddWall | None:
    """The wall that leaves the room `rule.keep` m² on the side of all its doors, or None."""
    poly = ShapelyPolygon(to_absolute(room.properties.boundary, room.position, room.rotation))
    x0, y0, x1, y1 = poly.bounds
    if poly.area < 0.98 * (x1 - x0) * (y1 - y0):
        return None  # rectangular rooms only
    w, d = x1 - x0, y1 - y0
    along_x = w >= d  # cut across the long side
    long_lo, long_hi, short = (x0, x1, d) if along_x else (y0, y1, w)
    if short < door[0] + 0.4:
        return None
    keep = rule.keep
    k = keep / short
    if long_hi - long_lo - k < MIN_PART:
        return None
    doors = [(x if along_x else y) for x, y, is_door in openings if is_door]
    windows = [(x if along_x else y) for x, y, is_door in openings if not is_door]
    if not doors:
        return None
    options: list[tuple[int, float]] = []
    for at, low_side in ((long_lo + k, True), (long_hi - k, False)):

        def kept(c: float, at: float = at, low_side: bool = low_side) -> bool:
            return c < at - 0.45 if low_side else c > at + 0.45

        if all(kept(c) for c in doors):
            lit = sum(1 for c in windows if kept(c))
            options.append((-lit, at))  # keep the windows with the room when possible
    if not options:
        return None
    _, at = min(options)
    at = round(at, 3)
    mid = round((y0 + y1) / 2 if along_x else (x0 + x1) / 2, 3)
    return AddWall(
        room_id=room.id,
        direction="north_south" if along_x else "east_west",
        x_m=at if along_x else mid,
        y_m=mid if along_x else at,
        new_room_type=rule.new_type,
        door_width_m=door[0],
        door_height_m=door[1],
    )


def _like_existing(el: Element, model: BuildingModel) -> Element:
    """A new wall or door takes the component type (and frame/material) of an existing
    interior one of the same size, so a typed model stays fully typed."""
    if isinstance(el, Wall):
        twin = next(
            (
                w
                for w in sorted(
                    (e for e in model.elements if isinstance(e, Wall)), key=lambda w: w.semantic_key
                )
                if w.properties.wall_kind == el.properties.wall_kind
                and abs(w.dimensions.thickness - el.dimensions.thickness) < 1e-6
            ),
            None,
        )
        return el.model_copy(update={"type_ref": twin.type_ref}) if twin else el
    if isinstance(el, Door):
        door = next(
            (
                d
                for d in sorted(
                    (e for e in model.elements if isinstance(e, Door)), key=lambda d: d.semantic_key
                )
                if d.properties.door_kind == el.properties.door_kind
                and abs(d.dimensions.width - el.dimensions.width) < 1e-6
                and abs(d.dimensions.height - el.dimensions.height) < 1e-6
            ),
            None,
        )
        if door is None:
            return el
        return el.model_copy(
            update={
                "type_ref": door.type_ref,
                "material_id": door.material_id,
                "dimensions": el.dimensions.model_copy(
                    update={"thickness": door.dimensions.thickness}
                ),
                "properties": el.properties.model_copy(
                    update={"frame_material_id": door.properties.frame_material_id}
                ),
            }
        )
    return el


def _swap_parts(model: BuildingModel, a: Room, b: Room) -> BuildingModel:
    """Rooms `a` and `b` exchange their outlines (and what opens into them); identity, type,
    name and finishes stay. Walls' `bounds` and rooms' `adjacent_to` are recomputed."""
    geometry = ("position", "rotation", "dimensions")

    def take(room: Room, other: Room) -> Room:
        update: dict[str, object] = {k: getattr(other, k) for k in geometry}
        update["properties"] = room.properties.model_copy(
            update={"boundary": other.properties.boundary}
        )
        return room.model_copy(update=update)

    swap = {a.id: b.id, b.id: a.id}
    out: list[Element] = []
    for e in model.elements:
        if e.id == a.id:
            e = take(a, b)
        elif e.id == b.id:
            e = take(b, a)
        elif isinstance(e, Door):
            rels = [
                r.model_copy(update={"target_id": swap[r.target_id]})
                if r.kind == RelationshipKind.CONNECTS and r.target_id in swap
                else r
                for r in e.relationships
            ]
            # The door in the new wall links both parts: unchanged by the swap.
            e = e.model_copy(update={"relationships": rels})
        out.append(e)
    out = refresh_level_relationships(out, a.level_id)
    return model.model_copy(update={"elements": out})


def _refurnish(model: BuildingModel, rooms: list[Room], ns: uuid.UUID) -> list[Element]:
    level = next(lv for lv in model.levels if lv.id == rooms[0].level_id)
    items: list[FurnishRoom] = []
    for room in rooms:
        poly = ShapelyPolygon(to_absolute(room.properties.boundary, room.position, room.rotation))
        x0, y0, x1, y1 = poly.bounds
        doors = []
        for x, y, is_door in _openings_of(model, room):
            if is_door:
                doors.append(Rect(x - 1.0, y - 1.0, x + 1.0, y + 1.0))
        high = sum(1 for r in doors if abs((r.y0 + r.y1) / 2 - y1) < 0.1)
        low = sum(1 for r in doors if abs((r.y0 + r.y1) / 2 - y0) < 0.1)
        items.append(
            FurnishRoom(
                key=room.semantic_key.split(":", 1)[1],
                room=room,
                rect=Rect(x0, y0, x1, y1),
                room_type=room.properties.room_type,
                doors=tuple(doors),
                door_high=high > low,
            )
        )
    return furnish_rooms(level, items, lambda key: uuid.uuid5(ns, f"rightsize:{key}"))


def right_size_rooms(
    model: BuildingModel,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    materials: Iterable[str] | None,
    id_namespace: uuid.UUID,
) -> RightSized:
    if not config.room_right_sizing:
        return RightSized(model)
    result = RightSized(model)
    findings = {(i.code, i.path) for i in check_model(model, profile)}
    rooms = sorted(
        (e for e in model.elements if isinstance(e, Room) and e.properties.room_type in RIGHT_SIZE),
        key=lambda r: r.semantic_key,
    )
    for room in rooms:
        rule = RIGHT_SIZE[room.properties.room_type]
        current = next((e for e in result.model.elements if e.id == room.id), None)
        if not isinstance(current, Room) or current.dimensions.area <= rule.cap:
            continue
        op = _cut(current, rule, _openings_of(result.model, current), config.wet_room_door)
        if op is None:
            continue
        # Furniture would block the wall: take the room's out, lay both parts out again.
        located = {
            e.id
            for e in result.model.elements
            if isinstance(e, Furniture)
            and any(
                r.kind == RelationshipKind.LOCATED_IN and r.target_id == current.id
                for r in e.relationships
            )
        }
        bare = result.model.model_copy(
            update={"elements": [e for e in result.model.elements if e.id not in located]}
        )
        try:
            split = apply_operation(bare, op)
        except OperationRejected:
            continue
        before = {e.id for e in bare.elements}
        new_rooms = [e for e in split.elements if isinstance(e, Room) and e.id not in before]
        if len(new_rooms) != 1:
            continue
        new = new_rooms[0]
        kept = next(e for e in split.elements if e.id == current.id)
        if not isinstance(kept, Room):
            continue
        if kept.dimensions.area > new.dimensions.area + 1e-6:
            # add_wall gives the larger part the room; here the room keeps the smaller part
            # (the one with its doors): swap the two parts' geometry and door links.
            split = _swap_parts(split, kept, new)
            new = next(e for e in split.elements if isinstance(e, Room) and e.id == new.id)
        taken = {e.name for e in split.elements if isinstance(e, Room)}
        name, n = rule.new_name, 2
        while name in taken:
            name, n = f"{rule.new_name} {n}", n + 1
        try:
            split = apply_operation(split, RenameRoom(room_id=new.id, name=name))
        except OperationRejected:
            continue
        # Generated keys, not editor ones (`room:edit:<n>`): named after the room they came from.
        base = current.semantic_key.split(":", 1)[1]
        rekey = {
            "room": f"room:{base}:store",
            "wall": f"wall:{base}:store",
            "door": f"door:{base}:store",
        }
        split = split.model_copy(
            update={
                "elements": [
                    _like_existing(e.model_copy(update={"semantic_key": rekey[e.type]}), bare)
                    if e.id not in before and e.type in rekey
                    else e
                    for e in split.elements
                ]
            }
        )
        parts = [e for e in split.elements if isinstance(e, Room) and e.id in (current.id, new.id)]
        candidate = split.model_copy(
            update={"elements": [*split.elements, *_refurnish(split, parts, id_namespace)]}
        )
        issues = validate_model(candidate, material_ids=materials)
        if errors(issues) or any(i.code == "ROOM_UNREACHABLE" for i in issues):
            continue
        new_findings = [
            i for i in check_model(candidate, profile) if (i.code, i.path) not in findings
        ]
        if new_findings:
            continue
        result.model = candidate
        findings = {(i.code, i.path) for i in check_model(candidate, profile)}
        result.notes.append(
            f"{current.name}: {current.dimensions.area:.0f} m² was more than it needs; "
            f"{new.dimensions.area:.1f} m² of it became {name}."
        )
    return result
