"""Geometric invariants of a BuildingModel (Phase 3.5 K2.5, docs/building-model.md §4.1).

Pure geometry on the model as stored: hosting and placement of openings, walls, room
boundaries against walls, relationships against geometry, levels and stairs, slabs, roofs, and
whether the fixed dimensions of component types fit their hosts. Nothing here consults
architectural knowledge or a rules profile (enforceable minimums stay in rules/), and nothing
is corrected: every violation is reported with the constraint it breaks
(building/constraints.py) and the model is left as it is.

Tolerances are those of building/geometry.py. Two sampling distances are used to ask "which
room is there?" next to a door or a flight; they are probes, not requirements.
"""

import itertools
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence

from shapely import LineString, unary_union
from shapely import Point as ShapelyPoint
from shapely import Polygon as ShapelyPolygon
from shapely.geometry.base import BaseGeometry

from app.modules.building.axes import derive_axes
from app.modules.building.constraints import CONSTRAINTS
from app.modules.building.elements import (
    Column,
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
from app.modules.building.enums import (
    DoorKind,
    RelationshipKind,
    RoofType,
    SlabKind,
    WallKind,
    Zone,
)
from app.modules.building.geometry import (
    DERIVED_TOLERANCE,
    OVERLAP_AREA_TOLERANCE,
    Point,
    WallFrame,
    abutting_sides,
    gable_end,
    ground_depth,
    is_axis_aligned,
    is_untilted,
    polygon_edges,
    railing_line,
    roof_underside,
    segment_overlap_length,
    shared_boundary_length,
    signed_area,
    stair_arrival,
    stair_high_regions,
    stair_region,
    stair_start,
    to_absolute,
    wall_axis,
    wall_frame,
)
from app.modules.building.hosting import junction_zones, opening_rise, opening_span, overlap
from app.modules.building.issues import Issue, Measure
from app.modules.building.model import BuildingModel, Level
from app.modules.building.primitives import EPS, Rotation, Vec2
from app.modules.building.types import DoorTypeParams

DOOR_SIDE_PROBE = 0.01  # m off the wall axis: which room lies on each side of a door
STAIR_END_PROBE = 0.1  # m beyond each end of a flight: where it is entered and left

# kind -> (allowed source element types, allowed target element types); docs/building-model.md
# §3.4. MEP kinds are reserved until their element types exist (Phase 6).
RELATIONSHIP_ENDS: dict[RelationshipKind, tuple[frozenset[str], frozenset[str]]] = {
    RelationshipKind.HOSTED_BY: (frozenset({"door", "window"}), frozenset({"wall", "roof"})),
    RelationshipKind.BOUNDS: (frozenset({"wall"}), frozenset({"room"})),
    RelationshipKind.ADJACENT_TO: (frozenset({"room"}), frozenset({"room"})),
    RelationshipKind.CONNECTS: (frozenset({"door"}), frozenset({"room"})),
    RelationshipKind.SUPPORTS: (frozenset({"wall", "column"}), frozenset({"slab", "roof"})),
    RelationshipKind.LOCATED_IN: (
        frozenset({"furniture", "stair", "railing"}),
        frozenset({"room"}),
    ),
}


def _poly(points: Sequence[Point], holes: Sequence[Sequence[Point]] = ()) -> ShapelyPolygon | None:
    """A valid shapely polygon, or None (invalid polygons are reported by validation.py)."""
    if len(points) < 3 or signed_area(points) <= EPS:
        return None
    poly = ShapelyPolygon(points, list(holes))
    return poly if poly.is_valid else None


class _GeometryChecker:
    def __init__(self, model: BuildingModel) -> None:
        self.model = model
        self.issues: list[Issue] = []
        self.index = {el.id: i for i, el in enumerate(model.elements)}
        self.by_id: dict[uuid.UUID, Element] = {el.id: el for el in model.elements}
        self.levels: dict[uuid.UUID, Level] = {lvl.id: lvl for lvl in model.levels}
        self.all_walls = [el for el in model.elements if isinstance(el, Wall)]
        self.frames: dict[uuid.UUID, WallFrame] = {w.id: wall_frame(w) for w in self.all_walls}
        self.bodies: dict[uuid.UUID, ShapelyPolygon] = {
            w.id: ShapelyPolygon(self.frames[w.id].footprint()) for w in self.all_walls
        }
        # Columns (1.4.0) bear like walls: their footprint is their body.
        self.columns = [el for el in model.elements if isinstance(el, Column)]
        for c in self.columns:
            hw, hd = c.dimensions.width / 2, c.dimensions.depth / 2
            corners = [(-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)]
            self.bodies[c.id] = ShapelyPolygon(
                to_absolute([Vec2(x=x, y=y) for x, y in corners], c.position, c.rotation)
            )
        self.room_polys: dict[uuid.UUID, tuple[Room, ShapelyPolygon]] = {}
        for el in model.elements:
            if isinstance(el, Room):
                poly = _poly(to_absolute(el.properties.boundary, el.position, el.rotation))
                if poly is not None:
                    self.room_polys[el.id] = (el, poly)
        self.slab_polys: dict[uuid.UUID, tuple[Slab, ShapelyPolygon]] = {}
        # Entrance canopies (1.3.0) hang above the floor: never part of a level's floor slabs.
        self.canopy_polys: dict[uuid.UUID, tuple[Slab, ShapelyPolygon]] = {}
        for el in model.elements:
            if isinstance(el, Slab):
                outline = to_absolute(el.properties.outline, el.position, el.rotation)
                holes = [to_absolute(h, el.position, el.rotation) for h in el.properties.holes]
                poly = _poly(outline, holes)
                if poly is None:
                    continue
                if el.properties.slab_kind == SlabKind.CANOPY:
                    self.canopy_polys[el.id] = (el, poly)
                else:
                    self.slab_polys[el.id] = (el, poly)
        self.types = {t.id: t for t in model.types}

    # --- helpers --------------------------------------------------------------------------

    def add(
        self,
        constraint: str,
        el: Element | None,
        message: str,
        *,
        path: str | None = None,
        related: Iterable[uuid.UUID] = (),
        measure: Measure | None = None,
    ) -> None:
        c = CONSTRAINTS[constraint]
        if path is None:
            path = f"/elements/{self.index[el.id]}" if el is not None else ""
        self.issues.append(
            Issue(
                severity=c.severity,
                code=c.code,
                path=path,
                message=message,
                element_id=el.id if el is not None else None,
                constraint=c.id,
                related_ids=list(related),
                measure=measure,
            )
        )

    def path(self, el: Element, suffix: str) -> str:
        return f"/elements/{self.index[el.id]}{suffix}"

    def walls_on(self, level_id: uuid.UUID | None) -> list[Wall]:
        return [w for w in self.all_walls if w.level_id == level_id]

    def rooms_on(self, level_id: uuid.UUID | None) -> list[tuple[Room, ShapelyPolygon]]:
        return [(r, p) for r, p in self.room_polys.values() if r.level_id == level_id]

    def slabs_on(self, level_id: uuid.UUID | None) -> list[tuple[Slab, ShapelyPolygon]]:
        return [(s, p) for s, p in self.slab_polys.values() if s.level_id == level_id]

    def rooms_at(self, level_id: uuid.UUID | None, p: Point) -> list[Room]:
        pt = ShapelyPoint(p)
        return [r for r, poly in self.rooms_on(level_id) if poly.distance(pt) <= EPS]

    def elevation(self, level_id: uuid.UUID | None) -> float | None:
        level = self.levels.get(level_id) if level_id is not None else None
        return level.elevation if level is not None else None

    def host_of(self, el: Door | Window) -> Wall | None:
        hosts = [r.target_id for r in el.relationships if r.kind == RelationshipKind.HOSTED_BY]
        host = self.by_id.get(hosts[0]) if len(hosts) == 1 else None
        return host if isinstance(host, Wall) else None

    # --- 1. hosting and openings ----------------------------------------------------------

    def openings(self) -> None:
        by_host: dict[uuid.UUID, list[Door | Window]] = defaultdict(list)
        zones: dict[uuid.UUID, list[tuple[float, float]]] = {}
        for el in self.model.elements:
            if not isinstance(el, Door | Window):
                continue
            hosts = [r for r in el.relationships if r.kind == RelationshipKind.HOSTED_BY]
            kind = el.type
            if not hosts:
                self.add(
                    "host.exists",
                    el,
                    f"{el.name}: a {kind} needs a host wall (hosted_by relationship)",
                    path=self.path(el, "/relationships"),
                )
                continue
            if len(hosts) > 1:
                self.add(
                    "host.unique",
                    el,
                    f"{el.name} names {len(hosts)} hosts; a {kind} has exactly one",
                    path=self.path(el, "/relationships"),
                    related=[h.target_id for h in hosts],
                )
                continue
            host = self.by_id.get(hosts[0].target_id)
            if host is None:
                self.add(
                    "host.exists",
                    el,
                    f"{el.name}: host {hosts[0].target_id} does not exist",
                    path=self.path(el, "/relationships"),
                )
                continue
            if isinstance(el, Window) and isinstance(host, Roof):
                self._in_gable(el, host)
                continue
            if not isinstance(host, Wall):
                self.add(
                    "host.is_wall",
                    el,
                    f"{el.name} is hosted by {host.name}, a {host.type}; only walls host a {kind}",
                    path=self.path(el, "/relationships"),
                    related=[host.id],
                )
                continue
            by_host[host.id].append(el)
            self._placement(el, host)
            if isinstance(el, Window) and el.properties.gable_end is not None:
                self.add(
                    "window.in_gable",
                    el,
                    f"{el.name} names a gable but is hosted by {host.name}, a wall",
                    path=self.path(el, "/properties/gable_end"),
                    related=[host.id],
                )
            if host.id not in zones:
                frame = self.frames[host.id]
                zones[host.id] = junction_zones(
                    wall_axis(host),
                    (frame.v0, frame.v1),
                    [
                        (wall_axis(w), w.dimensions.thickness)
                        for w in self.walls_on(host.level_id)
                        if w.id != host.id
                    ],
                )
            span = opening_span(el)
            for lo, hi in zones[host.id]:
                inside = overlap(span, (lo, hi))
                if inside > EPS:
                    self.add(
                        "opening.clear_of_junctions",
                        el,
                        f"{el.name} reaches {inside:.3f} m into the junction of {host.name} with "
                        f"another wall ({lo:.3f}-{hi:.3f} m along the wall)",
                        path=self.path(el, "/position/x"),
                        related=[host.id],
                        measure=Measure(
                            quantity="junction_overlap",
                            actual=round(inside, 4),
                            limit=0.0,
                            unit="m",
                        ),
                    )
        for wall_id, items in by_host.items():
            items.sort(key=lambda o: (o.position.x, str(o.id)))
            for a, b in itertools.combinations(items, 2):
                shared = overlap(opening_span(a), opening_span(b))
                if shared > EPS and overlap(opening_rise(a), opening_rise(b)) > EPS:
                    self.add(
                        "opening.no_overlap",
                        b,
                        f"{a.name} and {b.name} overlap by {shared:.3f} m in "
                        f"{self.by_id[wall_id].name}",
                        path=self.path(b, "/position"),
                        related=[a.id, wall_id],
                        measure=Measure(
                            quantity="opening_overlap", actual=round(shared, 4), limit=0.0, unit="m"
                        ),
                    )

    def _in_gable(self, win: Window, roof: Roof) -> None:
        end = win.properties.gable_end
        gable = gable_end(roof, end) if end is not None else None
        a, b = opening_span(win)
        low, high = opening_rise(win)
        why = None
        if gable is None:
            why = "names no gable of it"
        elif (
            win.level_id != roof.level_id or abs(win.position.y) > EPS or win.rotation != Rotation()
        ):
            why = "is not placed in the gable's plane"
        elif low < gable.headroom(gable.overhang) - EPS:
            why = "starts below the gable, in the wall"
        elif min(gable.headroom(a), gable.headroom(b)) < high - EPS:
            why = "reaches through the roof"
        elif any(
            isinstance(o, Window)
            and o.id != win.id
            and o.properties.gable_end == end
            and any(r.target_id == roof.id for r in o.relationships)
            and overlap((a, b), opening_span(o)) > EPS
            for o in self.model.elements
        ):
            why = "overlaps another window there"
        if why is not None:
            self.add(
                "window.in_gable",
                win,
                f"{win.name}, hosted by {roof.name}, {why}",
                path=self.path(win, "/position"),
                related=[roof.id],
            )

    def _placement(self, el: Door | Window, host: Wall) -> None:
        length, height = host.dimensions.length, host.dimensions.height
        if host.level_id != el.level_id:
            self.add(
                "host.same_level",
                el,
                f"{el.name} is not on the level of its host {host.name}",
                path=self.path(el, "/level_id"),
                related=[host.id],
            )
        r = el.rotation
        off_axis = abs(el.position.y) > EPS or max(abs(r.x), abs(r.y), abs(r.z)) > EPS
        if off_axis or (isinstance(el, Door) and abs(el.position.z) > EPS):
            self.add(
                "host.local_position",
                el,
                f"{el.name} is not placed in {host.name}'s wall coordinates "
                "(position.y and rotation must be 0; a door's position.z is 0)",
                path=self.path(el, "/position"),
                related=[host.id],
            )
        u0, u1 = opening_span(el)
        z0, z1 = opening_rise(el)
        if u0 < -EPS:
            self.add(
                "opening.within_length",
                el,
                f"{el.name} starts {-u0:.3f} m before the start of {host.name}",
                path=self.path(el, "/position/x"),
                related=[host.id],
                measure=Measure(quantity="opening_start", actual=u0, limit=0.0, unit="m"),
            )
        if u1 > length + EPS:
            self.add(
                "opening.within_length",
                el,
                f"{el.name} extends {u1 - length:.3f} m beyond the end of {host.name} "
                f"({u1:.3f} m of a {length:.3f} m wall)",
                path=self.path(el, "/dimensions/width"),
                related=[host.id],
                measure=Measure(
                    quantity="opening_end", actual=round(u1, 4), limit=length, unit="m"
                ),
            )
        if z0 < -EPS:
            self.add(
                "opening.above_base",
                el,
                f"{el.name} starts {-z0:.3f} m below the base of {host.name}",
                path=self.path(el, "/position/z"),
                related=[host.id],
                measure=Measure(quantity="opening_sill", actual=z0, limit=0.0, unit="m"),
            )
        if z1 > height + EPS:
            self.add(
                "opening.within_height",
                el,
                f"{el.name} reaches {z1:.3f} m, {host.name} is {height:.3f} m high",
                path=self.path(el, "/dimensions/height"),
                related=[host.id],
                measure=Measure(
                    quantity="opening_top", actual=round(z1, 4), limit=height, unit="m"
                ),
            )
        if isinstance(el, Door) and el.dimensions.thickness > host.dimensions.thickness + EPS:
            self.add(
                "opening.within_thickness",
                el,
                f"{el.name} is {el.dimensions.thickness:.3f} m thick, {host.name} only "
                f"{host.dimensions.thickness:.3f} m",
                path=self.path(el, "/dimensions/thickness"),
                related=[host.id],
                measure=Measure(
                    quantity="door_thickness",
                    actual=el.dimensions.thickness,
                    limit=host.dimensions.thickness,
                    unit="m",
                ),
            )
        t = self.types.get(el.type_ref) if el.type_ref else None
        if t is not None and isinstance(t.params, DoorTypeParams) and isinstance(el, Door):
            p = t.params
            for field, fixed, limit in (
                ("height", p.height, height),
                ("thickness", p.thickness, host.dimensions.thickness),
            ):
                if fixed > limit + EPS:
                    self.add(
                        "type.fits_host",
                        el,
                        f"{el.name}: its type {t.id} fixes the {field} at {fixed:.3f} m, which "
                        f"{host.name} ({limit:.3f} m) cannot accommodate",
                        path=self.path(el, "/type_ref"),
                        related=[host.id],
                        measure=Measure(
                            quantity=f"type_{field}", actual=fixed, limit=limit, unit="m"
                        ),
                    )

    # --- 2. walls -------------------------------------------------------------------------

    def walls(self) -> None:
        for w in self.all_walls:
            level = self.levels.get(w.level_id) if w.level_id else None
            top = w.position.z + w.dimensions.height  # a sunken garage's walls start lower
            if level and top > level.height + EPS:
                self.add(
                    "wall.within_level_height",
                    w,
                    f"{w.name} reaches {top:.3f} m, higher than its level ({level.height:.3f} m)",
                    path=self.path(w, "/dimensions/height"),
                    measure=Measure(
                        quantity="wall_height",
                        actual=top,
                        limit=level.height,
                        unit="m",
                    ),
                )
            if not is_untilted(w.rotation) or not is_axis_aligned(w.rotation.z):
                self.add(
                    "wall.orientation",
                    w,
                    f"{w.name} must be vertical and run along x or y",
                    path=self.path(w, "/rotation"),
                )
        by_id = {w.id: w for w in self.all_walls}
        for axis in derive_axes(self.model):
            members = [by_id[i] for i in axis.wall_ids]
            for a, b in itertools.combinations(members, 2):
                if a.level_id != b.level_id:
                    continue
                shared = segment_overlap_length(wall_axis(a), wall_axis(b))
                if shared > EPS:
                    self.add(
                        "wall.no_overlap",
                        b,
                        f"{a.name} and {b.name} overlap by {shared:.3f} m along axis {axis.key}",
                        related=[a.id],
                        measure=Measure(
                            quantity="wall_overlap", actual=round(shared, 4), limit=0.0, unit="m"
                        ),
                    )
        for w in self.all_walls:
            if w.properties.wall_kind == WallKind.EXTERIOR:
                self._connected(w)
        self._on_slabs()

    def _connected(self, w: Wall) -> None:
        others = [o for o in self.walls_on(w.level_id) if o.id != w.id]
        for label, p in zip(("start", "end"), wall_axis(w), strict=True):
            joined = False
            for o in others:
                f = self.frames[o.id]
                u, v = f.local(p)
                if -EPS <= u <= f.length + EPS and f.v0 - EPS <= v <= f.v1 + EPS:
                    joined = True
                    break
            if not joined:
                self.add(
                    "wall.connected",
                    w,
                    f"The {label} of exterior wall {w.name} meets no other wall "
                    "(the envelope is open)",
                    path=self.path(w, "/position" if label == "start" else "/dimensions/length"),
                )

    def _on_slabs(self) -> None:
        support: dict[uuid.UUID | None, BaseGeometry] = {}
        for w in self.all_walls:
            if w.level_id not in support:
                support[w.level_id] = unary_union([p for _, p in self.slabs_on(w.level_id)])
            missing = self.bodies[w.id].difference(support[w.level_id]).area
            if missing > OVERLAP_AREA_TOLERANCE:
                self.add(
                    "wall.on_slab",
                    w,
                    f"{missing:.2f} m² of {w.name}'s footprint is not on a slab of its level",
                    path=self.path(w, "/position"),
                    measure=Measure(
                        quantity="unsupported_area", actual=round(missing, 4), limit=0.0, unit="m2"
                    ),
                )

    # --- 3. rooms, doors and relationships ------------------------------------------------

    def rooms(self) -> None:
        levels = {r.level_id for r, _ in self.room_polys.values()}
        for level_id in sorted(levels, key=str):
            rooms = self.rooms_on(level_id)
            walls = self.walls_on(level_id)
            bodies = unary_union([self.bodies[w.id] for w in walls]).buffer(EPS)
            holes = [
                LineString(list(ring.coords))
                for _, p in self.slabs_on(level_id)
                for ring in p.interiors
            ]
            base = unary_union([bodies, *[h.buffer(EPS) for h in holes]])
            indoor = [(r, p) for r, p in rooms if r.properties.zone != Zone.EXTERIOR]
            for room, poly in rooms:
                if room.properties.zone == Zone.EXTERIOR:
                    touching = poly.buffer(EPS).intersects(bodies) or any(
                        poly.buffer(EPS).intersects(p) for r, p in indoor if r.id != room.id
                    )
                    if not touching:
                        self.add(
                            "room.attached",
                            room,
                            f"{room.name} touches neither a wall nor an indoor room",
                        )
                    continue
                self._enclosed(room, poly, base, rooms)
                inner = poly.buffer(-EPS)
                for w in walls:
                    crossing = LineString(wall_axis(w)).intersection(inner).length
                    if crossing > EPS:
                        self.add(
                            "room.not_crossed",
                            room,
                            f"{w.name} runs {crossing:.3f} m through the inside of {room.name}",
                            path=self.path(room, "/properties/boundary"),
                            related=[w.id],
                            measure=Measure(
                                quantity="wall_inside_room",
                                actual=round(crossing, 4),
                                limit=0.0,
                                unit="m",
                            ),
                        )

    def _enclosed(
        self,
        room: Room,
        poly: ShapelyPolygon,
        base: BaseGeometry,
        rooms: list[tuple[Room, ShapelyPolygon]],
    ) -> None:
        others = [p.exterior.buffer(EPS) for r, p in rooms if r.id != room.id]
        coords = [(float(x), float(y)) for x, y in list(poly.exterior.coords)[:-1]]
        for a, b in polygon_edges(coords):
            rest = LineString([a, b]).difference(base)
            if rest.length > EPS:
                rest = rest.difference(unary_union([o for o in others if o.intersects(rest)]))
            if rest.length > EPS:
                x, y = rest.representative_point().coords[0]
                self.add(
                    "room.enclosed",
                    room,
                    f"{room.name}: {rest.length:.3f} m of its boundary near ({x:.2f}, {y:.2f}) "
                    "runs along no wall, room or slab opening",
                    path=self.path(room, "/properties/boundary"),
                    measure=Measure(
                        quantity="open_boundary", actual=round(rest.length, 4), limit=0.0, unit="m"
                    ),
                )

    def doors(self) -> None:
        for el in self.model.elements:
            if not isinstance(el, Door):
                continue
            host = self.host_of(el)
            if host is None:
                continue
            left, right = self.door_sides(el, host)
            exterior = host.properties.wall_kind == WallKind.EXTERIOR
            if (exterior and not (left or right)) or (not exterior and not (left and right)):
                side = "either side" if not (left or right) else "one side"
                self.add(
                    "door.opens_to_rooms",
                    el,
                    f"{el.name} in {host.name} opens to no room on {side}",
                    related=[host.id],
                )

    def door_sides(self, door: Door, host: Wall) -> tuple[list[Room], list[Room]]:
        f = self.frames[host.id]
        u = door.position.x + door.dimensions.width / 2
        left = f.v1 + DOOR_SIDE_PROBE if f.v1 > 0 else DOOR_SIDE_PROBE
        right = f.v0 - DOOR_SIDE_PROBE if f.v0 < 0 else -DOOR_SIDE_PROBE
        # Room boundaries run on wall axes, so probing just off the axis suffices; probing past
        # the faces as well keeps the answer right for off-centre (left/right aligned) walls.
        probes_left = [f.at(u, DOOR_SIDE_PROBE), f.at(u, left)]
        probes_right = [f.at(u, -DOOR_SIDE_PROBE), f.at(u, right)]

        def found(points: list[Point]) -> list[Room]:
            seen: dict[uuid.UUID, Room] = {}
            for p in points:
                for r in self.rooms_at(host.level_id, p):
                    seen[r.id] = r
            return [seen[k] for k in sorted(seen, key=str)]

        return found(probes_left), found(probes_right)

    def relationships(self) -> None:
        for el in self.model.elements:
            for j, rel in enumerate(el.relationships):
                target = self.by_id.get(rel.target_id)
                if target is None:
                    continue  # DANGLING_RELATIONSHIP (validation.py)
                ends = RELATIONSHIP_ENDS.get(rel.kind)
                path = self.path(el, f"/relationships/{j}")
                if ends is None:
                    self.add(
                        "relationship.kinds",
                        el,
                        f"{el.name}: {rel.kind} is reserved for MEP elements (Phase 6)",
                        path=path,
                        related=[target.id],
                    )
                    continue
                sources, targets = ends
                if el.type not in sources or (
                    target.type not in targets and rel.kind != RelationshipKind.HOSTED_BY
                ):
                    self.add(
                        "relationship.kinds",
                        el,
                        f"{el.name}: {rel.kind} cannot join a {el.type} to a {target.type}",
                        path=path,
                        related=[target.id],
                    )
                    continue
                reason = self._relationship_geometry(el, rel.kind, target)
                if reason is not None:
                    self.add(
                        "relationship.geometry",
                        el,
                        f"{el.name} {rel.kind} {target.name}, but {reason}",
                        path=path,
                        related=[target.id],
                    )

    def _relationship_geometry(
        self, el: Element, kind: RelationshipKind, target: Element
    ) -> str | None:
        room_entry = self.room_polys.get(target.id)
        if kind not in (
            RelationshipKind.BOUNDS,
            RelationshipKind.ADJACENT_TO,
            RelationshipKind.CONNECTS,
            RelationshipKind.LOCATED_IN,
        ):
            return None
        if room_entry is None:
            return None  # invalid room polygon: reported by validation.py
        room, poly = room_entry
        if room.level_id != el.level_id:
            return "they are on different levels"
        ring = [(float(x), float(y)) for x, y in list(poly.exterior.coords)[:-1]]
        if isinstance(el, Wall) and kind == RelationshipKind.BOUNDS:
            along = max(
                (segment_overlap_length(wall_axis(el), e) for e in polygon_edges(ring)),
                default=0.0,
            )
            return None if along > EPS else "the wall does not run along the room's boundary"
        if isinstance(el, Room) and kind == RelationshipKind.ADJACENT_TO:
            own = self.room_polys.get(el.id)
            if own is None:
                return None
            own_ring = [(float(x), float(y)) for x, y in list(own[1].exterior.coords)[:-1]]
            shared = shared_boundary_length(own_ring, ring)
            return None if shared > EPS else "the rooms share no boundary"
        if isinstance(el, Door) and kind == RelationshipKind.CONNECTS:
            host = self.host_of(el)
            if host is None:
                return None
            left, right = self.door_sides(el, host)
            f = self.frames[host.id]
            u0, u1 = opening_span(el)
            span = (f.at(u0), f.at(u1))
            along = max((segment_overlap_length(span, e) for e in polygon_edges(ring)), default=0.0)
            if room in left + right or along > EPS:
                return None
            return "the door does not open into that room"
        if isinstance(el, Furniture):
            inside = poly.buffer(EPS).covers(ShapelyPoint(el.position.x, el.position.y))
            return None if inside else "its base centre is outside the room"
        if isinstance(el, Stair):
            region = ShapelyPolygon(stair_region(el))
            inside = region.intersection(poly).area > OVERLAP_AREA_TOLERANCE
            return None if inside else "the flight does not stand in the room"
        if isinstance(el, Railing):
            (sx, sy), (ex, ey) = railing_line(el)
            inside = LineString([(sx, sy), (ex, ey)]).intersection(poly.buffer(EPS)).length > EPS
            return None if inside else "the railing does not run in the room"
        return None

    # --- 4. levels and stairs -------------------------------------------------------------

    def levels_and_stairs(self) -> None:
        ordered = sorted(enumerate(self.model.levels), key=lambda iv: iv[1].index)
        for n, (i, lvl) in enumerate(ordered):
            expected = 0.0 if n == 0 else ordered[n - 1][1].elevation + ordered[n - 1][1].height
            if abs(lvl.elevation - expected) > DERIVED_TOLERANCE:
                below = "" if n == 0 else f" ({ordered[n - 1][1].name} ends at {expected:.3f} m)"
                self.add(
                    "level.stacking",
                    None,
                    f"{lvl.name} is at {lvl.elevation:.3f} m, expected {expected:.3f} m{below}",
                    path=f"/levels/{i}/elevation",
                    measure=Measure(
                        quantity="level_elevation",
                        actual=lvl.elevation,
                        limit=round(expected, 4),
                        unit="m",
                    ),
                )
        for el in self.model.elements:
            if isinstance(el, Stair):
                self._stair(el)

    def _outside_stair(self, stair: Stair, region: ShapelyPolygon) -> None:
        depth = ground_depth(self.model.elements)
        on = ShapelyPoint(stair_arrival(stair, STAIR_END_PROBE))
        slabs = self.slabs_on(stair.level_id)
        why = None
        if stair.properties.from_level_id != stair.properties.to_level_id:
            why = "names two levels"
        elif abs(stair.dimensions.rise_total - depth) > DERIVED_TOLERANCE or (
            abs(stair.position.z + depth) > DERIVED_TOLERANCE
        ):
            why = f"does not climb from the ground, {depth:.2f} m below the floor"
        elif not any(s.properties.base is not None and p.covers(on) for s, p in slabs):
            why = "arrives on no ground slab with a base"
        elif sum(region.intersection(p).area for _, p in slabs) > OVERLAP_AREA_TOLERANCE:
            why = "runs into a ground slab"
        elif (
            sum(region.intersection(self.bodies[w.id]).area for w in self.walls_on(stair.level_id))
            > OVERLAP_AREA_TOLERANCE
        ):
            why = "runs into a wall"
        if why is not None:
            self.add(
                "stair.outside", stair, f"{stair.name} {why}", path=self.path(stair, "/position")
            )

    def _stair(self, stair: Stair) -> None:
        if not is_untilted(stair.rotation) or not is_axis_aligned(stair.rotation.z):
            self.add(
                "stair.orientation",
                stair,
                f"{stair.name} must be untilted and run along x or y",
                path=self.path(stair, "/rotation"),
            )
            return
        region = ShapelyPolygon(stair_region(stair))
        if stair.properties.outside:
            self._outside_stair(stair, region)
            return
        rooms = self.rooms_on(stair.level_id)
        outside = region.difference(unary_union([p for _, p in rooms]).buffer(EPS)).area
        if outside > OVERLAP_AREA_TOLERANCE:
            self.add(
                "stair.in_rooms",
                stair,
                f"{outside:.2f} m² of {stair.name} lies outside the rooms of its level",
                path=self.path(stair, "/position"),
                measure=Measure(
                    quantity="area_outside_rooms", actual=round(outside, 4), limit=0.0, unit="m2"
                ),
            )
        for w in self.walls_on(stair.level_id):
            clash = region.intersection(self.bodies[w.id]).area
            if clash > OVERLAP_AREA_TOLERANCE:
                self.add(
                    "stair.clear_of_walls",
                    stair,
                    f"{stair.name} cuts {clash:.2f} m² into {w.name}",
                    path=self.path(stair, "/position"),
                    related=[w.id],
                    measure=Measure(
                        quantity="wall_intersection", actual=round(clash, 4), limit=0.0, unit="m2"
                    ),
                )
        p = stair.properties
        base = self.elevation(stair.level_id)
        top = self.elevation(p.to_level_id)
        if base is None or top is None or p.from_level_id not in self.levels:
            return  # STAIR_LEVELS (validation.py)
        start = stair_start(stair, STAIR_END_PROBE)
        end = stair_arrival(stair, STAIR_END_PROBE)
        for label, level_id, point in (
            ("starts", p.from_level_id, start),
            ("arrives", p.to_level_id, end),
        ):
            if not self.rooms_at(level_id, point):
                self.add(
                    "stair.access",
                    stair,
                    f"{stair.name} {label} at ({point[0]:.2f}, {point[1]:.2f}), outside every "
                    f"room of {self.levels[level_id].name}",
                    path=self.path(stair, "/position"),
                )
        floor = base + stair.position.z
        for slab, poly in self.slabs_on(p.to_level_id):
            underside = top + slab.position.z - slab.dimensions.thickness - floor
            parts = stair_high_regions(stair, underside)
            if not parts:
                continue
            high = unary_union([ShapelyPolygon(r) for r in parts])
            clash = high.intersection(poly).area
            if clash > OVERLAP_AREA_TOLERANCE:
                self.add(
                    "stair.slab_opening",
                    stair,
                    f"{stair.name} rises through {slab.name} outside its openings "
                    f"({clash:.2f} m² of flight above the slab underside)",
                    path=self.path(stair, "/position"),
                    related=[slab.id],
                    measure=Measure(
                        quantity="flight_in_slab", actual=round(clash, 4), limit=0.0, unit="m2"
                    ),
                )

    # --- 5. slabs and roofs ---------------------------------------------------------------

    def _also_carried(self, w: Wall | Column, target: Element) -> BaseGeometry:
        """What else `w` carries, seen from above. A wall partly under an upper storey and partly
        under a lower roof (the front of a garage that reaches under the house, 1.7.0) carries
        both: each lies over its own part of the wall, and no part is left uncovered."""
        shapes: list[BaseGeometry] = []
        for rel in w.relationships:
            other = self.by_id.get(rel.target_id)
            if rel.kind != RelationshipKind.SUPPORTS or other is None or other.id == target.id:
                continue
            if isinstance(other, Slab) and other.id in self.slab_polys:
                shapes.append(ShapelyPolygon(self.slab_polys[other.id][1].exterior))
            elif isinstance(other, Roof):
                outline = _poly(
                    to_absolute(other.properties.outline, other.position, other.rotation)
                )
                if outline is not None:
                    shapes.append(outline)
        return unary_union(shapes)

    def slabs(self) -> None:
        by_level: dict[uuid.UUID | None, list[tuple[Slab, ShapelyPolygon]]] = defaultdict(list)
        for slab, poly in self.slab_polys.values():
            by_level[slab.level_id].append((slab, poly))
        depth = ground_depth(self.model.elements)
        for slab, _ in self.slab_polys.values():
            base = slab.properties.base
            if base is None:
                continue
            ground = slab.properties.slab_kind == SlabKind.GROUND and abs(slab.position.z) <= EPS
            if not ground or abs(base.height - depth) > DERIVED_TOLERANCE:
                self.add(
                    "slab.base",
                    slab,
                    f"{slab.name} has a base of {base.height:.2f} m; the ground is "
                    f"{depth:.2f} m below the floor",
                    path=self.path(slab, "/properties/base"),
                )
        for items in by_level.values():
            for (a, pa), (b, pb) in itertools.combinations(items, 2):
                shared = pa.intersection(pb).area
                if shared > OVERLAP_AREA_TOLERANCE:
                    self.add(
                        "slab.no_overlap",
                        b,
                        f"{a.name} and {b.name} overlap by {shared:.2f} m²",
                        related=[a.id],
                        measure=Measure(
                            quantity="slab_overlap", actual=round(shared, 4), limit=0.0, unit="m2"
                        ),
                    )
        for w in self.all_walls:
            top = self._wall_top(w)
            for rel in w.relationships:
                target = self.by_id.get(rel.target_id)
                if rel.kind != RelationshipKind.SUPPORTS or not isinstance(target, Slab):
                    continue
                entry = self.slab_polys.get(target.id)
                slab_z = self.elevation(target.level_id)
                if entry is None or top is None or slab_z is None:
                    continue
                shell = ShapelyPolygon(entry[1].exterior)
                body = self.bodies[w.id].difference(self._also_carried(w, target))
                outside = body.difference(shell).area
                if outside > OVERLAP_AREA_TOLERANCE:
                    self.add(
                        "support.slab",
                        target,
                        f"{w.name} supports {target.name} but {outside:.2f} m² of it lies "
                        "outside the slab",
                        related=[w.id],
                    )
                underside = slab_z + target.position.z - target.dimensions.thickness
                if abs(underside - top) > DERIVED_TOLERANCE:
                    self.add(
                        "support.slab",
                        target,
                        f"{w.name} supports {target.name} but its top ({top:.3f} m) does not "
                        f"meet the slab's underside ({underside:.3f} m)",
                        related=[w.id],
                        measure=Measure(
                            quantity="wall_top",
                            actual=round(top, 4),
                            limit=round(underside, 4),
                            unit="m",
                        ),
                    )

    def canopies(self) -> None:
        """slab.canopy: each canopy hangs from the outer face of an exterior wall of its level,
        outside the walls, over an entrance door, between the door head and the next level."""
        for canopy, poly in sorted(self.canopy_polys.values(), key=lambda c: str(c[0].id)):
            level = self.levels.get(canopy.level_id) if canopy.level_id else None
            walls = self.walls_on(canopy.level_id)
            problems: list[str] = []
            inside = sum(poly.intersection(self.bodies[w.id]).area for w in walls)
            if inside > OVERLAP_AREA_TOLERANCE:
                problems.append(f"{inside:.2f} m² of it lies inside walls")
            top = canopy.position.z
            underside = top - canopy.dimensions.thickness
            if level is not None and top > level.height + DERIVED_TOLERANCE:
                problems.append(f"its top ({top:.2f} m) is above the next level")
            served = False
            for w in walls:
                if w.properties.wall_kind != WallKind.EXTERIOR:
                    continue
                f = self.frames[w.id]
                for o in self.by_id.values():
                    if not isinstance(o, Door) or o.properties.door_kind != DoorKind.ENTRANCE:
                        continue
                    host = self.host_of(o)
                    if host is None or host.id != w.id:
                        continue
                    centre = o.position.x + o.dimensions.width / 2
                    outside = ShapelyPoint(f.at(centre, f.v0 - 0.05))
                    if poly.buffer(EPS).contains(outside):
                        served = True
                        head = o.position.z + o.dimensions.height
                        if underside < head - DERIVED_TOLERANCE:
                            problems.append(
                                f"its underside ({underside:.2f} m) is below the head of "
                                f"{o.name} ({head:.2f} m)"
                            )
            if not served:
                problems.append("it is not over an entrance door on an exterior wall")
            for problem in problems:
                self.add(
                    "slab.canopy",
                    canopy,
                    f"{canopy.name}: {problem}",
                    path=self.path(canopy, "/properties/outline"),
                )

    def _wall_top(self, w: Wall) -> float | None:
        z = self.elevation(w.level_id)
        return None if z is None else z + w.position.z + w.dimensions.height

    def _support_top(self, el: Wall | Column) -> float | None:
        if isinstance(el, Wall):
            return self._wall_top(el)
        z = self.elevation(el.level_id)
        return None if z is None else z + el.position.z + el.dimensions.height

    def _abutting_sides(
        self, roof: Roof, outline: ShapelyPolygon, supports: set[uuid.UUID]
    ) -> set[str]:
        """Sides of a roof's outline against a wall that does not support it (a lean-to, a
        terrace or wing roof against the house): there it meets the wall, no overhang."""
        others = [
            self.bodies[w.id]
            for w in self.all_walls
            if w.id not in supports and w.properties.wall_kind == WallKind.EXTERIOR
        ]
        return abutting_sides(outline.bounds, others)

    def _joined_sides(self, roof: Roof, outline: ShapelyPolygon) -> set[str]:
        """Sides of a roof's outline that lie under, inside or against another roof's outline
        over at least half their length (1.6.0, a join of two roofs of one height, e.g. the
        wings of a shell): the roof runs into or meets the other one there instead of
        overhanging."""
        x0, y0, x1, y1 = outline.bounds
        edges = {
            "west": LineString([(x0, y0), (x0, y1)]),
            "east": LineString([(x1, y0), (x1, y1)]),
            "south": LineString([(x0, y0), (x1, y0)]),
            "north": LineString([(x0, y1), (x1, y1)]),
        }
        others = [
            _poly(to_absolute(o.properties.outline, o.position, o.rotation))
            for o in self.model.elements
            if isinstance(o, Roof) and o.id != roof.id and o.properties.role is None
        ]
        shapes = [o.buffer(0.01) for o in others if o is not None]
        if not shapes:
            return set()
        cover = unary_union(shapes)
        return {s for s, e in edges.items() if e.intersection(cover).length >= 0.5 * e.length}

    def roofs(self) -> None:
        supports: dict[uuid.UUID, list[Wall | Column]] = defaultdict(list)
        bearers: list[Wall | Column] = [*self.all_walls, *self.columns]
        for w in bearers:
            for rel in w.relationships:
                if rel.kind == RelationshipKind.SUPPORTS and isinstance(
                    self.by_id.get(rel.target_id), Roof
                ):
                    supports[rel.target_id].append(w)
        for el in self.model.elements:
            if isinstance(el, Roof) and el.properties.role == "band":
                self._band(el, supports.get(el.id, []))
            elif isinstance(el, Roof):
                self._roof(el, supports.get(el.id, []))

    def _band(self, band: Roof, bearers: list[Wall | Column]) -> None:
        """A roof band (1.6.0) hangs on the outer face of exterior walls: a shed strip whose
        high side runs along their outer face, outside every wall, carried by no support."""
        pr = band.properties
        problems = []
        if pr.roof_type != RoofType.SHED or pr.high_side is None:
            problems.append("a roof band is a shed roof with a high side")
        if bearers:
            problems.append("a roof band hangs on its wall and has no supports")
        outline = _poly(to_absolute(pr.outline, band.position, band.rotation))
        if outline is not None and pr.high_side is not None:
            index = {lvl.id: lvl.index for lvl in self.model.levels}
            own = index.get(band.level_id) if band.level_id is not None else None
            walls = [
                w
                for w in self.all_walls
                if w.properties.wall_kind == WallKind.EXTERIOR
                and own is not None
                and w.level_id is not None
                and index.get(w.level_id) in (own, own + 1)
            ]
            x0, y0, x1, y1 = outline.bounds
            high = {
                "N": LineString([(x0, y1), (x1, y1)]),
                "S": LineString([(x0, y0), (x1, y0)]),
                "E": LineString([(x1, y0), (x1, y1)]),
                "W": LineString([(x0, y0), (x0, y1)]),
            }[pr.high_side]
            faces = unary_union([self.bodies[w.id].buffer(0.01) for w in walls]) if walls else None
            along = high.intersection(faces).length if faces is not None else 0.0
            # Along a wall over half its length, or 1 m where it turns a corner on a short wall.
            if along < min(0.5 * high.length, 1.0) - EPS:
                problems.append("its high side does not run along the outer face of a wall")
            inside = sum(self.bodies[w.id].intersection(outline).area for w in walls)
            if inside > OVERLAP_AREA_TOLERANCE:
                problems.append(f"it cuts {inside:.2f} m² into the walls")
        for problem in problems:
            self.add(
                "roof.band",
                band,
                f"{band.name}: {problem}",
                path=self.path(band, "/properties"),
            )

    def _roof(self, roof: Roof, walls: list[Wall | Column]) -> None:
        """`walls`: everything that supports the roof — walls and columns (1.4.0)."""
        pr = roof.properties
        flat = pr.roof_type == RoofType.FLAT
        problems = []
        if not is_untilted(roof.rotation):
            problems.append("roofs are untilted")
        if flat and pr.pitch_deg > 0:
            problems.append("a flat roof has no pitch")
        if not flat and pr.pitch_deg <= 0:
            problems.append(f"a {pr.roof_type} roof needs a pitch")
        if not flat and pr.parapet_height > 0:
            problems.append("parapets belong to flat roofs")
        shed = pr.roof_type == RoofType.SHED
        if shed and pr.high_side is None:
            problems.append("a shed roof needs its high side")
        if not shed and pr.high_side is not None:
            problems.append("only shed roofs have a high side")
        if pr.gable_end is not None and pr.roof_type != RoofType.HIP:
            problems.append("only hip roofs have a gable end")
        if pr.gable_end is not None and (pr.gable_end in ("E", "W")) != (pr.ridge_axis == "x"):
            problems.append("the ridge must run to the gable end")
        if shed and pr.high_side is not None:
            along_x = pr.high_side in ("N", "S")
            if along_x != (pr.ridge_axis == "x"):
                problems.append("the high side must run along the ridge axis")
        if pr.notches:
            xs, ys = [p.x for p in pr.outline], [p.y for p in pr.outline]
            if flat:
                problems.append("only pitched roofs are cut open for a gable or dormer")
            for n in pr.notches:
                if n.x0 >= n.x1 or n.y0 >= n.y1:
                    problems.append("a notch has no area")
                elif (
                    n.x0 < min(xs) - EPS
                    or n.y0 < min(ys) - EPS
                    or n.x1 > max(xs) + EPS
                    or n.y1 > max(ys) + EPS
                ):
                    problems.append("a notch reaches outside the outline")
        for problem in problems:
            self.add(
                "roof.shape", roof, f"{roof.name}: {problem}", path=self.path(roof, "/properties")
            )
        if not walls:
            self.add("roof.supported", roof, f"No wall supports {roof.name}")
            return
        outline = _poly(to_absolute(pr.outline, roof.position, roof.rotation))
        level_z = self.elevation(roof.level_id)
        if outline is None or level_z is None:
            return
        ids = [w.id for w in walls]
        borne = {w.id: self.bodies[w.id].difference(self._also_carried(w, roof)) for w in walls}
        for w in walls:
            outside = borne[w.id].difference(outline).area
            if outside > OVERLAP_AREA_TOLERANCE:
                self.add(
                    "roof.covers_supports",
                    roof,
                    f"{roof.name} does not cover {w.name} ({outside:.2f} m² outside the outline)",
                    path=self.path(roof, "/properties/outline"),
                    related=[w.id],
                )
        # Overhang: outline bounds minus the supporting walls' outer bounds, per side.
        bx0, by0, bx1, by1 = unary_union([borne[i] for i in ids]).bounds
        ox0, oy0, ox1, oy1 = outline.bounds
        over = roof.dimensions.overhang
        abutting = self._abutting_sides(roof, outline, set(ids))
        joined = self._joined_sides(roof, outline)
        for side, actual in (
            ("west", bx0 - ox0),
            ("south", by0 - oy0),
            ("east", ox1 - bx1),
            ("north", oy1 - by1),
        ):
            if side in abutting and actual >= -DERIVED_TOLERANCE:
                continue  # against a taller wall: no overhang on that side (1.4.0)
            if side in joined and actual >= -DERIVED_TOLERANCE:
                continue  # runs into the roof beside it (a join, 1.6.0)
            if abs(actual - over) > DERIVED_TOLERANCE:
                self.add(
                    "roof.overhang",
                    roof,
                    f"{roof.name} overhangs its walls by {actual:.3f} m on the {side}, "
                    f"declared {over:.3f} m",
                    path=self.path(roof, "/dimensions/overhang"),
                    related=ids,
                    measure=Measure(
                        quantity=f"overhang_{side}", actual=round(actual, 4), limit=over, unit="m"
                    ),
                )
        # Bearing: underside >= wall top over every wall, and = at the lowest contact.
        lowest: float | None = None
        for w in walls:
            top = self._support_top(w)
            if top is None:
                continue
            part = borne[w.id]
            if not isinstance(part, ShapelyPolygon) or part.is_empty:
                part = self.bodies[w.id]
            corners = list(part.exterior.coords)[:-1]
            under = level_z + min(roof_underside(roof, (x, y)) for x, y in corners)
            gap = under - top
            lowest = gap if lowest is None else min(lowest, gap)
            if gap < -DERIVED_TOLERANCE:
                self.add(
                    "support.roof",
                    roof,
                    f"{roof.name} cuts {-gap:.3f} m into {w.name}",
                    related=[w.id],
                    measure=Measure(quantity="roof_gap", actual=round(gap, 4), limit=0.0, unit="m"),
                )
        if lowest is not None and lowest > DERIVED_TOLERANCE:
            self.add(
                "support.roof",
                roof,
                f"{roof.name} floats {lowest:.3f} m above the walls that support it",
                related=ids,
                measure=Measure(quantity="roof_gap", actual=round(lowest, 4), limit=0.0, unit="m"),
            )


def check_geometry(model: BuildingModel) -> list[Issue]:
    """Geometric findings for `model` (errors and warnings; see building/constraints.py)."""
    checker = _GeometryChecker(model)
    checker.openings()
    checker.walls()
    checker.rooms()
    checker.doors()
    checker.relationships()
    checker.levels_and_stairs()
    checker.slabs()
    checker.canopies()
    checker.roofs()
    return checker.issues
