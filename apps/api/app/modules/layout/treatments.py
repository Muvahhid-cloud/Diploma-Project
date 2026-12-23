"""Room glazing, own entrances and frame finishes a specification asks for (spec 1.3.0).

Applied to the chosen, valid model after the layout (`engine.generate_layout`), only where the
spec requests them, so every other specification lays out exactly as before:

- `rooms[].glazing`: floor-to-ceiling glazing, a shopfront on the room's `faces` facade, or a
  continuous ribbon window — the room's windows on that wall are replaced by glazing as wide
  as the room allows (doors and the clearances to walls and doors are kept).
- `rooms[].own_entrance`: an entrance door from outside into the room on its `faces` facade.
- `design.frame_finish`: frame material of every door and window; black also makes railings
  and canopies matte black metal.

Every room treatment is kept only if the model stays valid and no new rules finding appears
(the guard sill, glazing ratio and clearances of the rules profile are never relaxed); a
treatment that cannot be kept is reported as a warning with the reason. Pure and
deterministic: ids are uuid5 of semantic keys in the model's id namespace.
"""

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from shapely.geometry import LineString
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.composition import opening_pattern, opening_requests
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
    Relationship,
    Roof,
    RoofDimensions,
    RoofProperties,
    Room,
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
    RelationshipKind,
    RoofType,
    RoomType,
    SlabKind,
    WallKind,
    WindowKind,
)
from app.modules.building.geometry import abutting_sides, roof_underside, to_absolute, wall_frame
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Rotation, Vec2, Vec3
from app.modules.building.specification import (
    BuildingSpecification,
    FacadeSide,
    OpeningPattern,
    RoomGlazing,
    RoomRequirement,
    WindowStyle,
)
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile

# Outward normal (plan) of each facade: the street is south (-y), left/right as seen from it.
_NORMAL: dict[FacadeSide, tuple[float, float]] = {
    FacadeSide.FRONT: (0.0, -1.0),
    FacadeSide.REAR: (0.0, 1.0),
    FacadeSide.LEFT: (-1.0, 0.0),
    FacadeSide.RIGHT: (1.0, 0.0),
}


def _r(v: float) -> float:
    return round(v, 3)


@dataclass
class Treated:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


_COMPASS: dict[str, Literal["N", "S", "E", "W"]] = {
    "north": "N",
    "south": "S",
    "east": "E",
    "west": "W",
}
_OPPOSITE: dict[str, str] = {"north": "south", "south": "north", "east": "west", "west": "east"}


def _warn(path: str, message: str) -> Issue:
    return Issue(severity="warning", code="LAYOUT_TREATMENT_SKIPPED", path=path, message=message)


class _Facades:
    """Exterior walls, rooms and openings of one model (rebuilt after every change)."""

    def __init__(self, model: BuildingModel) -> None:
        self.model = model
        self.els = list(model.elements)
        self.walls = [e for e in self.els if isinstance(e, Wall)]
        self.rooms = {e.semantic_key: e for e in self.els if isinstance(e, Room)}

    @staticmethod
    def line(w: Wall) -> tuple[tuple[float, float], tuple[float, float]]:
        q = round(w.rotation.z / (math.pi / 2))
        if abs(w.rotation.z - q * math.pi / 2) < 1e-4:
            c, s = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[q % 4]
        else:
            c, s = math.cos(w.rotation.z), math.sin(w.rotation.z)
        x, y, length = w.position.x, w.position.y, w.dimensions.length
        return (x, y), (x + c * length, y + s * length)

    def outward(self, w: Wall) -> tuple[float, float]:
        (ax, ay), (bx, by) = self.line(w)
        length = math.hypot(bx - ax, by - ay)
        return ((by - ay) / length, -(bx - ax) / length)  # right side of a CCW exterior wall

    def room_spans(self, room: Room, facade: FacadeSide | None) -> list[tuple[Wall, float, float]]:
        """(wall, start, end) offsets along each exterior wall of the room's level that bounds
        the room, on `facade` only when given."""
        poly = ShapelyPolygon(to_absolute(room.properties.boundary, room.position, room.rotation))
        out = []
        for w in self.walls:
            if w.level_id != room.level_id or w.properties.wall_kind != WallKind.EXTERIOR:
                continue
            if facade is not None:
                nx, ny = self.outward(w)
                fx, fy = _NORMAL[facade]
                if nx * fx + ny * fy < 0.9:
                    continue
            (ax, ay), (bx, by) = self.line(w)
            common = poly.boundary.intersection(LineString([(ax, ay), (bx, by)]).buffer(0.01))
            if common.is_empty or common.length < 0.5:
                continue
            length = w.dimensions.length
            ux, uy = (bx - ax) / length, (by - ay) / length
            ts = [
                (x - ax) * ux + (y - ay) * uy
                for geom in getattr(common, "geoms", [common])
                for x, y in geom.coords
            ]
            lo, hi = max(0.0, min(ts)), min(length, max(ts))
            if hi - lo >= 0.5:
                out.append((w, lo, hi))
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

    def junctions(self, wall: Wall) -> list[tuple[float, float]]:
        """Offsets along `wall` covered by the walls that meet it (their thickness)."""
        (ax, ay), (bx, by) = self.line(wall)
        length = wall.dimensions.length
        ux, uy = (bx - ax) / length, (by - ay) / length
        out = []
        for w in self.walls:
            if w.id == wall.id or w.level_id != wall.level_id:
                continue
            for px, py in self.line(w):
                across = abs((px - ax) * -uy + (py - ay) * ux)
                if across > wall.dimensions.thickness / 2 + 0.05:
                    continue
                t = (px - ax) * ux + (py - ay) * uy
                if -0.5 <= t <= length + 0.5:
                    h = w.dimensions.thickness / 2
                    out.append((t - h, t + h))
        return out


