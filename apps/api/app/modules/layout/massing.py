"""Two offset volumes: a cantilevered upper storey and a set-back upper storey (spec 1.3.0,
design.massing, docs/3d-engine.md §16.18).

The layout engine plans every storey on one rectangle. A modern house of "two offset volumes,
the upper floor cantilevered over the lower one" differs from that rectangle on one facade per
storey: the ground storey's facade sits further in under the projecting upper storey
(`cantilever`), or the upper storey's facade sits further in over the projecting ground storey
(`upper_setback`). This module moves that one facade of that one storey inward by the asked
depth, on the chosen, valid model:

- the facade walls move; the walls meeting them shorten (their openings keep their place in
  the room); rooms touching the facade get shallower (areas recomputed);
- outdoor parts hung on that facade (terrace, balcony, canopy, their railings and furniture)
  move with it; the ground slab follows a ground-storey set-back; the main roof follows an
  upper-storey set-back; the floor slab above a cantilever stays (it is the overhang);
- the furniture of the rooms that changed is laid out again with the same templates.

A partition, a stair or a room lying in the strip that would disappear refuses the move. The
result is kept only if it is valid and adds no rules finding (room minimums are never
relaxed); otherwise the model is unchanged and `LAYOUT_MASSING_SKIPPED` says why. Pure.
"""

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from shapely.geometry import LineString, box
from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import (
    Door,
    Element,
    Furniture,
    Railing,
    Roof,
    Room,
    Slab,
    Stair,
    Wall,
    Window,
)
from app.modules.building.enums import RelationshipKind, SlabKind, Zone
from app.modules.building.geometry import stair_region, to_absolute
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Vec2
from app.modules.building.specification import (
    BuildingSpecification,
    FacadeOffset,
    FacadeSide,
    MassingIntent,
)
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.layout.furnish import FurnishRoom, furnish_rooms
from app.modules.layout.plan import Rect
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile

TOL = 1e-3
MIN_WALL = 0.3

# (axis, which end of the footprint, inward sign) of each facade; the street is south (-y).
_FACADE: dict[FacadeSide, tuple[int, str, float]] = {
    FacadeSide.FRONT: (1, "min", 1.0),
    FacadeSide.REAR: (1, "max", -1.0),
    FacadeSide.LEFT: (0, "min", 1.0),
    FacadeSide.RIGHT: (0, "max", -1.0),
}

Pt = tuple[float, float]


class _RefusedError(Exception):
    pass


def _r(v: float) -> float:
    return round(v, 3)


@dataclass
class Massed:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


def _line(w: Wall) -> tuple[Pt, Pt]:
    q = round(w.rotation.z / (math.pi / 2))
    if abs(w.rotation.z - q * math.pi / 2) < 1e-4:
        c, s = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[q % 4]
    else:
        c, s = math.cos(w.rotation.z), math.sin(w.rotation.z)
    x, y, length = w.position.x, w.position.y, w.dimensions.length
    return (x, y), (x + c * length, y + s * length)


