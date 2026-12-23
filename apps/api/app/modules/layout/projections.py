"""A part of a facade brought forward (spec 1.5.0, design.composition.projections, A3,
docs/3d-engine.md §16.25): a front wing or bay with its own roof.

The layout engine plans each storey on one rectangle. A traditional house often brings one
stretch of its front forward — a gabled front wing, a bay — over the whole height. On the
chosen, valid model this module moves that stretch of the facade out by `depth_m` on every
storey asked for:

- the facade wall is split into the piece left of the stretch (keeps its id), the piece right
  of it, the stretch itself moved out and two side walls joining them; its doors and windows
  stay where they are on the pieces or move out with the stretch (an opening across a split,
  or too close to a new corner, shifts the stretch a little or refuses it);
- partitions ending on the facade inside the stretch run on to the new front; the rooms behind
  grow into it (their outlines stay rectilinear), the floor slabs follow and so does an
  entrance canopy hung over a moved door;
- on the top storey the stretch gets its own roof (`roofs._rebuild` from the new walls: a
  gable's end faces out, a hip slopes all round); a ground-only projection on a taller house
  gets a roof against the storey above (a gable end against it or a lean-to).

The result is kept only if the model stays valid and adds no rules finding; otherwise the
model is unchanged and `LAYOUT_PROJECTION_SKIPPED` says why. Pure and deterministic.
"""

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry import box
from shapely.geometry.polygon import orient

from app.modules.building.elements import (
    Door,
    Element,
    Relationship,
    Roof,
    RoofDimensions,
    RoofProperties,
    Room,
    Slab,
    Wall,
    Window,
)
from app.modules.building.enums import (
    Layer,
    Origin,
    RelationshipKind,
    RoofType,
    SlabKind,
    WallKind,
    Zone,
)
from app.modules.building.geometry import (
    polygon_edges,
    segment_overlap_length,
    to_absolute,
    wall_axis,
)
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Rotation, Vec2, Vec3
from app.modules.building.specification import (
    BuildingSpecification,
    FacadeSide,
    Projection,
    VolumeRoof,
)
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.layout.roofs import _rebuild, _RefusedError
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile

Pt = tuple[float, float]
TOL = 1e-3
MIN_PIECE = 0.6  # m: the facade left on either side of a projection, at least
_OUTWARD: dict[FacadeSide, Pt] = {
    FacadeSide.FRONT: (0.0, -1.0),
    FacadeSide.REAR: (0.0, 1.0),
    FacadeSide.LEFT: (-1.0, 0.0),
    FacadeSide.RIGHT: (1.0, 0.0),
}


@dataclass
class Projected:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


def _r(v: float) -> float:
    return round(v + 0.0, 3)


def _line(w: Wall) -> tuple[Pt, Pt]:
    a = (w.position.x, w.position.y)
    b = (
        w.position.x + math.cos(w.rotation.z) * w.dimensions.length,
        w.position.y + math.sin(w.rotation.z) * w.dimensions.length,
    )
    return (_r(a[0]), _r(a[1])), (_r(b[0]), _r(b[1]))


def apply_projections(
    model: BuildingModel,
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    materials: Iterable[str] | None,
    id_namespace: uuid.UUID,
) -> Projected:
    composition = spec.design.composition
    result = Projected(model)
    if composition is None or not composition.projections:
        return result
    findings = {(i.code, i.path) for i in check_model(model, profile)}
    known = error_keys(validate_model(model, material_ids=materials))
    clearance = profile.openings.min_clearance_m if profile.openings else 0.15
    for i, request in enumerate(composition.projections):
        path = f"/design/composition/projections/{i}"
        what = (
            f"The {request.depth_m:g} m projection on the {request.place} of the "
            f"{request.facade.value} facade"
        )
        # The requested place first; if it cannot be built there, the other places along the
        # same facade (reported), never a silent move.
        places = [request.place] + [p for p in ("left", "centre", "right") if p != request.place]
        reasons: list[str] = []
        done = False
        for place in places:
            variant = request.model_copy(update={"place": place})
            try:
                project = _Project(
                    result.model, variant, i, spec, config, clearance, id_namespace, profile
                )
                elements, span = project.run()
            except _RefusedError as exc:
                reasons.append(str(exc))
                continue
            candidate = result.model.model_copy(update={"elements": elements})
            bad = new_errors(validate_model(candidate, material_ids=materials), known)
            new = [f for f in check_model(candidate, profile) if (f.code, f.path) not in findings]
            if bad or new:
                reasons.append((bad or new)[0].message)
                continue
            result.model = candidate
            findings = {(f.code, f.path) for f in check_model(candidate, profile)}
            roof = next(
                (
                    e
                    for e in elements
                    if isinstance(e, Roof) and e.semantic_key == f"roof:projection:{i + 1}"
                ),
                None,
            )
            kind = roof.properties.roof_type.value if roof is not None else "no"
            extras = []
            if project.added_windows:
                extras.append(f"{project.added_windows} window(s) added on its front")
            if project.nudged:
                extras.append(f"{project.nudged} opening(s) moved aside")
            if project.dropped_windows:
                extras.append(f"{project.dropped_windows} window(s) left out")
            if project.dropped_canopies:
                extras.append("the entrance canopy there left out")
            tail = f" ({'; '.join(extras)})" if extras else ""
            built = (
                f"The {request.depth_m:g} m projection on the {place} of the "
                f"{request.facade.value} facade"
            )
            result.notes.append(
                f"{built} was built: {span:.1f} m wide, with a {kind} roof of its own{tail}."
            )
            if place != request.place:
                result.warnings.append(
                    Issue(
                        severity="warning",
                        code="LAYOUT_PROJECTION_MOVED",
                        path=f"{path}/place",
                        message=f"{what} could not be built there ({reasons[0]}); it was "
                        f"built on the {place} of that facade instead.",
                    )
                )
            done = True
            break
        if not done:
            result.warnings.append(_skip(path, what, reasons[0]))
    return result