def _free(
    lo: float, hi: float, blocked: list[tuple[float, float]], gap: float, minimum: float
) -> list[tuple[float, float]]:
    """Free stretches of [lo, hi] once each blocked interval (plus `gap`) is taken out."""
    free = [(lo + gap, hi - gap)]
    for a, b in sorted(blocked):
        a, b = a - gap, b + gap
        free = [
            piece
            for x0, x1 in free
            for piece in ((x0, min(x1, a)), (max(x0, b), x1))
            if piece[1] - piece[0] > 1e-9
        ]
    return [(a, b) for a, b in free if b - a >= minimum - 1e-9]


class _Treater:
    def __init__(
        self,
        model: BuildingModel,
        spec: BuildingSpecification,
        profile: BuildingRulesProfile,
        config: LayoutConfig,
        materials: Iterable[str] | None,
        namespace: uuid.UUID,
    ) -> None:
        self.model = model
        self.spec = spec
        self.profile = profile
        self.cfg = config
        self.materials = materials
        self.ns = namespace
        self.notes: list[str] = []
        self.warnings: list[Issue] = []
        clearance = profile.openings.min_clearance_m if profile.openings else 0.0
        self.gap = max(clearance, 0.15)
        self.frame = (
            config.frame_finishes[spec.design.frame_finish]
            if spec.design.frame_finish
            else "window_frame"
        )
        self._findings = self._finding_keys(model)
        # Errors the model came with (an imported plan may have some): a change may not add any.
        self._errors = error_keys(validate_model(model, material_ids=materials))

    def _finding_keys(self, model: BuildingModel) -> set[tuple[str, str]]:
        return {(i.code, i.path) for i in check_model(model, self.profile)}

    def _accept(self, candidate: BuildingModel) -> str | None:
        """None if `candidate` adds no model error and no rules finding, else why not."""
        bad = new_errors(validate_model(candidate, material_ids=self.materials), self._errors)
        if bad:
            return bad[0].message
        new = [
            i
            for i in check_model(candidate, self.profile)
            if (i.code, i.path) not in self._findings
        ]
        if new:
            return new[0].message
        return None

    def _try(self, els: list[Element], path: str, what: str, done: str) -> None:
        candidate = self.model.model_copy(update={"elements": els})
        why = self._accept(candidate)
        if why is None:
            self.model = candidate
            self._findings = self._finding_keys(candidate)
            self.notes.append(done)
        else:
            self.warnings.append(_warn(path, f"{what} was left as designed: {why}"))

    # --- face designs (1.4.0, N4) -------------------------------------------------------------

    def faces(self) -> None:
        """Opening patterns of design.composition.faces, room by room on each facade and storey
        they cover: glass_wall = floor-to-ceiling glass across the room's whole face (upper
        floors behind a glass guard), ribbon = one continuous strip per room, solid = no windows
        where the room keeps daylight on another face, punched = as designed. Wet rooms,
        stores and the garage keep their windows under a glass wall. Each change is kept only
        if valid and rules-clean; room-specific glazing (rooms[].glazing) is applied after."""
        if not opening_requests(self.spec):
            return
        index = {lv.id: i for i, lv in enumerate(self.model.levels)}
        keys = sorted(_Facades(self.model).rooms)
        done: dict[tuple[int, str], int] = {}
        for key in keys:
            for side in FacadeSide:
                f = _Facades(self.model)
                room = f.rooms.get(key)
                if room is None or room.level_id not in index:
                    continue
                found = opening_pattern(self.spec, side, index[room.level_id])
                if found is None or found[0] == OpeningPattern.PUNCHED:
                    continue
                pattern, i = found
                kind = room.properties.room_type
                if pattern == OpeningPattern.GLASS_WALL and kind in PRIVATE_FACES:
                    continue
                if (
                    kind in (RoomType.GARAGE, RoomType.CORRIDOR)
                    and pattern != OpeningPattern.GLASS_WALL
                ):
                    continue
                spans = f.room_spans(room, side)
                if not spans:
                    continue
                path = f"/design/composition/faces/{i}/openings"
                label = pattern.value.replace("_", " ")
                what = f"The {label} of {room.name} on the {side.value} facade"
                if pattern == OpeningPattern.SOLID:
                    els = self._solid(f, room, spans)
                    if els is None:
                        continue
                else:
                    glazing = (
                        RoomGlazing.FLOOR_TO_CEILING
                        if pattern == OpeningPattern.GLASS_WALL
                        else RoomGlazing.RIBBON
                    )
                    els, added = self._place(
                        f,
                        room,
                        spans,
                        glazing,
                        list(f.els),
                        guarded=pattern == OpeningPattern.GLASS_WALL,
                    )
                    if not added:
                        continue
                before = len(self.notes)
                self._try(els, path, what, "")
                if len(self.notes) > before:
                    self.notes.pop()  # summarised below, one line per face design
                    done[(i, label)] = done.get((i, label), 0) + 1
        for (i, label), n in sorted(done.items()):
            self.notes.append(f"Face design {i + 1}: {label} on {n} room face(s).")

    def _solid(
        self, f: "_Facades", room: Room, spans: list[tuple[Wall, float, float]]
    ) -> list[Element] | None:
        """The room's windows on `spans` removed, if it keeps a window on another face."""
        on_face = {
            w.id
            for wall, lo, hi in spans
            for w in f.hosted(wall)
            if isinstance(w, Window)
            and lo - 0.05 <= w.position.x + w.dimensions.width / 2 <= hi + 0.05
        }
        if not on_face:
            return None
        others = [
            w
            for side in FacadeSide
            for wall, lo, hi in f.room_spans(room, side)
            for w in f.hosted(wall)
            if isinstance(w, Window)
            and w.id not in on_face
            and lo - 0.05 <= w.position.x + w.dimensions.width / 2 <= hi + 0.05
        ]
        if not others:
            return None  # the room's daylight: kept
        return [e for e in f.els if e.id not in on_face]

    # --- rooms --------------------------------------------------------------------------------

    def rooms(self) -> None:
        for i, req in enumerate(self.spec.rooms):
            if not req.own_entrance and req.glazing in (None, RoomGlazing.STANDARD):
                continue
            for k in range(req.count):
                key = f"room:{req.key}" if req.count == 1 else f"room:{req.key}_{k + 1}"
                room = _Facades(self.model).rooms.get(key)
                if room is None:
                    continue
                if req.glazing not in (None, RoomGlazing.STANDARD):
                    self.glaze(req, room, i)
                if req.own_entrance:
                    self.entrance(req, room, i)

    def entrance(self, req: RoomRequirement, room: Room, i: int) -> None:
        path = f"/rooms/{i}/own_entrance"
        what = f"The own entrance of {room.name}"
        if self.model.levels[0].id != room.level_id:
            self.warnings.append(_warn(path, f"{what} needs a ground-floor room"))
            return
        f = _Facades(self.model)
        spans = f.room_spans(room, req.faces)
        if not spans:
            self.warnings.append(_warn(path, f"{what}: the room has no outside wall there"))
            return
        width, height = self.cfg.entrance_door
        for wall, lo, hi in spans:
            blocked = [
                (o.position.x, o.position.x + o.dimensions.width)
                for o in f.hosted(wall)
                if isinstance(o, Door)
            ] + f.junctions(wall)
            free = _free(lo, hi, blocked, self.gap, width)
            if not free:
                continue
            a, b = free[0] if req.glazing == RoomGlazing.SHOPFRONT else free[-1]
            # At the end of the stretch, so a shopfront keeps the rest of the wall.
            start = a if req.glazing == RoomGlazing.SHOPFRONT else b - width
            # Windows in its way are trimmed to the free wall beside it (dropped if too narrow).
            hosted = {e.id for e in f.hosted(wall)}
            d0, d1 = start - self.gap, start + width + self.gap
            els: list[Element] = []
            for e in f.els:
                if isinstance(e, Window) and e.id in hosted:
                    w0, w1 = e.position.x, e.position.x + e.dimensions.width
                    if w0 < d1 and w1 > d0:
                        left, right = (w0, min(w1, d0)), (max(w0, d1), w1)
                        a0, a1 = max((left, right), key=lambda seg: seg[1] - seg[0])
                        if a1 - a0 < self.profile.windows.min_width_m:
                            continue
                        e = e.model_copy(
                            update={
                                "position": e.position.model_copy(update={"x": _r(a0)}),
                                "dimensions": e.dimensions.model_copy(
                                    update={"width": _r(a1 - a0)}
                                ),
                                "properties": e.properties.model_copy(
                                    update={
                                        "mullions": max(
                                            0, math.ceil((a1 - a0) / self.cfg.glazing_pane) - 1
                                        )
                                    }
                                ),
                            }
                        )
                els.append(e)
            key = f"door:{req.key}:entrance"
            door = Door(
                id=uuid.uuid5(self.ns, key),
                name=f"{room.name} entrance",
                layer=Layer.ARCHITECTURE,
                level_id=wall.level_id,
                position=Vec3(x=_r(start), y=0, z=0),
                rotation=Rotation(),
                material_id="wood",
                relationships=[
                    Relationship(kind=RelationshipKind.HOSTED_BY, target_id=wall.id),
                    Relationship(kind=RelationshipKind.CONNECTS, target_id=room.id),
                ],
                origin=Origin.GENERATED,
                semantic_key=key,
                dimensions=DoorDimensions(
                    width=width,
                    height=_r(min(height, wall.dimensions.height - 0.1)),
                    thickness=0.06,
                ),
                properties=DoorProperties(
                    door_kind=DoorKind.ENTRANCE, swing=DoorSwing.LEFT, frame_material_id=self.frame
                ),
            )
            self._try([*els, door], path, what, f"{room.name}: its own entrance from outside.")
            return
        self.warnings.append(_warn(path, f"{what}: no free stretch of wall wide enough"))

    def glaze(self, req: RoomRequirement, room: Room, i: int) -> None:
        path = f"/rooms/{i}/glazing"
        kind = req.glazing
        if kind is None:
            return
        what = f"The {kind.value.replace('_', '-')} glazing of {room.name}"
        f = _Facades(self.model)
        facade = req.faces if kind == RoomGlazing.SHOPFRONT else None
        spans = f.room_spans(room, facade)
        if not spans:
            self.warnings.append(_warn(path, f"{what}: the room has no outside wall there"))
            return
        els, added = self._place(f, room, spans, kind, list(f.els), guarded=False, facade=facade)
        if not added:
            self.warnings.append(_warn(path, f"{what}: no outside wall of the room can take it"))
            return
        label = {
            RoomGlazing.FLOOR_TO_CEILING: "floor-to-ceiling glazing",
            RoomGlazing.SHOPFRONT: "a glass shopfront",
            RoomGlazing.RIBBON: "a continuous ribbon window",
        }[kind]
        self._try(els, path, what, f"{room.name}: {label}.")

    def _place(
        self,
        f: "_Facades",
        room: Room,
        spans: list[tuple[Wall, float, float]],
        kind: RoomGlazing,
        els: list[Element],
        *,
        guarded: bool,
        facade: FacadeSide | None = None,
    ) -> tuple[list[Element], int]:
        """Replace the room's windows on `spans` with `kind` glazing. `guarded` (1.4.0 glass
        walls): upper-floor glazing goes down to the floor behind a glass guard instead of
        rising to the guard sill. Returns the new element list and the windows placed."""
        upper = self.model.levels[0].id != room.level_id
        guard = self.profile.windows.guard_required_below_sill_m
        added = 0
        for wall, lo, hi in spans:
            hosted = f.hosted(wall)
            mine = [
                w
                for w in hosted
                if isinstance(w, Window)
                and lo - 0.05 <= w.position.x + w.dimensions.width / 2 <= hi + 0.05
            ]
            if kind == RoomGlazing.SHOPFRONT and not mine and facade is None:
                continue
            gone = {w.id for w in mine}
            els = [e for e in els if e.id not in gone]
            blocked = (
                [
                    (o.position.x, o.position.x + o.dimensions.width)
                    for o in hosted
                    if o.id not in gone
                ]
                + [
                    (o.position.x, o.position.x + o.dimensions.width)
                    for o in els
                    if isinstance(o, Door)
                    and o not in hosted
                    and any(
                        r.kind == RelationshipKind.HOSTED_BY and r.target_id == wall.id
                        for r in o.relationships
                    )
                ]
                + f.junctions(wall)
            )
            wall_h = wall.dimensions.height
            if kind == RoomGlazing.RIBBON:
                sill = max(self.cfg.ribbon_sill, guard if upper else 0.0)
                height = min(self.cfg.ribbon_height, wall_h - sill - self.cfg.glazing_head_margin)
            else:
                sill = guard if upper and not guarded else 0.0
                height = wall_h - sill - self.cfg.glazing_head_margin
            if height < self.profile.windows.min_height_m:
                continue
            for n, (a, b) in enumerate(
                _free(lo, hi, blocked, self.gap, self.profile.windows.min_width_m)
            ):
                pieces = max(1, math.ceil((b - a) / self.cfg.glazing_max_width))
                step = (b - a) / pieces
                for p in range(pieces):
                    x0 = a + p * step + (self.gap / 2 if p else 0.0)
                    x1 = a + (p + 1) * step - (self.gap / 2 if p < pieces - 1 else 0.0)
                    width = _r(x1 - x0)
                    key = f"window:{room.semantic_key}:{kind.value}:{wall.semantic_key}:{n}:{p}"
                    els.append(
                        Window(
                            id=uuid.uuid5(self.ns, key),
                            name=f"{room.name} {kind.value.replace('_', ' ')}",
                            layer=Layer.ARCHITECTURE,
                            level_id=wall.level_id,
                            position=Vec3(x=_r(x0), y=0, z=_r(sill)),
                            rotation=Rotation(),
                            material_id="glass",
                            relationships=[
                                Relationship(kind=RelationshipKind.HOSTED_BY, target_id=wall.id)
                            ],
                            origin=Origin.GENERATED,
                            semantic_key=key,
                            dimensions=WindowDimensions(width=width, height=_r(height)),
                            properties=WindowProperties(
                                window_kind=WindowKind.PANORAMIC
                                if kind != RoomGlazing.RIBBON
                                else WindowKind.CASEMENT,
                                frame_material_id=self.frame,
                                mullions=max(0, math.ceil(width / self.cfg.glazing_pane) - 1),
                                size_class=WindowStyle.PANORAMIC
                                if kind != RoomGlazing.RIBBON
                                else None,
                                guard="glass" if upper and guarded and sill < guard else None,
                            ),
                        )
                    )
                    added += 1
        return els, added

    # --- porch and fireplaces ------------------------------------------------------------------

    def porch(self) -> None:
        """A covered porch over the main entrance (features.porch): a floor, two posts and a
        roof meeting the house wall, below the upper storey; the entrance canopy there gives
        way. The roof is flat, a gable (ridge running from the wall, gable end facing out) or a
        lean-to shed rising toward the wall (1.5.0); a pitched roof stays below the windows and
        the roof above it on that wall (its pitch is lowered to fit, or it is built flat and
        reported). Kept only if valid and rules-clean."""
        req = self.spec.features.porch
        if req is None:
            return
        path = "/features/porch"
        f = _Facades(self.model)
        doors = sorted(
            (
                e
                for e in f.els
                if isinstance(e, Door)
                and e.properties.door_kind == DoorKind.ENTRANCE
                and e.level_id == self.model.levels[0].id
            ),
            key=lambda d: (d.semantic_key != "door:front", d.semantic_key),
        )
        wall = None
        door = None
        for d in doors:
            host = next(
                (
                    w
                    for w in f.walls
                    for r in d.relationships
                    if r.kind == RelationshipKind.HOSTED_BY and r.target_id == w.id
                ),
                None,
            )
            if host is not None and host.properties.wall_kind == WallKind.EXTERIOR:
                wall, door = host, d
                break
        if wall is None or door is None:
            self.warnings.append(_warn(path, "The porch needs an entrance door on an outside wall"))
            return
        (ax, ay), (bx, by) = f.line(wall)
        length = wall.dimensions.length
        ux, uy = (bx - ax) / length, (by - ay) / length
        nx, ny = f.outward(wall)
        h = wall.dimensions.thickness / 2
        centre = door.position.x + door.dimensions.width / 2
        width = req.width_m or door.dimensions.width + 2.4
        lo = max(-h, centre - width / 2)
        hi = min(length + h, centre + width / 2)
        depth = req.depth_m
        over = 0.25
        post = {"metal": 0.18, "timber": 0.16, "stone": 0.35}[req.posts]

        def at(t: float, d: float) -> tuple[float, float]:
            return (_r(ax + ux * t + nx * (h + d)), _r(ay + uy * t + ny * (h + d)))

        # The porch stays clear of other ground slabs beside it (a front wing brought forward
        # next to the door, a terrace): it narrows toward the door, never below the door + 0.3.
        middle = door.position.x + door.dimensions.width / 2
        for other in f.els:
            if not isinstance(other, Slab) or other.level_id != self.model.levels[0].id:
                continue
            if other.properties.slab_kind != SlabKind.GROUND or other.semantic_key == "slab:porch":
                continue
            body = ShapelyPolygon(
                to_absolute(other.properties.outline, other.position, other.rotation)
            )
            clash = ShapelyPolygon([at(lo, 0.01), at(hi, 0.01), at(hi, depth), at(lo, depth)])
            hit = body.intersection(clash)
            if hit.area <= 1e-4:
                continue
            hx0, hy0, hx1, hy1 = hit.bounds
            ts = [(x - ax) * ux + (y - ay) * uy for x in (hx0, hx1) for y in (hy0, hy1)]
            if min(ts) >= middle:
                hi = min(hi, min(ts))
            elif max(ts) <= middle:
                lo = max(lo, max(ts))
        if (
            hi - lo < door.dimensions.width + 0.3 - 1e-6
            or hi < door.position.x + door.dimensions.width
            or lo > door.position.x
        ):
            self.warnings.append(
                _warn(path, "The porch was left out: a part of the house stands beside the door")
            )
            return

        outline = [at(lo, 0), at(hi, 0), at(hi, depth), at(lo, depth)]
        if ShapelyPolygon(outline).exterior.is_ccw is False:
            outline.reverse()
        ox, oy = min(x for x, _ in outline), min(y for _, y in outline)
        rel = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in outline]
        level = self.model.levels[0]
        thickness = 0.2
        under = min(door.dimensions.height + 0.4, wall.dimensions.height - 0.1)
        # The roof (1.5.0): z = top of the covering at the eaves; the posts end where the
        # underside passes over their outer face, `over` in from the eaves edge.
        roof_type = RoofType(req.roof)
        pitch = 0.0
        ridge: Literal["x", "y"] = "x"
        high: Literal["N", "S", "E", "W"] | None = None
        along: Literal["x", "y"] = "x" if abs(ux) > 0.5 else "y"
        z = under + thickness
        if roof_type != RoofType.FLAT:
            gable = roof_type == RoofType.GABLE
            pitch = req.pitch_deg or (self.cfg.roof_pitch_deg if gable else self.cfg.shed_pitch_deg)
            run = (hi - lo) / 2 if gable else depth  # eaves edge to the ridge / the high edge
            limit = self._ceiling_over(wall, lo, hi) - 0.05
            tan = math.tan(math.radians(pitch))
            if under + thickness + tan * (run - over) > limit:
                fitted = (limit - under - thickness) / (run - over)
                if fitted < math.tan(math.radians(10.0)):
                    self.warnings.append(
                        _warn(
                            path,
                            f"The porch's {roof_type.value} roof would reach the windows or the "
                            "roof above the entrance; it was built flat",
                        )
                    )
                    roof_type, pitch = RoofType.FLAT, 0.0
                else:
                    pitch = math.floor(math.degrees(math.atan(fitted)) * 10) / 10
                    tan = math.tan(math.radians(pitch))
                    self.notes.append(
                        f"The porch roof's pitch was lowered to {pitch:g}° to stay below the "
                        "windows and the roof above the entrance."
                    )
            if roof_type != RoofType.FLAT:
                z = under + thickness - tan * over
                if gable:
                    ridge = "y" if along == "x" else "x"
                else:
                    ridge = along
                    # The lean-to rises toward the wall, which lies against the outward normal.
                    high = ("N" if ny < 0 else "S") if abs(ny) > 0.5 else ("E" if nx < 0 else "W")
        if roof_type == RoofType.FLAT:
            covering = "roof_membrane"
        elif req.covering is not None:
            covering = self.cfg.roof_coverings[req.covering]
        elif self.spec.style.roof.covering is not None:
            covering = self.cfg.roof_coverings[self.spec.style.roof.covering]
        else:
            covering = self.cfg.roof_materials[roof_type]
        posts = {"metal": "roof_trim", "timber": "wood", "stone": "cladding_stone"}
        roof_id = uuid.uuid5(self.ns, "roof:porch")
        metal = (
            self.cfg.metal_finishes.get(self.spec.design.frame_finish)
            if self.spec.design.frame_finish
            else None
        )
        posts["metal"] = metal or "roof_trim"
        els = [
            e
            for e in f.els
            if not (
                isinstance(e, Slab)
                and e.properties.slab_kind == SlabKind.CANOPY
                and ShapelyPolygon(
                    to_absolute(e.properties.outline, e.position, e.rotation)
                ).intersects(ShapelyPolygon(outline).buffer(0.3))
            )
        ]
        for i, t in enumerate((lo + over + post / 2, hi - over - post / 2)):
            x, y = at(t, depth - over - post / 2)
            key = f"column:porch:{i + 1}"
            els.append(
                Column(
                    id=uuid.uuid5(self.ns, key),
                    name=f"Porch post {i + 1}",
                    layer=Layer.STRUCTURE,
                    level_id=level.id,
                    position=Vec3(x=x, y=y, z=0),
                    rotation=Rotation(),
                    material_id=posts[req.posts],
                    relationships=[Relationship(kind=RelationshipKind.SUPPORTS, target_id=roof_id)],
                    origin=Origin.GENERATED,
                    semantic_key=key,
                    dimensions=ColumnDimensions(width=post, depth=post, height=_r(under)),
                    properties=ColumnProperties(shape="square"),
                )
            )
        els.append(
            Roof(
                id=roof_id,
                name="Porch roof",
                layer=Layer.ARCHITECTURE,
                level_id=level.id,
                position=Vec3(x=_r(ox), y=_r(oy), z=_r(z)),
                rotation=Rotation(),
                material_id=covering,
                relationships=[],
                origin=Origin.GENERATED,
                semantic_key="roof:porch",
                dimensions=RoofDimensions(thickness=thickness, overhang=over),
                properties=RoofProperties(
                    roof_type=roof_type,
                    outline=rel,
                    pitch_deg=float(pitch),
                    ridge_axis=ridge,
                    parapet_height=0.0,
                    high_side=high,
                ),
            )
        )
        els.append(
            Slab(
                id=uuid.uuid5(self.ns, "slab:porch"),
                name="Porch",
                layer=Layer.STRUCTURE,
                level_id=level.id,
                position=Vec3(x=_r(ox), y=_r(oy), z=0),
                rotation=Rotation(),
                material_id="stone_tile",
                relationships=[],
                origin=Origin.GENERATED,
                semantic_key="slab:porch",
                dimensions=SlabDimensions(thickness=0.15, area=_r((hi - lo) * depth)),
                properties=SlabProperties(slab_kind=SlabKind.GROUND, outline=rel, holes=[]),
            )
        )
        self._try(
            els,
            path,
            "The covered porch",
            f"A covered porch {hi - lo:.1f} x {depth:.1f} m over the entrance"
            + ("." if roof_type == RoofType.FLAT else f", {roof_type.value} roof {pitch:g}°."),
        )

    def _ceiling_over(self, wall: Wall, lo: float, hi: float) -> float:
        """Height above the ground storey's floor that a roof against `wall` between `lo` and
        `hi` (along it) may reach: below the sills of the openings above on the same facade
        line and below every other roof's underside just outside the wall there."""
        f = _Facades(self.model)
        (ax, ay), (bx, by) = f.line(wall)
        length = wall.dimensions.length
        ux, uy = (bx - ax) / length, (by - ay) / length
        nx, ny = f.outward(wall)
        h = wall.dimensions.thickness / 2
        base = self.model.levels[0].elevation
        levels = {lv.id: lv.elevation for lv in self.model.levels}

        def elevation_of(level: uuid.UUID | None) -> float:
            return levels.get(level, base) if level is not None else base

        limit = math.inf
        own = elevation_of(wall.level_id)
        for w in f.walls:
            # Only the storeys above count (the windows below are under the roof).
            if elevation_of(w.level_id) <= own or w.properties.wall_kind != WallKind.EXTERIOR:
                continue
            if f.outward(w) != (nx, ny):
                continue
            (cx, cy), _ = f.line(w)
            if abs((cx - ax) * nx + (cy - ay) * ny) > 0.01:  # another facade line
                continue
            start = (cx - ax) * ux + (cy - ay) * uy
            for o in f.els:
                if not isinstance(o, Window | Door) or not any(
                    r.kind == RelationshipKind.HOSTED_BY and r.target_id == w.id
                    for r in o.relationships
                ):
                    continue
                # Walls with the same outward normal run the same way along the facade line.
                a = start + o.position.x
                if a < hi and a + o.dimensions.width > lo:
                    limit = min(limit, elevation_of(w.level_id) + o.position.z - base)
        for r in f.els:
            if not isinstance(r, Roof) or r.semantic_key == "roof:porch":
                continue
            outline = ShapelyPolygon(to_absolute(r.properties.outline, r.position, r.rotation))
            for t in (lo, (lo + hi) / 2, hi):
                p = (ax + ux * t + nx * (h + 0.01), ay + uy * t + ny * (h + 0.01))
                if outline.contains(ShapelyPoint(p)):
                    limit = min(limit, elevation_of(r.level_id) + roof_underside(r, p) - base)
        return limit

    def covered_balconies(self) -> None:
        """A roof on posts over a balcony (features.balconies[].covered, 1.5.0): posts stand on
        the ground at the balcony's outer corners, the roof (flat, or a lean-to rising toward
        the house) meets the house wall without overhang and overhangs the other sides. Only on
        the top storey (below it, the storey above would be in the way); the roof stays below
        the main roof's eaves with headroom over the balcony floor. Each kept only if valid
        and rules-clean."""
        levels = self.model.levels
        for i, balcony in enumerate(self.spec.features.balconies):
            cover = balcony.covered
            if cover is None:
                continue
            path = f"/features/balconies/{i}/covered"
            what = f"The roof over balcony {i + 1}"
            f = _Facades(self.model)
            slab = next(
                (e for e in f.els if isinstance(e, Slab) and e.semantic_key == f"slab:balcony_{i}"),
                None,
            )
            if slab is None:
                self.warnings.append(_warn(path, f"{what} was not built: the balcony was not"))
                continue
            index = next((k for k, lv in enumerate(levels) if lv.id == slab.level_id), None)
            if index is None or index != len(levels) - 1 or index == 0:
                self.warnings.append(
                    _warn(path, f"{what} was not built: only a top-storey balcony can be roofed")
                )
                continue
            pts = to_absolute(slab.properties.outline, slab.position, slab.rotation)
            bx0, by0 = min(x for x, _ in pts), min(y for _, y in pts)
            bx1, by1 = max(x for x, _ in pts), max(y for _, y in pts)
            hosts = [
                w
                for w in f.walls
                if w.level_id == slab.level_id and w.properties.wall_kind == WallKind.EXTERIOR
            ]
            sides = abutting_sides(
                (bx0, by0, bx1, by1),
                [ShapelyPolygon(wall_frame(w).footprint()) for w in hosts],
            )
            if len(sides) != 1:
                self.warnings.append(
                    _warn(path, f"{what} was not built: the balcony is not against one wall")
                )
                continue
            side = next(iter(sides))
            wall = next(
                (
                    w
                    for w in hosts
                    if ShapelyPolygon(wall_frame(w).footprint()).distance(
                        ShapelyPolygon(pts).exterior
                    )
                    < 0.01
                    and (abs(f.outward(w)[0]) > 0.5) == (side in ("west", "east"))
                ),
                None,
            )
            if wall is None:
                self.warnings.append(_warn(path, f"{what} was not built: no wall behind it"))
                continue
            over, t = 0.2, 0.15
            post = {"metal": 0.14, "timber": 0.16, "stone": 0.3}[cover.posts]
            floor = levels[index].elevation
            base = levels[0].elevation
            (ax, ay), _ = f.line(wall)
            length = wall.dimensions.length
            (_, _), (ex, ey) = f.line(wall)
            ux, uy = (ex - ax) / length, (ey - ay) / length
            along = [(x - ax) * ux + (y - ay) * uy for x, y in pts]
            # Highest top the roof may have at the wall: below the roof above (absolute).
            ceiling = base + self._ceiling_over(wall, min(along), max(along)) - 0.05
            top = min(floor + 2.55 + t, ceiling)
            depth = (by1 - by0) if side in ("north", "south") else (bx1 - bx0)
            run = depth + over  # from the wall face to the outer eaves edge
            roof_type = RoofType(cover.roof)
            pitch = 0.0
            high: Literal["N", "S", "E", "W"] | None = None
            if roof_type == RoofType.SHED:
                pitch = cover.pitch_deg or self.cfg.shed_pitch_deg
                high = _COMPASS[side]
            tan = math.tan(math.radians(pitch))
            eave = top - tan * run  # top of the covering at the outer eaves (absolute)
            post_top = eave - t + tan * over  # the underside above the posts' outer face
            if post_top - floor < 2.1:
                self.warnings.append(
                    _warn(
                        path,
                        f"{what} was not built: under the main roof's eaves there is no "
                        "headroom over the balcony",
                    )
                )
                continue
            outline = [
                (bx0 - (0 if side == "west" else over), by0 - (0 if side == "south" else over)),
                (bx1 + (0 if side == "east" else over), by0 - (0 if side == "south" else over)),
                (bx1 + (0 if side == "east" else over), by1 + (0 if side == "north" else over)),
                (bx0 - (0 if side == "west" else over), by1 + (0 if side == "north" else over)),
            ]
            ox, oy = min(x for x, _ in outline), min(y for _, y in outline)
            roof_id = uuid.uuid5(self.ns, f"roof:balcony_{i}")
            if roof_type == RoofType.FLAT:
                covering = "roof_membrane"
            elif cover.covering is not None:
                covering = self.cfg.roof_coverings[cover.covering]
            elif self.spec.style.roof.covering is not None:
                covering = self.cfg.roof_coverings[self.spec.style.roof.covering]
            else:
                covering = self.cfg.roof_materials[roof_type]
            metal = (
                self.cfg.metal_finishes.get(self.spec.design.frame_finish)
                if self.spec.design.frame_finish
                else None
            )
            material = {"metal": metal or "roof_trim", "timber": "wood", "stone": "cladding_stone"}
            # Posts at the outer corners, their outer faces flush with the balcony's edges.
            corners = {
                "north": [(bx0, by1, 1, -1), (bx1, by1, -1, -1)],
                "south": [(bx0, by0, 1, 1), (bx1, by0, -1, 1)],
                "east": [(bx1, by0, -1, 1), (bx1, by1, -1, -1)],
                "west": [(bx0, by0, 1, 1), (bx0, by1, 1, -1)],
            }[_OPPOSITE[side]]
            els = list(f.els)
            for k, (cx, cy, sx, sy) in enumerate(corners):
                key = f"column:balcony_{i}:{k + 1}"
                els.append(
                    Column(
                        id=uuid.uuid5(self.ns, key),
                        name=f"Balcony post {k + 1}",
                        layer=Layer.STRUCTURE,
                        level_id=levels[0].id,
                        position=Vec3(x=_r(cx + sx * post / 2), y=_r(cy + sy * post / 2), z=0),
                        rotation=Rotation(),
                        material_id=material[cover.posts],
                        relationships=[
                            Relationship(kind=RelationshipKind.SUPPORTS, target_id=roof_id)
                        ],
                        origin=Origin.GENERATED,
                        semantic_key=key,
                        dimensions=ColumnDimensions(
                            width=post, depth=post, height=_r(post_top - base)
                        ),
                        properties=ColumnProperties(shape="square"),
                    )
                )
            els.append(
                Roof(
                    id=roof_id,
                    name=f"Balcony roof {i + 1}",
                    layer=Layer.ARCHITECTURE,
                    level_id=slab.level_id,
                    position=Vec3(x=_r(ox), y=_r(oy), z=_r(eave - floor)),
                    rotation=Rotation(),
                    material_id=covering,
                    relationships=[],
                    origin=Origin.GENERATED,
                    semantic_key=f"roof:balcony_{i}",
                    dimensions=RoofDimensions(thickness=t, overhang=over),
                    properties=RoofProperties(
                        roof_type=roof_type,
                        outline=[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in outline],
                        pitch_deg=float(pitch),
                        ridge_axis="x" if side in ("north", "south") else "y",
                        parapet_height=0.0,
                        high_side=high,
                    ),
                )
            )
            self._try(
                els,
                path,
                what,
                f"Balcony {i + 1} is covered by a {roof_type.value} roof on {cover.posts} posts.",
            )

    def fireplaces(self) -> None:
        roofs = [e for e in self.model.elements if isinstance(e, Roof)]
        if not roofs:
            return
        top_level = self.model.levels[-1]
        ridge = 0.0
        for r in roofs:
            if r.level_id != top_level.id:
                continue
            pts = to_absolute(r.properties.outline, r.position, r.rotation)
            w = max(x for x, _ in pts) - min(x for x, _ in pts)
            d = max(y for _, y in pts) - min(y for _, y in pts)
            rise = min(w, d) / 2 * math.tan(math.radians(r.properties.pitch_deg))
            if r.properties.roof_type == RoofType.SHED:
                rise = max(w, d) * math.tan(math.radians(r.properties.pitch_deg))
            ridge = max(
                ridge, top_level.elevation + r.position.z + rise + r.properties.parapet_height
            )
        for i, req in enumerate(self.spec.rooms):
            if not req.fireplace:
                continue
            key = f"room:{req.key}" if req.count == 1 else f"room:{req.key}_1"
            f = _Facades(self.model)
            room = f.rooms.get(key)
            path = f"/rooms/{i}/fireplace"
            if room is None:
                continue
            spans = []
            for side in (FacadeSide.LEFT, FacadeSide.RIGHT, FacadeSide.REAR, FacadeSide.FRONT):
                spans += f.room_spans(room, side)
            if not spans:
                self.warnings.append(_warn(path, f"The fireplace of {room.name}: no outside wall"))
                continue
            wall, lo, hi = spans[0]
            (ax, ay), (bx, by) = f.line(wall)
            length = wall.dimensions.length
            ux, uy = (bx - ax) / length, (by - ay) / length
            nx, ny = f.outward(wall)
            t = (lo + hi) / 2
            depth = 0.6
            out = wall.dimensions.thickness / 2 + depth / 2
            level = next(lv for lv in self.model.levels if lv.id == room.level_id)
            ckey = f"chimney:{req.key}"
            chimney = Chimney(
                id=uuid.uuid5(self.ns, ckey),
                name=f"Chimney ({room.name})",
                layer=Layer.ARCHITECTURE,
                level_id=room.level_id,
                position=Vec3(x=_r(ax + ux * t + nx * out), y=_r(ay + uy * t + ny * out), z=0),
                rotation=Rotation(z=wall.rotation.z),
                material_id=wall.properties.finish_right_id or wall.material_id or "brick",
                relationships=[],
                origin=Origin.GENERATED,
                semantic_key=ckey,
                dimensions=ChimneyDimensions(
                    width=1.0,
                    depth=depth,
                    height=_r(max(ridge - level.elevation, wall.dimensions.height) + 0.6),
                ),
                properties=ChimneyProperties(finish_color=wall.properties.finish_right_color),
            )
            self._try(
                [*f.els, chimney],
                path,
                f"The fireplace of {room.name}",
                f"{room.name}: a fireplace with its chimney on the outside wall.",
            )

    # --- finishes -----------------------------------------------------------------------------

    def finishes(self) -> None:
        finish = self.spec.design.frame_finish
        if finish is None:
            return
        metal = self.cfg.metal_finishes.get(finish)
        out: list[Element] = []
        for e in self.model.elements:
            if isinstance(e, Door | Window):
                e = e.model_copy(
                    update={
                        "properties": e.properties.model_copy(
                            update={"frame_material_id": self.frame}
                        )
                    }
                )
            elif metal and (
                isinstance(e, Railing)
                or (isinstance(e, Slab) and e.properties.slab_kind == SlabKind.CANOPY)
            ):
                e = e.model_copy(update={"material_id": metal})
            out.append(e)
        self._try(
            out,
            "/design/frame_finish",
            "The frame finish",
            f"Frames{' and metalwork' if metal else ''} in {finish.value}.",
        )


# Rooms whose windows a glass wall leaves alone (privacy, nothing to show).
PRIVATE_FACES = frozenset(
    {
        RoomType.BATHROOM,
        RoomType.EN_SUITE,
        RoomType.WC,
        RoomType.STORAGE,
        RoomType.WALK_IN_CLOSET,
        RoomType.LAUNDRY,
        RoomType.UTILITY,
        RoomType.PLANT_ROOM,
        RoomType.GARAGE,
    }
)


def apply_treatments(
    model: BuildingModel,
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    materials: Iterable[str] | None,
    id_namespace: uuid.UUID,
) -> Treated:
    wanted = (
        spec.design.frame_finish is not None
        or bool(opening_requests(spec))
        or spec.features.porch is not None
        or any(b.covered is not None for b in spec.features.balconies)
        or any(
            r.own_entrance or r.fireplace or r.glazing not in (None, RoomGlazing.STANDARD)
            for r in spec.rooms
        )
    )
    if not wanted:
        return Treated(model)
    t = _Treater(model, spec, profile, config, materials, id_namespace)
    t.faces()
    t.rooms()
    t.porch()
    t.covered_balconies()
    t.fireplaces()
    t.finishes()
    return Treated(t.model, t.notes, t.warnings)