class _Recess:
    """Move the facade `side` of storey `level` inward by `d` (raises _RefusedError)."""

    def __init__(
        self,
        model: BuildingModel,
        level: int,
        side: FacadeSide,
        d: float,
        ids: uuid.UUID,
        config: LayoutConfig,
    ) -> None:
        self.model = model
        self.lv = model.levels[level]
        self.level = level
        self.d = d
        self.ns = ids
        self.cfg = config
        self.axis, end, self.sign = _FACADE[side]
        ext = [
            e
            for e in model.elements
            if isinstance(e, Wall)
            and e.level_id == self.lv.id
            and e.properties.wall_kind == "exterior"
        ]
        if not ext:
            raise _RefusedError("the storey has no outside walls")
        coords = [p[self.axis] for w in ext for p in _line(w)]
        self.line = min(coords) if end == "min" else max(coords)
        self.half = max(w.dimensions.thickness for w in ext) / 2
        self.changed_rooms: set[uuid.UUID] = set()
        self.carried: set[uuid.UUID] = set()
        self.carry = 0.0
        self.carried_spans: list[ShapelyPolygon] = []

    def s(self, p: Pt) -> float:
        """Signed distance of `p` from the facade line, positive inward."""
        return self.sign * (p[self.axis] - self.line)

    def shift(self, p: Pt, amount: float | None = None) -> Pt:
        q = list(p)
        q[self.axis] += self.sign * (self.d if amount is None else amount)
        return (_r(q[0]), _r(q[1]))

    def outside(self, pts: Iterable[Pt]) -> bool:
        return all(self.s(p) <= -self.half + TOL for p in pts)

    def run(self) -> list[Element]:
        els = list(self.model.elements)
        by_id = {e.id: e for e in els}
        hosted: dict[uuid.UUID, list[Door | Window]] = {}
        for e in els:
            if isinstance(e, Door | Window):
                for r in e.relationships:
                    if r.kind == RelationshipKind.HOSTED_BY:
                        hosted.setdefault(r.target_id, []).append(e)
        out: dict[uuid.UUID, Element | None] = {}
        # Outdoor rooms hung on another facade (a balcony on the garden side) that reach into
        # the strip move inward with the shorter facade, with their slab and railings.
        self.carried = set()
        self.carry = 0.0
        carried_polys = []
        for e in els:
            if (
                isinstance(e, Room)
                and e.level_id == self.lv.id
                and e.properties.zone == Zone.EXTERIOR
                and self.d > 0
            ):
                pts = to_absolute(e.properties.boundary, e.position, e.rotation)
                if any(self.s(p) > TOL for p in pts) and any(
                    TOL < self.s(p) < self.d + MIN_WALL for p in pts
                ):
                    self.carried.add(e.id)
                    carried_polys.append(ShapelyPolygon(pts))
                    # Only as far as needed: its near edge clears the new corner by a wall.
                    near = min(self.s(p) for p in pts if self.s(p) > TOL)
                    self.carry = max(self.carry, _r(self.d + 2 * self.half - near))
        for e in els:
            if e.level_id != self.lv.id or not carried_polys:
                continue
            if isinstance(e, Slab) and e.properties.slab_kind in (
                SlabKind.BALCONY,
                SlabKind.GROUND,
            ):
                poly = ShapelyPolygon(to_absolute(e.properties.outline, e.position, e.rotation))
                if any(poly.intersection(c).area > 0.5 for c in carried_polys):
                    self.carried.add(e.id)
            elif isinstance(e, Railing) and any(
                r.kind == RelationshipKind.LOCATED_IN and r.target_id in self.carried
                for r in e.relationships
            ):
                self.carried.add(e.id)
        for e in els:
            if e.id in self.carried:
                out[e.id] = e.model_copy(update={"position": self._moved_pos(e, self.carry)})
        self.carried_spans = [
            ShapelyPolygon(
                [self.shift((p[0], p[1]), self.carry) for p in poly.exterior.coords[:-1]]
            )
            for poly in carried_polys
        ]

        for e in els:
            if e.id in self.carried:
                continue
            if isinstance(e, Stair):
                levels = {e.level_id, e.properties.to_level_id}
                if self.lv.id in levels and any(
                    0 <= self.s(p) < self.d + TOL for p in stair_region(e)
                ):
                    raise _RefusedError("the stair stands in the strip")
            if e.level_id != self.lv.id:
                continue
            if isinstance(e, Wall):
                self._wall(e, hosted.get(e.id, []), out)
            elif isinstance(e, Room):
                self._room(e, out)
            elif isinstance(e, Slab):
                self._slab(e, out)
            elif isinstance(e, Railing):
                (ax, ay) = (e.position.x, e.position.y)
                if self.outside([(ax, ay)]):
                    out[e.id] = e.model_copy(update={"position": self._moved_pos(e)})
            elif isinstance(e, Roof) and self.level > 0:
                self._roof(e, out)
        # Furniture: carried with outdoor rooms, laid out again in changed rooms.
        moved_rooms = {
            k for k, v in out.items() if isinstance(by_id.get(k), Room) and v is not None
        }
        for e in els:
            if not isinstance(e, Furniture) or e.level_id != self.lv.id:
                continue
            room = next(
                (r.target_id for r in e.relationships if r.kind == RelationshipKind.LOCATED_IN),
                None,
            )
            if room in self.changed_rooms:
                out[e.id] = None
            elif room in moved_rooms:
                out[e.id] = e.model_copy(update={"position": self._moved_pos(e)})
        result: list[Element] = []
        for e in els:
            if e.id in out:
                v = out[e.id]
                if v is not None:
                    result.append(v)
            else:
                result.append(e)
        return result + self._refurnish(result)

    def _moved_pos(self, e: Element, amount: float | None = None):  # type: ignore[no-untyped-def]
        x, y = self.shift((e.position.x, e.position.y), amount)
        return e.position.model_copy(update={"x": x, "y": y})

    def _wall(
        self, w: Wall, openings: list[Door | Window], out: dict[uuid.UUID, Element | None]
    ) -> None:
        p0, p1 = _line(w)
        on0, on1 = abs(self.s(p0)) < TOL, abs(self.s(p1)) < TOL
        if on0 and on1:  # the facade itself
            out[w.id] = w.model_copy(update={"position": self._moved_pos(w)})
            return
        if not (on0 or on1):
            if any(0 < self.s(p) < self.d + MIN_WALL for p in (p0, p1)):
                raise _RefusedError(f"{w.name} stands in the strip")
            return
        q0, q1 = (self.shift(p0), p1) if on0 else (p0, self.shift(p1))
        length = _r(math.hypot(q1[0] - q0[0], q1[1] - q0[1]))
        if length < MIN_WALL:
            raise _RefusedError(f"{w.name} would vanish")
        out[w.id] = w.model_copy(
            update={
                "position": w.position.model_copy(update={"x": q0[0], "y": q0[1]}),
                "dimensions": w.dimensions.model_copy(update={"length": length}),
            }
        )
        for o in openings:
            # A door onto a carried balcony moves with it (same world shift as the wall start).
            with_balcony = any(
                r.kind == RelationshipKind.CONNECTS and r.target_id in self.carried
                for r in o.relationships
            )
            shift = self.d if on0 else 0.0
            if with_balcony and not self._opens_onto_carried(w, o, q0, shift):
                # Its balcony moved away from it: the nearest place along the balcony that is
                # clear of the walls meeting this one.
                spot = self._door_on_carried(w, o, q0, q1, length, shift)
                if spot is None:
                    raise _RefusedError(f"{o.name} finds no place along its balcony")
                shift = o.position.x - spot
            x = o.position.x - shift
            if x < 0.05 or x + o.dimensions.width > length - 0.05:
                if isinstance(o, Door):
                    raise _RefusedError(f"{o.name} would leave its wall {w.name}")
                out[o.id] = None  # a window the shorter wall cannot hold (rules re-checked)
                continue
            if shift:
                out[o.id] = o.model_copy(
                    update={"position": o.position.model_copy(update={"x": _r(x)})}
                )

    def _door_on_carried(
        self, w: Wall, o: Door | Window, q0: Pt, q1: Pt, length: float, shift: float
    ) -> float | None:
        ux, uy = (q1[0] - q0[0]) / length, (q1[1] - q0[1]) / length
        width = o.dimensions.width
        # The carried room's edge along this wall, as offsets on the new wall.
        reach = w.dimensions.thickness / 2 + 0.05
        edge: list[float] = []
        for c in self.carried_spans:
            for x, y in c.exterior.coords:
                if abs((x - q0[0]) * -uy + (y - q0[1]) * ux) <= reach:
                    edge.append((x - q0[0]) * ux + (y - q0[1]) * uy)
        if len(edge) < 2:
            return None
        lo, hi = max(0.05, min(edge) + 0.05), min(length - 0.05, max(edge) - 0.05)
        blocked = []
        for other in self.model.elements:
            if not isinstance(other, Wall) or other.id == w.id or other.level_id != w.level_id:
                continue
            for px, py in _line(other):
                if abs((px - q0[0]) * -uy + (py - q0[1]) * ux) <= reach:
                    t = (px - q0[0]) * ux + (py - q0[1]) * uy
                    h = other.dimensions.thickness / 2 + 0.15
                    blocked.append((t - h, t + h))
        free = [(lo, hi)]
        for a, b in blocked:
            free = [
                piece
                for x0, x1 in free
                for piece in ((x0, min(x1, a)), (max(x0, b), x1))
                if piece[1] - piece[0] >= width - 1e-9
            ]
        if not free:
            return None
        wanted = o.position.x - shift  # where it would be if it stayed put in the world
        best = min(
            (min(max(wanted, x0), x1 - width) for x0, x1 in free),
            key=lambda x: abs(x - wanted),
        )
        return _r(best)

    def _opens_onto_carried(self, w: Wall, o: Door | Window, start: Pt, shift: float) -> bool:
        """Whether opening `o`, kept where it is in the world, still opens onto a carried room
        (its whole width lies along the carried room's edge on this wall)."""
        p0, p1 = _line(w)
        length = w.dimensions.length
        ux, uy = (p1[0] - p0[0]) / length, (p1[1] - p0[1]) / length
        x0 = o.position.x - shift
        x1 = x0 + o.dimensions.width
        door = LineString(
            [(start[0] + ux * x0, start[1] + uy * x0), (start[0] + ux * x1, start[1] + uy * x1)]
        )
        reach = w.dimensions.thickness / 2 + 0.05
        return any(c.buffer(reach).contains(door) for c in self.carried_spans)

    def _room(self, room: Room, out: dict[uuid.UUID, Element | None]) -> None:
        pts = to_absolute(room.properties.boundary, room.position, room.rotation)
        # Outdoor rooms (terrace, balcony) start on the wall centreline: they lie outside when
        # no vertex is inside the house.
        if room.properties.zone == Zone.EXTERIOR and all(self.s(p) <= TOL for p in pts):
            out[room.id] = room.model_copy(update={"position": self._moved_pos(room)})
            return
        moved = []
        touched = False
        for p in pts:
            s = self.s(p)
            if abs(s) < TOL:
                moved.append(self.shift(p))
                touched = True
            elif 0 < s < self.d + MIN_WALL:
                raise _RefusedError(f"{room.name} lies in the strip")
            else:
                moved.append((_r(p[0]), _r(p[1])))
        if not touched:
            return
        ox, oy = min(x for x, _ in moved), min(y for _, y in moved)
        rel = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in moved]
        shape = ShapelyPolygon([(v.x, v.y) for v in rel])
        self.changed_rooms.add(room.id)
        out[room.id] = room.model_copy(
            update={
                "position": room.position.model_copy(update={"x": _r(ox), "y": _r(oy)}),
                "properties": room.properties.model_copy(update={"boundary": rel}),
                "dimensions": room.dimensions.model_copy(
                    update={"area": _r(shape.area), "perimeter": _r(shape.length)}
                ),
            }
        )

    def _slab(self, slab: Slab, out: dict[uuid.UUID, Element | None]) -> None:
        pts = to_absolute(slab.properties.outline, slab.position, slab.rotation)
        if self.outside(pts):  # terrace, balcony, canopy hung on this facade
            out[slab.id] = slab.model_copy(update={"position": self._moved_pos(slab)})
            return
        main = (self.level == 0 and slab.properties.slab_kind == SlabKind.GROUND) or (
            self.d < 0 and slab.properties.slab_kind == SlabKind.FLOOR
        )
        if not main:
            return  # an upper set-back keeps its floor: the ground storey's roof strip
        face = -self.half
        if not any(abs(self.s(p) - face) < TOL for p in pts):
            return
        moved = [self.shift(p) if abs(self.s(p) - face) < TOL else p for p in pts]
        ox, oy = _r(min(x for x, _ in moved)), _r(min(y for _, y in moved))
        rel = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in moved]
        holes = [
            [
                Vec2(x=_r(x - ox), y=_r(y - oy))
                for x, y in to_absolute(h, slab.position, slab.rotation)
            ]
            for h in slab.properties.holes
        ]
        area = ShapelyPolygon(
            [(v.x, v.y) for v in rel], [[(v.x, v.y) for v in h] for h in holes]
        ).area
        out[slab.id] = slab.model_copy(
            update={
                "position": slab.position.model_copy(update={"x": ox, "y": oy}),
                "properties": slab.properties.model_copy(update={"outline": rel, "holes": holes}),
                "dimensions": slab.dimensions.model_copy(update={"area": _r(area)}),
            }
        )

    def _roof(self, roof: Roof, out: dict[uuid.UUID, Element | None]) -> None:
        pts = to_absolute(roof.properties.outline, roof.position, roof.rotation)
        edge = min(self.s(p) for p in pts)
        moved = [
            self.shift(p) if abs(self.s(p) - edge) < TOL else (_r(p[0]), _r(p[1])) for p in pts
        ]
        ox, oy = _r(min(x for x, _ in moved)), _r(min(y for _, y in moved))
        rel = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in moved]
        out[roof.id] = roof.model_copy(
            update={
                "position": roof.position.model_copy(update={"x": ox, "y": oy}),
                "properties": roof.properties.model_copy(update={"outline": rel}),
            }
        )

    def _refurnish(self, els: list[Element]) -> list[Element]:
        if not self.changed_rooms:
            return []
        walls = {e.id: e for e in els if isinstance(e, Wall)}
        zones: list[tuple[Rect, Pt]] = []
        for door in (e for e in els if isinstance(e, Door) and e.level_id == self.lv.id):
            host = next(
                (r.target_id for r in door.relationships if r.kind == RelationshipKind.HOSTED_BY),
                None,
            )
            w = walls.get(host) if host else None
            if w is None:
                continue
            (sx, sy), (ex, ey) = _line(w)
            ux, uy = (ex - sx) / w.dimensions.length, (ey - sy) / w.dimensions.length
            a, z = door.position.x - 0.1, door.position.x + door.dimensions.width + 0.1
            pa, pz = (sx + ux * a, sy + uy * a), (sx + ux * z, sy + uy * z)
            c = 1.0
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
        for room in (e for e in els if isinstance(e, Room) and e.id in self.changed_rooms):
            poly = ShapelyPolygon(
                to_absolute(room.properties.boundary, room.position, room.rotation)
            )
            x0, y0, x1, y1 = poly.bounds
            if poly.area < 0.98 * box(x0, y0, x1, y1).area:
                continue  # templates need a rectangle
            here = [(z, c) for z, c in zones if z.x0 < x1 and x0 < z.x1 and z.y0 < y1 and y0 < z.y1]
            high = sum(1 for _, (_, cy) in here if abs(cy - y1) < 0.05)
            low = sum(1 for _, (_, cy) in here if abs(cy - y0) < 0.05)
            rooms.append(
                FurnishRoom(
                    key=room.semantic_key.split(":", 1)[1],
                    room=room,
                    rect=Rect(x0, y0, x1, y1),
                    room_type=room.properties.room_type,
                    doors=tuple(z for z, _ in here),
                    door_high=high > low,
                )
            )
        return furnish_rooms(self.lv, rooms, lambda key: uuid.uuid5(self.ns, key))