def _skip(path: str, what: str, why: str) -> Issue:
    return Issue(
        severity="warning",
        code="LAYOUT_PROJECTION_SKIPPED",
        path=path,
        message=f"{what} was not built: {why}.",
    )


class _Project:
    def __init__(
        self,
        model: BuildingModel,
        request: Projection,
        index: int,
        spec: BuildingSpecification,
        config: LayoutConfig,
        clearance: float,
        ns: uuid.UUID,
        profile: BuildingRulesProfile,
    ) -> None:
        self.model = model
        self.profile = profile
        self.fronts: list[uuid.UUID] = []
        self.sides: dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID]] = {}
        self.added_windows = 0
        self.req = request
        self.n = index + 1
        self.spec = spec
        self.cfg = config
        self.clearance = clearance
        self.ns = ns
        self.d = request.depth_m
        self.nx, self.ny = _OUTWARD[request.facade]
        levels = model.levels
        self.levels = list(range(len(levels))) if request.storeys == "all" else [0]
        self.walls_changed: set[uuid.UUID] = set()
        self.nudged = 0
        self.dropped_canopies = 0
        self.dropped_windows = 0

    # --- the facade frame: t along the facade wall, k outward from its axis ------------------

    def facade_wall(self, level: int) -> Wall:
        lv = self.model.levels[level].id
        walls = [
            e
            for e in self.model.elements
            if isinstance(e, Wall)
            and e.level_id == lv
            and e.properties.wall_kind == WallKind.EXTERIOR
            and _outward(e) == (self.nx, self.ny)
            and not (e.semantic_key or "").startswith("wall:garage")
        ]
        if not walls:
            raise _RefusedError("the storey has no outside wall on that facade")
        # The facade's main line: the one with the most wall along it (a projection built
        # before stands further out but is shorter); its longest wall.
        lines: dict[float, float] = {}
        for w in walls:
            k = _r(_line(w)[0][0] * self.nx + _line(w)[0][1] * self.ny)
            lines[k] = lines.get(k, 0.0) + w.dimensions.length
        main = max(lines, key=lambda k: (lines[k], k))
        on_line = [
            w
            for w in walls
            if abs(_line(w)[0][0] * self.nx + _line(w)[0][1] * self.ny - main) < TOL
        ]
        return max(on_line, key=lambda w: (w.dimensions.length, w.semantic_key or ""))

    def facade_pieces(self, level: int) -> list[Wall]:
        """Every wall on the facade's main line of that storey (one, or several when an
        earlier projection split it), in facade order."""
        main = self.facade_wall(level)
        a, _ = _line(main)
        line = a[0] * self.nx + a[1] * self.ny
        lv = self.model.levels[level].id
        pieces = [
            e
            for e in self.model.elements
            if isinstance(e, Wall)
            and e.level_id == lv
            and e.properties.wall_kind == WallKind.EXTERIOR
            and _outward(e) == (self.nx, self.ny)
            and abs(_line(e)[0][0] * self.nx + _line(e)[0][1] * self.ny - line) < TOL
            and not (e.semantic_key or "").startswith("wall:garage")
        ]
        return sorted(pieces, key=lambda w: self.t(_line(w)[0]))

    def piece_for(self, level: int, ta: float, tb: float) -> Wall:
        """The wall of that storey's facade line that holds [ta, tb] with room to spare."""
        for w in self.facade_pieces(level):
            t0 = self.t(_line(w)[0])
            if t0 + MIN_PIECE - TOL <= ta and tb <= t0 + w.dimensions.length - MIN_PIECE + TOL:
                return w
        raise _RefusedError("the storeys' facades do not line up there")

    def run(self) -> tuple[list[Element], float]:
        ground = self.facade_wall(0)
        self.ux, self.uy = math.cos(ground.rotation.z), math.sin(ground.rotation.z)
        self.origin, _ = _line(ground)
        self.half = ground.dimensions.thickness / 2
        pieces = self.facade_pieces(0)
        # t is measured from the start of the facade line's first wall.
        self.origin, _ = _line(pieces[0])
        ta, tb = self.span(pieces, [f for lv in self.levels for f in self.facade_pieces(lv)])
        els = list(self.model.elements)
        out: dict[uuid.UUID, Element | None] = {}
        new: list[Element] = []
        top = len(self.model.levels) - 1
        roof_id = uuid.uuid5(self.ns, f"roof:projection:{self.n}")
        roof_level = self.levels[-1]
        for level in self.levels:
            wall = self.piece_for(level, ta, tb)
            a, b = _line(wall)
            if abs(self.k(a)) > TOL or abs(self.k(b)) > TOL:
                raise _RefusedError("the storeys' facades do not line up")
            self.split(wall, ta, tb, level, roof_id if level == roof_level else None, out, new)
            lv = self.model.levels[level].id
            for e in els:
                if e.level_id != lv or e.id in out:
                    continue
                if isinstance(e, Wall) and e.id != wall.id:
                    self.partition(e, ta, tb, out)
                elif isinstance(e, Room):
                    self.room(e, ta, tb, out)
                elif isinstance(e, Slab):
                    self.slab(e, ta, tb, level, out)
        # A projection only up to the ground storey on a taller house: the storey above keeps
        # its floor slab as it is (the projection's roof is below it).
        merged: list[Element] = []
        for e in els:
            if e.id in out:
                v = out[e.id]
                if v is not None:
                    merged.append(v)
            else:
                merged.append(e)
        merged += new
        merged = _rebound(merged, self.walls_changed)
        merged = self.top_up_glazing(merged)
        roof = self.placeholder_roof(roof_id, roof_level)
        merged.append(roof)
        candidate = self.model.model_copy(update={"elements": merged})
        roof_type = self.req.roof or self.spec.style.roof.type
        ridge = self.req.facade in (FacadeSide.FRONT, FacadeSide.REAR)
        request = VolumeRoof(
            volume="wing",
            type=roof_type,
            pitch_deg=self.req.pitch_deg,
            # A gable's end faces out: its ridge runs away from the house.
            ridge="across_street" if ridge else "along_street",
            covering=self.req.covering,
        )
        if roof_level < top and roof_type == RoofType.HIP:
            request = request.model_copy(update={"type": RoofType.GABLE})
        try:
            shaped = _rebuild(candidate, roof, request, self.spec, self.cfg)
        except _RefusedError:
            # A ridge direction the wall behind does not allow: the engine's choice.
            shaped = _rebuild(
                candidate, roof, request.model_copy(update={"ridge": None}), self.spec, self.cfg
            )
        merged = [shaped if e.id == roof_id else e for e in merged]
        return merged, round(tb - ta, 3)

    def k(self, p: Pt) -> float:
        """Distance of `p` outward from the ground facade's axis."""
        return (p[0] - self.origin[0]) * self.nx + (p[1] - self.origin[1]) * self.ny

    def t(self, p: Pt) -> float:
        return (p[0] - self.origin[0]) * self.ux + (p[1] - self.origin[1]) * self.uy

    def at(self, t: float, k: float) -> Pt:
        return (
            _r(self.origin[0] + self.ux * t + self.nx * k),
            _r(self.origin[1] + self.uy * t + self.ny * k),
        )

    # --- where along the facade ---------------------------------------------------------------

    def span(self, pieces: list[Wall], facades: list[Wall]) -> tuple[float, float]:
        """[ta, tb] along the ground facade line: one room's width (or `width_m`) at the
        requested place, inside one of the line's walls and MIN_PIECE from its ends (an earlier
        projection splits the line), shifted off any opening it would cut."""
        spans = [(self.t(_line(w)[0]), self.t(_line(w)[0]) + w.dimensions.length) for w in pieces]
        length = max(t1 for _, t1 in spans)
        lv = self.model.levels[0].id
        rooms = []
        for e in self.model.elements:
            if not isinstance(e, Room) or e.level_id != lv or e.properties.zone == Zone.EXTERIOR:
                continue
            ts = [
                self.t(p)
                for p in to_absolute(e.properties.boundary, e.position, e.rotation)
                if abs(self.k(p)) < TOL
            ]
            if len(ts) >= 2 and max(ts) - min(ts) > 1.0:
                rooms.append((min(ts), max(ts), e.properties.room_type.value))
        rooms = [r for r in rooms if r[2] not in ("garage", "staircase")]
        if not rooms:
            raise _RefusedError("no room lies behind that facade")
        rooms.sort()
        pick = {
            "left": rooms[0],
            "right": rooms[-1],
            "centre": min(rooms, key=lambda r: abs((r[0] + r[1]) / 2 - length / 2)),
        }[self.req.place]
        width = self.req.width_m or (pick[1] - pick[0])
        centre = (pick[0] + pick[1]) / 2
        # The wall of the line that can hold it, nearest to the room picked; without a
        # requested width it narrows to fit (an end room's width reaches the corner), never
        # below 2 m.
        free = [
            (t0 + MIN_PIECE + self.half, t1 - MIN_PIECE - self.half)
            for t0, t1 in spans
            if t1 - t0 - 2 * (MIN_PIECE + self.half) >= 2.0 - TOL
        ]
        fits = [f for f in free if f[1] - f[0] >= width - TOL]
        if not fits and self.req.width_m is None and free:
            fits = free
        if not fits:
            raise _RefusedError("the facade is too short for it")
        lo_limit, hi_limit = min(
            fits,
            key=lambda f: (0 if f[0] <= centre <= f[1] else 1, abs((f[0] + f[1]) / 2 - centre)),
        )
        width = min(width, hi_limit - lo_limit)
        ta = min(max(centre - width / 2, lo_limit), hi_limit - width)
        # The openings of every storey the projection rises through (their facades share
        # the ground facade's line, so their offsets are along the same t).
        openings = [(o, self.t(_line(f)[0])) for f in facades for o in self.openings_on(f)]
        for shift in sorted(
            {round(s * 0.05, 2) for s in range(-16, 17)}, key=lambda s: (abs(s), s)
        ):
            a = _r(ta + shift)
            b = _r(a + width)
            if a < lo_limit - TOL or b > hi_limit + TOL:
                continue
            if all(self.clear(o, a - t0, b - t0) for o, t0 in openings):
                return a, b
        # No place clear of every opening: the openings in the way slide aside (split()).
        return _r(ta), _r(ta + width)

    def openings_on(self, wall: Wall) -> list[Door | Window]:
        return [
            e
            for e in self.model.elements
            if isinstance(e, Door | Window)
            and any(
                r.kind == RelationshipKind.HOSTED_BY and r.target_id == wall.id
                for r in e.relationships
            )
        ]

    def clear(self, o: Door | Window, a: float, b: float) -> bool:
        """The opening lies wholly on one side of each new corner, with clearance."""
        x0, x1 = o.position.x, o.position.x + o.dimensions.width
        gap = self.half + self.clearance
        inside = x0 >= a + gap - TOL and x1 <= b - gap + TOL
        left = x1 <= a - gap + TOL
        right = x0 >= b + gap - TOL
        return inside or left or right

    # --- the walls -------------------------------------------------------------------------

    def split(
        self,
        wall: Wall,
        ta: float,
        tb: float,
        level: int,
        roof_id: uuid.UUID | None,
        out: dict[uuid.UUID, Element | None],
        new: list[Element],
    ) -> None:
        length = wall.dimensions.length
        d = self.d
        key = wall.semantic_key or str(wall.id)
        carries = wall.relationships
        if roof_id is not None:
            # On its top storey the projection's walls carry its own roof only.
            carries = [r for r in wall.relationships if r.kind != RelationshipKind.SUPPORTS] + [
                Relationship(kind=RelationshipKind.SUPPORTS, target_id=roof_id)
            ]
        t0 = self.t(_line(wall)[0])  # where this storey's wall starts along the facade
        if ta - t0 < MIN_PIECE or t0 + length - tb < MIN_PIECE:
            raise _RefusedError("a storey's facade is too short for it")
        pieces: list[tuple[str, Pt, Pt, list[Relationship]]] = [
            (key, self.at(t0, 0), self.at(ta, 0), wall.relationships),
            (f"{key}:projection:{self.n}:start", self.at(ta, 0), self.at(ta, d), carries),
            (f"{key}:projection:{self.n}", self.at(ta, d), self.at(tb, d), carries),
            (f"{key}:projection:{self.n}:end", self.at(tb, d), self.at(tb, 0), carries),
            (
                f"{key}:projection:{self.n}:rest",
                self.at(tb, 0),
                self.at(t0 + length, 0),
                wall.relationships,
            ),
        ]
        ids: list[uuid.UUID] = []
        for n, (k, p, q, rels) in enumerate(pieces):
            wid = wall.id if n == 0 else uuid.uuid5(self.ns, k)
            ids.append(wid)
            el = wall.model_copy(
                update={
                    "id": wid,
                    "semantic_key": k,
                    "position": wall.position.model_copy(update={"x": p[0], "y": p[1]}),
                    "rotation": Rotation(z=round(math.atan2(q[1] - p[1], q[0] - p[0]), 6)),
                    "dimensions": wall.dimensions.model_copy(
                        update={"length": _r(math.hypot(q[0] - p[0], q[1] - p[1]))}
                    ),
                    "relationships": rels,
                }
            )
            if n == 0:
                out[wall.id] = el
            else:
                new.append(el)
            if n == 2:
                self.fronts.append(wid)
                self.sides[wid] = (ids[1], uuid.uuid5(self.ns, pieces[3][0]))
            self.walls_changed.add(wid)
        gap = self.half + self.clearance
        openings = self.openings_on(wall)
        # Openings clear of the new corners stay; the others slide to the nearest free place
        # (wholly inside or outside the stretch, clear of the corners, of the inside walls that
        # meet the facade and of the openings already placed).
        placed: dict[uuid.UUID, float] = {
            o.id: t0 + o.position.x for o in openings if self.clear(o, ta - t0, tb - t0)
        }
        for o in openings:
            if o.id in placed:
                continue
            taken = [
                (placed[p.id] - self.clearance, placed[p.id] + p.dimensions.width + self.clearance)
                for p in openings
                if p.id in placed
            ]
            spot = self.free_spot(
                wall, t0 + o.position.x, o.dimensions.width, t0, length, ta, tb, gap, taken
            )
            if spot is None:
                if isinstance(o, Door):
                    raise _RefusedError(f"{o.name} finds no place beside the projection")
                # A window with no room left is left out; the rules check the daylight.
                out[o.id] = None
                self.dropped_windows += 1
                continue
            placed[o.id] = spot
            self.nudged += 1
        for o in openings:
            if o.id not in placed:
                continue
            s0 = placed[o.id]
            if s0 >= tb - TOL:
                host, x = ids[4], s0 - tb
            elif s0 >= ta - TOL:
                host, x = ids[2], s0 - ta
            else:
                host, x = ids[0], s0 - t0
            rels = [
                r.model_copy(update={"target_id": host})
                if r.kind == RelationshipKind.HOSTED_BY
                else r
                for r in o.relationships
            ]
            out[o.id] = o.model_copy(
                update={
                    "position": o.position.model_copy(update={"x": _r(x)}),
                    "relationships": rels,
                }
            )
        if level == 0:
            self.moved_canopies(ta, tb, out)

    def free_spot(
        self,
        wall: Wall,
        s0: float,
        width: float,
        t0: float,
        length: float,
        ta: float,
        tb: float,
        gap: float,
        taken: list[tuple[float, float]],
    ) -> float | None:
        """Nearest start (along the facade) for an opening of `width` that was at `s0`."""
        free = [(t0 + gap, ta - gap), (ta + gap, tb - gap), (tb + gap, t0 + length - gap)]
        # It stays in front of the room it opens into (the room behind its centre).
        room = self.room_span(wall, s0 + width / 2)
        if room is not None:
            free = [(max(x0, room[0]), min(x1, room[1])) for x0, x1 in free]
        blocked = list(taken)
        for w in self.model.elements:
            if not isinstance(w, Wall) or w.id == wall.id or w.level_id != wall.level_id:
                continue
            for p in _line(w):
                if abs(self.k(p)) < self.half + TOL and t0 < self.t(p) < t0 + length:
                    h = w.dimensions.thickness / 2 + self.clearance
                    blocked.append((self.t(p) - h, self.t(p) + h))
        for a, b in blocked:
            free = [
                piece
                for x0, x1 in free
                for piece in ((x0, min(x1, a)), (max(x0, b), x1))
                if piece[1] - piece[0] >= width - 1e-9
            ]
        free = [(x0, x1) for x0, x1 in free if x1 - x0 >= width - 1e-9]
        if not free:
            return None
        return _r(min((min(max(s0, x0), x1 - width) for x0, x1 in free), key=lambda x: abs(x - s0)))

    def top_up_glazing(self, elements: list[Element]) -> list[Element]:
        """A bay is glazed: on every storey, each habitable room's stretch of the new front gets
        one window (replacing the windows moved there) in the storey's window style — the
        height and sill of a window the room already has, or of another on the storey — as wide
        as the room needs for the profile's glazing ratio (at least what it replaces), between
        the new corners and any door on that stretch."""
        ratio = self.profile.windows.min_glazing_to_floor_ratio
        gap = self.half + self.clearance
        walls = {e.id: e for e in elements if isinstance(e, Wall)}

        def host_id(o: Window | Door) -> uuid.UUID | None:
            return next(
                (r.target_id for r in o.relationships if r.kind == RelationshipKind.HOSTED_BY),
                None,
            )

        def centre(o: Window | Door) -> Pt | None:
            hid = host_id(o)
            w = walls.get(hid) if hid is not None else None
            if w is None:
                return None
            a, b = _line(w)
            u = (o.position.x + o.dimensions.width / 2) / max(w.dimensions.length, 1e-9)
            return (a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u)

        removed: set[uuid.UUID] = set()
        added: list[Element] = []
        for front_id in self.fronts:
            front = walls[front_id]
            (fx, fy), (gx, gy) = _line(front)
            flen = front.dimensions.length
            fux, fuy = (gx - fx) / flen, (gy - fy) / flen
            on_front = [
                o for o in elements if isinstance(o, Window | Door) and host_id(o) == front.id
            ]
            doors = [o for o in on_front if isinstance(o, Door)]
            rooms = sorted(
                (
                    e
                    for e in elements
                    if isinstance(e, Room)
                    and e.level_id == front.level_id
                    and any(
                        r.kind == RelationshipKind.BOUNDS and r.target_id == e.id
                        for r in front.relationships
                    )
                    and self.profile.room(e.properties.room_type).requires_window
                ),
                key=lambda e: e.semantic_key or str(e.id),
            )
            storey = [
                o
                for o in elements
                if isinstance(o, Window) and o.level_id == front.level_id and o.id not in removed
            ]
            for room in rooms:
                ring = ShapelyPolygon(
                    to_absolute(room.properties.boundary, room.position, room.rotation)
                ).exterior
                along = [
                    (x - fx) * fux + (y - fy) * fuy
                    for x, y in to_absolute(room.properties.boundary, room.position, room.rotation)
                    if abs((x - fx) * -fuy + (y - fy) * fux) < TOL
                ]
                if len(along) < 2:
                    continue
                lo, hi = max(min(along), 0.0), min(max(along), flen)
                # The windows on this room's stretch of the front are replaced by one.
                here = [
                    o
                    for o in on_front
                    if isinstance(o, Window)
                    and lo - TOL <= o.position.x + o.dimensions.width / 2 <= hi + TOL
                ]
                lit = 0.0
                mine: list[Window] = []
                for o in elements:
                    if not isinstance(o, Window | Door) or o.level_id != room.level_id:
                        continue
                    if o in here or o.id in removed:
                        continue
                    if isinstance(o, Door) and o.properties.door_kind.value != "sliding":
                        continue
                    c = centre(o)
                    if c is not None and ring.distance(ShapelyPoint(c)) < 1e-4:
                        lit += o.dimensions.width * o.dimensions.height
                        if isinstance(o, Window):
                            mine.append(o)
                pool = here or mine or storey
                if not pool:
                    continue
                template = pool[0]
                height = template.dimensions.height
                need = max(ratio * room.dimensions.area - lit, 0.0)
                width = max(sum(o.dimensions.width for o in here), need / height + 0.05, 0.6)
                free = [(lo + gap, hi - gap)]
                for o in doors:
                    a, b = (
                        o.position.x - self.clearance,
                        o.position.x + o.dimensions.width + self.clearance,
                    )
                    free = [
                        piece
                        for x0, x1 in free
                        for piece in ((x0, min(x1, a)), (max(x0, b), x1))
                        if piece[1] - piece[0] > 0.3
                    ]
                if not free:
                    continue
                x0, x1 = max(free, key=lambda f: f[1] - f[0])
                width = _r(min(width, x1 - x0))
                if width < 0.4:
                    continue
                removed |= {o.id for o in here}
                k = f"window:projection:{self.n}:{front.semantic_key}:{room.semantic_key}"
                added.append(
                    template.model_copy(
                        update={
                            "id": uuid.uuid5(self.ns, k),
                            "name": f"{room.name} bay window",
                            "semantic_key": k,
                            "level_id": front.level_id,
                            "position": template.position.model_copy(
                                update={"x": _r((x0 + x1 - width) / 2)}
                            ),
                            "dimensions": template.dimensions.model_copy(update={"width": width}),
                            "relationships": [
                                Relationship(kind=RelationshipKind.HOSTED_BY, target_id=front.id)
                            ],
                        }
                    )
                )
                self.added_windows += 1
                # What the front cannot give goes into the bay's side wall beside the room.
                short = need - (width - sum(o.dimensions.width for o in here)) * height
                short -= sum(o.dimensions.width * o.dimensions.height for o in here)
                if short <= 1e-6:
                    continue
                start_id, end_id = self.sides[front.id]
                side_id = start_id if lo < TOL else end_id if hi > flen - TOL else None
                side = walls.get(side_id) if side_id is not None else None
                if side is None:
                    continue
                room_side = side.dimensions.length - 2 * gap
                side_width = _r(min(max(short / height + 0.05, 0.6), room_side))
                if side_width < 0.4:
                    continue
                k2 = f"{k}:side"
                added.append(
                    template.model_copy(
                        update={
                            "id": uuid.uuid5(self.ns, k2),
                            "name": f"{room.name} bay side window",
                            "semantic_key": k2,
                            "level_id": front.level_id,
                            "position": template.position.model_copy(
                                update={"x": _r((side.dimensions.length - side_width) / 2)}
                            ),
                            "dimensions": template.dimensions.model_copy(
                                update={"width": side_width}
                            ),
                            "relationships": [
                                Relationship(kind=RelationshipKind.HOSTED_BY, target_id=side.id)
                            ],
                        }
                    )
                )
                self.added_windows += 1
        return [e for e in elements if e.id not in removed] + added

    def room_span(self, wall: Wall, t: float) -> tuple[float, float] | None:
        """Extent along the facade of the inside room behind point `t` of this storey."""
        for e in self.model.elements:
            if not isinstance(e, Room) or e.level_id != wall.level_id:
                continue
            if e.properties.zone == Zone.EXTERIOR:
                continue
            on = [
                self.t(p)
                for p in to_absolute(e.properties.boundary, e.position, e.rotation)
                if abs(self.k(p)) < TOL
            ]
            if len(on) >= 2 and min(on) - TOL <= t <= max(on) + TOL:
                return min(on), max(on)
        return None

    def partition(
        self, w: Wall, ta: float, tb: float, out: dict[uuid.UUID, Element | None]
    ) -> None:
        """An inside wall that ends on the facade inside the stretch runs on to the new front."""
        a, b = _line(w)
        for end, (p, q) in (("start", (a, b)), ("end", (b, a))):
            if abs(self.k(p)) < TOL and ta + TOL < self.t(p) < tb - TOL:
                if w.properties.wall_kind == WallKind.EXTERIOR:
                    raise _RefusedError(f"{w.name} meets the facade inside the stretch")
                moved = self.at(self.t(p), self.d)
                start, finish = (moved, q) if end == "start" else (q, moved)
                self.walls_changed.add(w.id)
                out[w.id] = w.model_copy(
                    update={
                        "position": w.position.model_copy(update={"x": start[0], "y": start[1]}),
                        "dimensions": w.dimensions.model_copy(
                            update={
                                "length": _r(math.hypot(finish[0] - start[0], finish[1] - start[1]))
                            }
                        ),
                    }
                )
                return

    # --- rooms, slabs, canopies ---------------------------------------------------------------

    def room(self, room: Room, ta: float, tb: float, out: dict[uuid.UUID, Element | None]) -> None:
        if room.properties.zone == Zone.EXTERIOR:
            pts = to_absolute(room.properties.boundary, room.position, room.rotation)
            # A terrace or balcony on this facade inside the stretch would be swallowed.
            if any(self.k(p) > TOL for p in pts) and any(
                ta - TOL < self.t(p) < tb + TOL for p in pts
            ):
                raise _RefusedError(f"{room.name} hangs on that stretch of the facade")
            return
        pts = to_absolute(room.properties.boundary, room.position, room.rotation)
        on = [self.t(p) for p in pts if abs(self.k(p)) < TOL]
        if len(on) < 2:
            return
        lo, hi = max(min(on), ta), min(max(on), tb)
        if hi - lo < TOL:
            return
        a, b = self.at(lo, 0), self.at(hi, self.d)
        grown = ShapelyPolygon(pts).union(
            box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        )
        if grown.geom_type != "Polygon":
            raise _RefusedError(f"{room.name} would split")
        simple = grown.simplify(0.0005)
        if not isinstance(simple, ShapelyPolygon):
            raise _RefusedError("the outline would not stay one polygon")
        grown = orient(simple, 1.0)
        coords = [(_r(x), _r(y)) for x, y in grown.exterior.coords[:-1]]
        ox, oy = min(x for x, _ in coords), min(y for _, y in coords)
        rel = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in coords]
        shape = ShapelyPolygon([(v.x, v.y) for v in rel])
        out[room.id] = room.model_copy(
            update={
                "position": room.position.model_copy(update={"x": _r(ox), "y": _r(oy)}),
                "properties": room.properties.model_copy(update={"boundary": rel}),
                "dimensions": room.dimensions.model_copy(
                    update={"area": _r(shape.area), "perimeter": _r(shape.length)}
                ),
            }
        )

    def slab(
        self, slab: Slab, ta: float, tb: float, level: int, out: dict[uuid.UUID, Element | None]
    ) -> None:
        """The ground slab, and the floor of every storey the projection rises through."""
        kind = slab.properties.slab_kind
        if not ((level == 0 and kind == SlabKind.GROUND) or (level > 0 and kind == SlabKind.FLOOR)):
            return
        pts = to_absolute(slab.properties.outline, slab.position, slab.rotation)
        face = self.half
        if not any(abs(self.k(p) - face) < TOL for p in pts):
            return
        a, b = self.at(ta - self.half, 0), self.at(tb + self.half, self.d + self.half)
        holes = [to_absolute(h, slab.position, slab.rotation) for h in slab.properties.holes]
        grown = ShapelyPolygon(pts).union(
            box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        )
        if grown.geom_type != "Polygon":
            raise _RefusedError(f"{slab.name} would split")
        simple = grown.simplify(0.0005)
        if not isinstance(simple, ShapelyPolygon):
            raise _RefusedError("the outline would not stay one polygon")
        grown = orient(simple, 1.0)
        coords = [(_r(x), _r(y)) for x, y in grown.exterior.coords[:-1]]
        ox, oy = min(x for x, _ in coords), min(y for _, y in coords)
        rel = [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in coords]
        hole_rel = [[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in h] for h in holes]
        area = ShapelyPolygon(
            [(v.x, v.y) for v in rel], [[(v.x, v.y) for v in h] for h in hole_rel]
        ).area
        out[slab.id] = slab.model_copy(
            update={
                "position": slab.position.model_copy(update={"x": ox, "y": oy}),
                "properties": slab.properties.model_copy(
                    update={"outline": rel, "holes": hole_rel}
                ),
                "dimensions": slab.dimensions.model_copy(update={"area": _r(area)}),
            }
        )

    def moved_canopies(self, ta: float, tb: float, out: dict[uuid.UUID, Element | None]) -> None:
        """An entrance canopy hung on the stretch moves out with it."""
        lv = self.model.levels[0].id
        for e in self.model.elements:
            if not isinstance(e, Slab) or e.level_id != lv:
                continue
            if e.properties.slab_kind != SlabKind.CANOPY:
                continue
            pts = to_absolute(e.properties.outline, e.position, e.rotation)
            ts = [self.t(p) for p in pts]
            if min(ts) >= ta - TOL and max(ts) <= tb + TOL and all(self.k(p) > 0 for p in pts):
                x, y = e.position.x + self.nx * self.d, e.position.y + self.ny * self.d
                out[e.id] = e.model_copy(
                    update={"position": e.position.model_copy(update={"x": _r(x), "y": _r(y)})}
                )
            elif any(ta - TOL < t < tb + TOL for t in ts):
                # Half on the stretch: it would hang in the air; left out (and noted).
                out[e.id] = None
                self.dropped_canopies += 1

    def placeholder_roof(self, roof_id: uuid.UUID, level: int) -> Roof:
        """A flat stand-in that `roofs._rebuild` shapes from the walls that carry it."""
        a, b = self.at(0, 0), self.at(1, 1)
        x0, y0 = min(a[0], b[0]), min(a[1], b[1])
        return Roof(
            id=roof_id,
            name=f"Projection roof {self.n}",
            layer=Layer.ARCHITECTURE,
            level_id=self.model.levels[level].id,
            position=Vec3(x=x0, y=y0, z=0.0),
            rotation=Rotation(),
            material_id=self.cfg.roof_materials[RoofType.FLAT],
            relationships=[],
            origin=Origin.GENERATED,
            semantic_key=f"roof:projection:{self.n}",
            dimensions=RoofDimensions(thickness=self.cfg.roof_thickness, overhang=0.0),
            properties=RoofProperties(
                roof_type=RoofType.FLAT,
                outline=[Vec2(x=0, y=0), Vec2(x=1, y=0), Vec2(x=1, y=1), Vec2(x=0, y=1)],
                pitch_deg=0.0,
                ridge_axis="x",
                parapet_height=0.0,
            ),
        )