def apply_massing(
    model: BuildingModel,
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    materials: Iterable[str] | None,
    id_namespace: uuid.UUID,
) -> Massed:
    intent = spec.design.massing or MassingIntent()
    composed = spec.design.composition.upper if spec.design.composition else []
    if intent.cantilever is None and intent.upper_setback is None and not composed:
        return Massed(model)
    result = Massed(model)
    if len(model.levels) < 2:
        result.warnings.append(
            Issue(
                severity="warning",
                code="LAYOUT_MASSING_SKIPPED",
                path="/design/massing",
                message="Offset volumes need two storeys; the house was kept as one volume.",
            )
        )
        return result
    upper = list(range(1, len(model.levels)))
    # A cantilever projects every upper storey outward (negative depth: away from the house);
    # a set-back moves the top storey's facade in.
    steps: list[tuple[str, list[int], float, FacadeOffset | None, str]] = [
        (
            "cantilever",
            upper,
            -1.0,
            intent.cantilever,
            "The upper storey cantilevers {d:g} m beyond the {f} facade",
        ),
        (
            "upper_setback",
            upper[-1:],
            1.0,
            intent.upper_setback,
            "The upper storey is set back {d:g} m on the {f} facade",
        ),
    ]
    # Composition offsets (1.4.0, N4): any facade, projecting (> 0) or receding (< 0), for all
    # upper storeys; they replace the 1.3.0 intents on the same facade.
    taken = {o.facade for o in composed}
    steps = [st for st in steps if st[3] is None or st[3].facade not in taken]
    for i, o in enumerate(composed):
        project = o.offset_m > 0
        steps.append(
            (
                f"upper:{i}",
                upper,
                -1.0 if project else 1.0,
                FacadeOffset(facade=o.facade, depth_m=abs(o.offset_m)),
                "The upper storey cantilevers {d:g} m beyond the {f} facade"
                if project
                else "The upper storey is set back {d:g} m on the {f} facade",
            )
        )
    findings = {(i.code, i.path) for i in check_model(result.model, profile)}
    known = error_keys(validate_model(result.model, material_ids=materials))
    expanded: list[tuple[str, list[int], float, FacadeOffset | None, str]] = []
    for name, levels, sign, offset, sentence in steps:
        expanded.append((name, levels, sign, offset, sentence))
        # A side set-back that cannot be built may go to the other side (same volume, mirrored):
        # tried only if the first fails, and reported as such.
        if name == "upper_setback" and offset is not None and offset.facade in _OTHER_SIDE:
            other = offset.model_copy(update={"facade": _OTHER_SIDE[offset.facade]})
            expanded.append((f"{name}:other", levels, sign, other, sentence))
    built: set[str] = set()
    for name, levels, sign, offset, sentence in expanded:
        if offset is None or name.removesuffix(":other") in built:
            continue
        base = name.split(":")[0]
        path = (
            f"/design/composition/upper/{name.split(':')[1]}"
            if base == "upper"
            else f"/design/massing/{base}"
        )
        try:
            current = result.model
            for level in levels:
                els = _Recess(
                    current, level, offset.facade, sign * offset.depth_m, id_namespace, config
                ).run()
                current = current.model_copy(update={"elements": els})
        except _RefusedError as exc:
            result.warnings.append(_skip(path, sentence, offset, str(exc)))
            continue
        candidate = result.model.model_copy(update={"elements": els})
        bad = new_errors(validate_model(candidate, material_ids=materials), known)
        new = [i for i in check_model(candidate, profile) if (i.code, i.path) not in findings]
        if bad or new:
            result.warnings.append(_skip(path, sentence, offset, (bad or new)[0].message))
            continue
        result.model = candidate
        findings = {(i.code, i.path) for i in check_model(candidate, profile)}
        built.add(name.removesuffix(":other"))
        result.notes.append(sentence.format(d=offset.depth_m, f=offset.facade.value) + ".")
        if name.endswith(":other"):
            # The first side's warning stays, followed by what was built instead.
            result.warnings[-1] = result.warnings[-1].model_copy(
                update={
                    "message": result.warnings[-1].message
                    + f" It was set back on the {offset.facade.value} facade instead."
                }
            )
    return result


_OTHER_SIDE = {FacadeSide.LEFT: FacadeSide.RIGHT, FacadeSide.RIGHT: FacadeSide.LEFT}


def _skip(path: str, sentence: str, offset: FacadeOffset, why: str) -> Issue:
    return Issue(
        severity="warning",
        code="LAYOUT_MASSING_SKIPPED",
        path=path,
        message=sentence.format(d=offset.depth_m, f=offset.facade.value)
        + f" was not built: {why}.",
    )