def _rebound(elements: list[Element], walls: set[uuid.UUID]) -> list[Element]:
    """The `bounds` relationships of the walls that changed, from the final room outlines: a
    wall bounds every room on its level with an outline edge along its axis."""
    rooms = [
        (
            e,
            [
                (float(x), float(y))
                for x, y in to_absolute(e.properties.boundary, e.position, e.rotation)
            ],
        )
        for e in elements
        if isinstance(e, Room)
    ]
    out: list[Element] = []
    for e in elements:
        if isinstance(e, Wall) and e.id in walls:
            axis = wall_axis(e)
            bounded = sorted(
                (
                    room.id
                    for room, ring in rooms
                    if room.level_id == e.level_id
                    and max(
                        (segment_overlap_length(axis, edge) for edge in polygon_edges(ring)),
                        default=0.0,
                    )
                    > 1e-3
                ),
                key=str,
            )
            rels = [r for r in e.relationships if r.kind != RelationshipKind.BOUNDS] + [
                Relationship(kind=RelationshipKind.BOUNDS, target_id=rid) for rid in bounded
            ]
            e = e.model_copy(update={"relationships": rels})
        out.append(e)
    return out


def _outward(w: Wall) -> Pt:
    """Outward normal of an exterior wall (its right side), snapped to an axis."""
    nx, ny = math.sin(w.rotation.z), -math.cos(w.rotation.z)
    if abs(nx) > abs(ny):
        return (1.0 if nx > 0 else -1.0, 0.0)
    return (0.0, 1.0 if ny > 0 else -1.0)
