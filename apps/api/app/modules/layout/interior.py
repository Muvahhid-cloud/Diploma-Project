"""Rooms inside a shell (S3, docs/3d-engine.md §16.28).

The outside of a shell-first house is given: its outline, windows and doors come from the
picture. This planner divides each storey inside them. A storey gets a hall: a strip across the
house in one of two directions, with the stair beside it and a lobby to the entrance door. What
is left on both sides of the strip (and past its ends) is cut into rooms, only where no window
is hit, and every room opens to the hall. All positions are tried on a coarse grid; for each, a
small dynamic program picks the cuts and the room types that suit the areas, the daylight and the
program best. A room of the program with no good place is left out and named, never squeezed.

It never changes the outside. Pure and deterministic: no randomness, ties broken by position.
Minimum areas and widths come from the rules profile; the ideal areas and the weights below are
design preferences.
"""

import heapq
import itertools
import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Literal

import numpy as np
from shapely.geometry import LineString, box
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from app.modules.building.enums import RoomType
from app.modules.building.geometry import Point
from app.modules.layout.config import LayoutConfig
from app.modules.rules.model_checks import clear_width
from app.modules.rules.profile import BuildingRulesProfile

Bounds = tuple[float, float, float, float]
State = tuple[float, float, int]  # low and high band done to, rooms used
T = RoomType

HALL_WIDTH = 1.25  # clear of two walls, with room for a door at its end
LOBBY_WIDTH = 1.5
STEP = 0.4  # grid of hall and stair positions
BESIDE_DOOR = 0.22  # wall a door needs besides its width: half a wall at each end
THROUGH_A_ROOM = 45.0  # cost of coming into the house through a store or a kitchen
NOTCH = 0.7  # narrower corners of a room are of no use
FINISH = 40  # divisions checked for a sound hall
LONGEST = 8.0  # a room along the hall
BEAM = 24  # room choices kept per pair of cuts
CUT_STEP = 0.6  # grid of cuts between two windows
OFFER = 6  # plans handed to the builder, best first
SMALL = 80.0  # m² of a storey
KEEP = 14  # upper floors tried with a ground floor
ROUGH = (2.4, 6, 4)  # CUT_STEP, BEAM and FINISH of a quick look at a place (`_scouted`)
TRY = 48  # hall and stair positions planned in full, per direction
HALL_PART = -2  # a part of a band that joins the hall


@dataclass(frozen=True)
class Taste:
    """Preferred area range of a room, and what leaving it out costs."""

    low: float
    high: float
    missing: float


TASTE: dict[RoomType, Taste] = {
    T.LIVING: Taste(20, 42, 120),
    T.OPEN_KITCHEN_LIVING: Taste(32, 60, 120),
    T.KITCHEN: Taste(10, 22, 100),
    T.DINING: Taste(10, 20, 22),
    T.BEDROOM: Taste(11, 22, 55),
    T.BATHROOM: Taste(4.5, 9, 75),
    T.EN_SUITE: Taste(3.5, 7, 12),
    T.WC: Taste(1.6, 4.5, 25),
    T.STUDY: Taste(8, 16, 12),
    T.LAUNDRY: Taste(3.5, 8, 8),
    T.UTILITY: Taste(3.5, 8, 8),
    T.STORAGE: Taste(2, 7, 3),
    T.WALK_IN_CLOSET: Taste(2.5, 6, 3),
    T.PLANT_ROOM: Taste(3, 7, 6),
}
#: Rooms that may be one: its type and name, the rooms it stands for, and what joining costs.
JOINED: tuple[tuple[RoomType, str, tuple[RoomType, ...], float], ...] = (
    (T.KITCHEN, "Kitchen and dining", (T.KITCHEN, T.DINING), 2.0),
    (T.OPEN_KITCHEN_LIVING, "Kitchen and living", (T.KITCHEN, T.LIVING), 7.0),
    (T.OPEN_KITCHEN_LIVING, "Kitchen, dining and living", (T.KITCHEN, T.DINING, T.LIVING), 7.0),
)
JOINED_TASTE = {2: Taste(26, 44, 0), 3: Taste(30, 56, 0)}
KITCHEN_DINING = Taste(16, 30, 0)
#: A floor that asks for these and gets none of them makes no sense.
NEEDED = (T.KITCHEN, T.BEDROOM, T.BATHROOM)
#: A floor that should have such rooms and gets none of them.
NONE_AT_ALL = {T.BEDROOM: 90.0, T.BATHROOM: 60.0, T.KITCHEN: 60.0, T.LIVING: 40.0}
#: Rooms that belong side by side, and what it costs when they are not.
TOGETHER = ((T.KITCHEN, T.DINING, 9.0), (T.LIVING, T.DINING, 4.0), (T.LIVING, T.KITCHEN, 2.0))
WET = frozenset({T.BATHROOM, T.WC, T.EN_SUITE})
PUBLIC = frozenset({T.LIVING, T.KITCHEN, T.DINING, T.OPEN_KITCHEN_LIVING})
SERVICE = frozenset({T.STORAGE, T.WALK_IN_CLOSET, T.UTILITY, T.LAUNDRY, T.PLANT_ROOM})


@dataclass(frozen=True)
class Hole:
    """An opening in an outside wall: its ends on the wall axis and its glazed area."""

    a: Point
    b: Point
    kind: Literal["window", "glass_door", "entrance"]
    area: float = 0.0


@dataclass(frozen=True)
class Storey:
    outline: ShapelyPolygon  # of the house's rooms: without garages
    holes: tuple[Hole, ...]
    #: The walls to the garage, when the house has no entrance of its own: people come in there.
    way_in: tuple[tuple[Point, Point], ...] = ()


@dataclass(frozen=True)
class Want:
    key: str
    type: RoomType
    name: str
    storey: int
    path: str


@dataclass(frozen=True)
class Flight:
    """The plan size of a stair and whether one may stand at a place: `fits(rect, run)`. One that
    `turns` (two flights side by side with a landing between) arrives beside its start."""

    run: float
    width: float  # of the whole stair: both flights of one that turns
    landing: float
    fits: Callable[[Bounds, Point], bool]
    turns: bool = False


@dataclass(frozen=True)
class PlannedRoom:
    key: str
    type: RoomType
    name: str
    poly: ShapelyPolygon


@dataclass
class StoreyPlan:
    rooms: list[PlannedRoom]
    walls: list[tuple[Point, Point]]
    doors: list[tuple[str, str, Point, Point]]  # the two rooms and the wall part they share


@dataclass
class InteriorPlan:
    storeys: list[StoreyPlan]
    flight: tuple[Bounds, Point] | None  # its rectangle and the direction it climbs
    missing: list[Want] = field(default_factory=list)
    turns: bool = False  # the stair is a half turn


# --- the strip frame: u along the hall, v across it ------------------------------------------


def _flip(p: Point) -> Point:
    return (p[1], p[0])


def _flip_box(r: Bounds) -> Bounds:
    return (r[1], r[0], r[3], r[2])


def _flip_poly(p: ShapelyPolygon) -> ShapelyPolygon:
    return ShapelyPolygon([(y, x) for x, y in p.exterior.coords])


def _r(v: float) -> float:
    return round(v, 3) + 0.0


def _single(geom: BaseGeometry) -> ShapelyPolygon | None:
    """The geometry as one plain polygon, or None (empty, in parts or with a hole)."""
    if isinstance(geom, ShapelyPolygon) and not geom.is_empty and not geom.interiors:
        return geom
    parts = [
        g for g in getattr(geom, "geoms", []) if isinstance(g, ShapelyPolygon) and g.area > 1e-4
    ]
    return parts[0] if len(parts) == 1 and not parts[0].interiors else None


def _area(geom: BaseGeometry) -> float:
    return float(geom.area)


def _corners(poly: ShapelyPolygon) -> set[Point]:
    """Its real corners, without points in the middle of a straight side."""
    plain = poly.simplify(0.0005)
    if not isinstance(plain, ShapelyPolygon):
        return set()
    ring = [(_r(x), _r(y)) for x, y in plain.exterior.coords[:-1]]
    out = set()
    for n, p in enumerate(ring):
        a, b = ring[n - 1], ring[(n + 1) % len(ring)]
        straight = max(abs(a[0] - p[0]), abs(b[0] - p[0])) < 0.002
        level = max(abs(a[1] - p[1]), abs(b[1] - p[1])) < 0.002
        if not straight and not level:
            out.add(p)
    return out


def _grown(geom: BaseGeometry, by: float) -> BaseGeometry:
    """Moved out by `by` (in when negative), corners staying square."""
    with np.errstate(divide="ignore", invalid="ignore"):  # GEOS on nearly straight corners
        return geom.buffer(by, join_style="mitre")


def _surface(geom: BaseGeometry) -> BaseGeometry:
    """Its areas only: cutting shapes that share a side can leave lines behind."""
    return unary_union([g for g in getattr(geom, "geoms", [geom]) if g.area > 0])


def _narrow(geom: BaseGeometry) -> bool:
    """Whether it has a corner too narrow for anybody to use."""
    half = NOTCH / 2
    geom = geom.simplify(0.0005)
    return _area(geom) - _area(_grown(_grown(geom, -half), half)) > 0.02


@dataclass(frozen=True)
class _Place:
    """One hall position (strip frame): the strip's lower edge and the flight beside it."""

    v: float
    flight: Bounds | None = None
    up: int = 1  # +1: the flight climbs towards +u (across the hall: towards +v)
    turn: Literal["", "along", "across"] = ""  # a half turn, beside the strip or facing it
    stair: Flight | None = field(default=None, compare=False)


@dataclass(frozen=True)
class _Kind:
    """A room as the planner uses it: one of the program, or several joined."""

    type: RoomType
    name: str | None
    uses: tuple[int, ...]  # of each room type of the program
    taste: Taste
    more: float = 0.0


def _parts(kind: _Kind) -> tuple[RoomType, ...]:
    """The rooms of the program a room stands for."""
    return next((parts for _, name, parts, _ in JOINED if name == kind.name), (kind.type,))


def _kinds(types: list[RoomType], limits: list[int]) -> list[_Kind]:
    out = [_Kind(t, None, tuple(int(o == t) for o in types), TASTE[t]) for t in types]
    for kind, name, parts, more in JOINED:
        uses = tuple(int(t in parts) for t in types)
        if all(p in types for p in parts) and all(
            u <= n for u, n in zip(uses, limits, strict=True)
        ):
            taste = KITCHEN_DINING if kind == T.KITCHEN else JOINED_TASTE[len(parts)]
            out.append(_Kind(kind, name, uses, taste, more))
    return out


@dataclass(frozen=True)
class _Book:
    """Every count of rooms used, as an index: what placing one more leads to (-1: too many of
    them; kinds -1 and -2 place none), and what the rooms not placed cost."""

    kinds: list[_Kind]
    add: dict[int, list[int]]
    missing: list[float]


@lru_cache(maxsize=64)
def _book(program: tuple[tuple[RoomType, int], ...]) -> _Book:
    types, limits = [t for t, _ in program], [n for _, n in program]
    kinds = _kinds(types, limits)
    counts = list(itertools.product(*(range(n + 1) for n in limits)))
    index = {c: i for i, c in enumerate(counts)}
    add = {
        k: [index.get(tuple(a + b for a, b in zip(c, kind.uses, strict=True)), -1) for c in counts]
        for k, kind in enumerate(kinds)
    }
    add[-1] = add[HALL_PART] = list(range(len(counts)))
    missing = [
        sum(
            TASTE[t].missing * (m - n) + (NONE_AT_ALL.get(t, 0.0) if n == 0 < m else 0.0)
            for t, n, m in zip(types, c, limits, strict=True)
        )
        for c in counts
    ]
    return _Book(kinds, add, missing)


@dataclass
class _Choice:
    cost: float
    hall: ShapelyPolygon
    rooms: list[tuple[_Kind, ShapelyPolygon]]
    missing: Counter[RoomType]
    void: BaseGeometry  # the stair opening, to the axes of the walls around it
    flight: BaseGeometry  # no door opens onto it


class _Floor:
    """One storey in the strip frame, for one hall position."""

    def __init__(
        self,
        storey: Storey,
        place: _Place,
        landing: float,
        above: bool,
        profile: BuildingRulesProfile,
        config: LayoutConfig,
        rough: bool = False,
    ) -> None:
        self.s = storey
        self.cut_step, self.beam, self.finish = ROUGH if rough else (CUT_STEP, BEAM, FINISH)
        self.place = place
        self.profile = profile
        self.v0, self.v1 = place.v, _r(place.v + HALL_WIDTH)
        self.half = config.interior_wall_thickness / 2
        self.door, self.wet_door = config.interior_door[0], config.wet_room_door[0]
        rules = profile.openings
        self.clear = config.interior_wall_thickness / 2 + (
            max(rules.min_clearance_m, 0.1) if rules is not None else 0.1
        )
        self.void: BaseGeometry = ShapelyPolygon()
        self.extra: list[BaseGeometry] = []  # of the hall, besides the strip
        self.doorless: BaseGeometry = ShapelyPolygon()  # no door opens onto the flight
        self.need: list[float] = []  # the strip reaches these u
        self.penalty = 0.0
        if place.flight is not None:
            self._flight(place.flight, landing, above)

    def _flight(self, flight: Bounds, landing: float, above: bool) -> None:
        u0, v0, u1, v1 = flight
        # A narrow gap to the outside wall belongs to the flight.
        _, lo, _, hi = self.s.outline.bounds
        # Elsewhere a wall stands beside it: its axis half its thickness away.
        if v1 <= self.v0 + 0.01:
            v0 = lo if v0 - lo < 0.3 else _r(v0 - self.half)
        else:
            v1 = hi if hi - v1 < 0.3 else _r(v1 + self.half)
        west, _, east, _ = self.s.outline.bounds
        near = box(u0, v0, u1, v1).buffer(0.3)
        for h in self.s.holes:
            if LineString([h.a, h.b]).intersects(near):
                self.penalty += 14.0
        if self.place.turn == "across":  # open to the strip on both storeys, walls around it
            t0 = west if u0 - west < 0.3 else _r(u0 - self.half)
            t1 = east if east - u1 < 0.3 else _r(u1 + self.half)
            body = box(t0, v0, t1, v1).intersection(self.s.outline)
            if above:
                self.void = body
            else:
                self.extra.append(body)
                self.doorless = body
            self.need += [t0, t1]
            return
        climbs = self.place.up > 0
        passes = above and not self.place.turn  # arrives past the last tread, not at its start
        t0 = u0 if passes and not climbs else _r(u0 - self.half)
        t1 = u1 if passes and climbs else _r(u1 + self.half)
        if not passes:
            t0, t1 = (u0, t1) if climbs else (t0, u1)
        t0 = west if t0 < u0 and u0 - west < 0.3 else t0
        t1 = east if t1 > u1 and east - u1 < 0.3 else t1
        body = box(t0, v0, t1, v1).intersection(self.s.outline)
        if passes:
            at = (u1, u1 + landing) if climbs else (u0 - landing, u0)
        else:
            at = (u0 - landing, u0) if climbs else (u1, u1 + landing)
        if above:
            self.void = body
        else:
            self.extra.append(body)
            self.doorless = body
        self.extra.append(box(at[0], v0, at[1], v1).intersection(self.s.outline))
        self.need += [min(at[0], t0), max(at[1], t1)]

    # --- where a wall may meet the outside ---

    def _blocked(self, u: float, low: bool | None) -> bool:
        """Whether a wall across a band at `u` meets an opening (`low` None: across the house)."""
        for h in self.s.holes:
            if abs(h.a[1] - h.b[1]) > 1e-6:
                continue
            if low is not None and (h.a[1] < self.v0 + 0.01) != low:
                continue
            if min(h.a[0], h.b[0]) - self.clear < u < max(h.a[0], h.b[0]) + self.clear:
                return True
        return False

    def _end_walls(self, u: float, extra: Sequence[BaseGeometry]) -> tuple[bool, bool]:
        """Whether the hall's two long walls may meet the outside wall at the strip's end."""
        v0, v1 = self.v0, self.v1
        for e in extra:
            if not e.is_empty and e.bounds[0] - 0.05 < u < e.bounds[2] + 0.05:
                v0, v1 = min(v0, e.bounds[1]), max(v1, e.bounds[3])
        _, bottom, _, top = self.s.outline.bounds
        return not self._end_blocked(u, v0, bottom), not self._end_blocked(u, v1, top)

    def _cuts(self, lo: float, hi: float, low: bool) -> list[float]:
        """The u where a wall may cross the band: beside each opening, at the outline's corners
        and on a grid between them."""
        found = {lo, hi}
        for h in self.s.holes:
            if abs(h.a[1] - h.b[1]) < 1e-6 and (h.a[1] < self.v0 + 0.01) == low:
                a, b = sorted((h.a[0], h.b[0]))
                found |= {_r(a - self.clear - 0.02), _r(b + self.clear + 0.02)}
        found |= {_r(p[0]) for p in self.s.outline.exterior.coords}
        for geom in (self.void, *self.extra):
            if not geom.is_empty:
                found |= {_r(geom.bounds[0]), _r(geom.bounds[2])}
        n = int((hi - lo) / self.cut_step)
        fixed = sorted(found)
        for i in range(1, n + 1):
            u = _r(lo + i * self.cut_step)
            if all(abs(u - f) > self.cut_step / 2 for f in fixed):
                found.add(u)
        return sorted(
            u for u in found if u in (lo, hi) or (lo < u < hi and not self._blocked(u, low))
        )

    # --- the entrance ---

    def _lobby(self, hole: Hole, lo: float, hi: float) -> tuple[ShapelyPolygon, float] | None:
        """The part of the hall between the entrance door and the strip, and a u it needs."""
        (ax, ay), (bx, by) = hole.a, hole.b
        if abs(ay - by) < 1e-6:  # in a wall along the strip
            a, b = sorted((ax, bx))
            v = ay
            best: tuple[float, float, float] | None = None
            steps = [0.25 + 0.15 * i for i in range(9)]
            for left, right in itertools.product(steps, steps):
                u0, u1 = _r(max(a - left, lo)), _r(min(b + right, hi))
                if u1 - u0 < LOBBY_WIDTH or any(
                    u not in (lo, hi) and self._blocked_except(u, hole) for u in (u0, u1)
                ):
                    continue
                key = (u1 - u0, abs(left - right), u0)
                if best is None or key < best:
                    best = key
            if best is None:
                return None
            u0, u1 = best[2], best[2] + best[0]
            v0, v1 = (v, self.v0) if v < self.v0 else (self.v1, v)
            if v1 - v0 < 0.05:
                return None
            return box(u0, v0, u1, v1), (u0 + u1) / 2
        # In the wall at the strip's end: the hall is wide enough there for the door, and its
        # walls meet the outside wall beside the windows.
        lo_v, hi_v = sorted((ay, by))
        _, bottom, _, top = self.s.outline.bounds
        steps = [0.25 + 0.15 * i for i in range(9)]
        ends = {min(self.v0, lo_v - s) for s in steps} | {bottom}
        tops = {max(self.v1, hi_v + s) for s in steps} | {top}
        fits = [
            (v1 - v0, v0)
            for v0, v1 in itertools.product(sorted(ends), sorted(tops))
            if v0 <= self.v0 + 0.001
            and v1 >= self.v1 - 0.001
            and v0 < lo_v
            and v1 > hi_v
            and v0 >= bottom
            and v1 <= top
            and not self._end_blocked(ax, v0, bottom)
            and not self._end_blocked(ax, v1, top)
        ]
        if not fits:
            return None
        size, v0 = min(fits)
        inward = 1 if abs(ax - lo) < abs(ax - hi) else -1
        for deep in (1.6, 1.4, 1.8, 2.0, 2.2, 2.5):
            u = _r(ax + inward * deep)
            low, high = v0 < bottom + 0.01, v0 + size > top - 0.01
            if not (low and self._blocked(u, True)) and not (high and self._blocked(u, False)):
                return box(min(ax, u), _r(v0), max(ax, u), _r(v0 + size)), ax
        return None

    def _end_blocked(self, u: float, v: float, corner: float) -> bool:
        """Whether a wall along the strip at `v` would meet an opening in the wall at `u`."""
        if abs(v - corner) < 0.01:
            return False
        for h in self.s.holes:
            if abs(h.a[0] - h.b[0]) > 1e-6 or abs(h.a[0] - u) > 0.05:
                continue
            a, b = sorted((h.a[1], h.b[1]))
            if a - self.clear < v < b + self.clear:
                return True
        return False

    def _blocked_except(self, u: float, hole: Hole) -> bool:
        side = hole.a[1] < self.v0 + 0.01
        return self._blocked(u, side)

    # --- planning ---

    def plan(self, wants: Counter[RoomType], ground: bool, bound: float = 1e9) -> _Choice | None:
        """The cheapest division of the storey that costs less than `bound`."""
        spans = LineString([(-1e3, (self.v0 + self.v1) / 2), (1e3, (self.v0 + self.v1) / 2)])
        across = spans.intersection(self.s.outline)
        runs = [g.bounds for g in getattr(across, "geoms", [across]) if not g.is_empty]
        need = list(self.need)
        doors = [h for h in self.s.holes if h.kind == "entrance"] if ground else []
        best: _Choice | None = None
        for lo, _, hi, _ in runs:
            lo, hi = _r(lo), _r(hi)
            if need and (min(need) < lo - 0.01 or max(need) > hi + 0.01):
                continue
            strip = box(lo, self.v0, hi, self.v1)
            if _area(strip.difference(self.s.outline)) > 1e-3:
                continue
            for lobby in [True, False] if doors else [False]:
                extra, must = list(self.extra), list(need)
                if lobby:
                    made = self._lobby(doors[0], lo, hi)
                    if made is None:
                        continue
                    extra.append(made[0].intersection(self.s.outline))
                    must.append(made[1])
                    if _area(made[0].intersection(self.void)) > 1e-4:
                        continue
                got = self._divide(lo, hi, extra, must, wants, None if lobby else doors, bound)
                if got is not None:
                    best, bound = got, got.cost
        return best

    def _divide(
        self,
        lo: float,
        hi: float,
        extra: list[BaseGeometry],
        must: list[float],
        wants: Counter[RoomType],
        doors: list[Hole] | None,
        bound: float,
    ) -> _Choice | None:
        types = sorted(wants, key=lambda t: t.value)
        book = _book(tuple((t, wants[t]) for t in types))
        kinds = book.kinds
        strip = box(lo, self.v0, hi, self.v1)
        solid = unary_union([strip, *extra, self.void]).simplify(0.0005)
        closed_up = _grown(_grown(solid, NOTCH / 2), -NOTCH / 2)
        gaps = closed_up.intersection(self.s.outline).difference(solid.buffer(0.0005))
        for gap in getattr(gaps, "geoms", [gaps]):
            if gap.area > 0.005:  # between the stair and the lobby, say: hall as well
                x0, y0, x1, y1 = (_r(c) for c in gap.bounds)
                extra = [*extra, box(x0, y0, x1, y1).intersection(self.s.outline)]
        full = unary_union([strip, *extra])
        rest = self.s.outline.difference(unary_union([full, self.void]))
        _, bottom, _, top = self.s.outline.bounds
        west, _, east, _ = self.s.outline.bounds
        bands = [
            rest.intersection(box(west - 1, bottom - 1, east + 1, self.v0)),
            rest.intersection(box(west - 1, self.v1, east + 1, top + 1)),
        ]
        plain = [self._plain(bands[0], self.v0, lo, hi), self._plain(bands[1], self.v1, lo, hi)]
        cuts = [self._cuts(lo, hi, True), self._cuts(lo, hi, False)]
        both = [u for u in cuts[0] if u in set(cuts[1])]
        first = [u for u in both if u <= min(must, default=hi) + 1e-6]
        last = {u for u in both if u >= max(must, default=lo) - 1e-6}
        walked = unary_union([box(lo, self.v0, hi, self.v1), *extra])
        passage = _surface(walked.difference(self.doorless))
        fronts = passage.boundary.buffer(0.002)
        cache: dict[tuple[int, float, float], list[tuple[int, float, ShapelyPolygon]]] = {}

        def options(band: int, a: float, b: float) -> list[tuple[int, float, ShapelyPolygon]]:
            """Types (index, cost, outline) for the band's part between two cuts; -1: nothing
            there. Band 2 and 3 are the whole house past the strip's low and high end."""
            key = (band, a, b)
            if key in cache:
                return cache[key]
            for r0, r1, v0, v1 in plain[band] if band < 2 else ():
                past = (a == lo and lo > west + 0.001) or (b == hi and hi < east - 0.001)
                # A plain rectangle along the hall, not beside another part of the hall.
                clear = (r0 < a or a == lo) and (b < r1 or b == hi)
                if r0 <= a and b <= r1 and clear and not past:
                    cache[key] = self._suits(box(a, v0, b, v1), None, kinds, doors, b - a)
                    return cache[key]
            if band < 2:
                a0 = west - 1 if a == lo else a
                b0 = east + 1 if b == hi else b
                part = bands[band].intersection(box(a0, bottom - 1, b0, top + 1))
                touch = fronts
            else:
                part = self.s.outline.intersection(box(a, bottom - 1, b, top + 1))
                at = b if band == 2 else a
                touch = LineString([(at, self.v0), (at, self.v1)]).buffer(0.002)
            out: list[tuple[int, float, ShapelyPolygon]] = []
            if _area(part) < 0.01:
                out = [(-1, 0.0, ShapelyPolygon())]
            else:
                poly = _single(part)
                if poly is not None:
                    out = self._suits(poly, touch, kinds, doors)
            cache[key] = out
            return out

        # Best-first over (low band done to, high band done to, rooms used). A state's cost only
        # grows, so one that is already dearer than the rival cannot win.
        fixed = self.penalty + sum(0.4 * _area(e) for e in extra)
        most = bound - fixed
        back: dict[State, tuple[State | None, int, ShapelyPolygon | None, float]] = {}
        layers: dict[tuple[float, float], dict[int, float]] = {}
        order: list[tuple[float, float, float, float]] = []

        def layer_at(at: tuple[float, float]) -> dict[int, float]:
            found = layers.get(at)
            if found is None:
                found = layers[at] = {}
                heapq.heappush(order, (min(at), max(at), *at))
            return found

        for a in first:
            if a == lo:
                if any(self._end_walls(lo, extra)):
                    layer_at((lo, lo))[0] = 0.0
                    back[(lo, lo, 0)] = (None, -1, None, a)
                continue
            if a - lo < 1.5:
                continue
            for kind, cost, poly in options(2, west - 1, a):
                now = book.add[kind][0]
                if kind != -1 and now >= 0 and cost < most:
                    layer = layer_at((a, a))
                    if cost < layer.get(now, 1e9):
                        layer[now] = cost
                        back[(a, a, now)] = (None, kind, poly, a)
        done: list[tuple[float, State, int, ShapelyPolygon | None]] = []
        hall_price = 0.55 * HALL_WIDTH
        while order:
            _, _, ul, uh = heapq.heappop(order)
            layer = layers.pop((ul, uh))
            if len(layer) > self.beam:  # the most promising: cheap, or with many rooms placed
                rank = sorted(layer, key=lambda u: (layer[u] + book.missing[u], u))
                layer = {u: layer[u] for u in rank[: self.beam]}
            if ul == uh and ul in last:
                last_part = [(-1, 0.0, ShapelyPolygon())] if ul == hi else options(3, ul, east + 1)
                closed = not any(self._end_walls(hi, extra)) if ul == hi else hi - ul < 1.5
                for used, cost in [] if closed else sorted(layer.items()):
                    begin = back[(ul, uh, used)][3]
                    for kind, more, poly in last_part:
                        now = book.add[kind][used]
                        if now < 0 or (kind == -1 and ul != hi):
                            continue
                        total = cost + more + hall_price * (ul - begin) + book.missing[now]
                        if total < most - 1e-9:
                            done.append((total, (ul, uh, used), kind, poly))
            band = 0 if ul <= uh else 1
            here = ul if band == 0 else uh
            states = [(used, cost) for used, cost in layer.items() if cost < most]
            if not states:
                continue
            for nxt in cuts[band]:
                if nxt <= here:
                    continue
                if nxt - here > LONGEST:
                    break
                parts = options(band, here, nxt)
                if not parts:
                    continue
                at = (nxt, uh) if band == 0 else (ul, nxt)
                target = layer_at(at)
                for kind, more, poly in parts:
                    table = book.add[kind]
                    for used, cost in states:
                        now = table[used]
                        if now < 0 or cost + more >= most:
                            continue
                        if cost + more < target.get(now, 1e9) - 1e-9:
                            target[now] = cost + more
                            begin = back[(ul, uh, used)][3]
                            back[(*at, now)] = ((ul, uh, used), kind, poly, begin)
        # The best one whose hall is a sound shape.
        done.sort(key=lambda d: (round(d[0], 6), d[1], d[2]))
        for total, key, kind, last_poly in done[: self.finish]:
            rooms: list[tuple[_Kind, ShapelyPolygon]] = []
            joined: list[BaseGeometry] = []
            steps = [(kind, last_poly)]
            step: State | None = key
            while step is not None:
                came, k, p, _ = back[step]
                steps.append((k, p))
                step = came
            for k, p in steps:
                if p is not None and k == HALL_PART:
                    joined.append(p)
                elif p is not None and k >= 0:
                    rooms.append((kinds[k], p))
            begin, end_u = back[key][3], key[0]
            whole = unary_union([box(begin, self.v0, end_u, self.v1), *extra, *joined])
            hall = _single(whole.difference(self.void))
            if hall is None or _narrow(whole):
                continue
            sound = True
            for u, inward in ((lo, 1), (hi, -1)):
                if u in (begin, end_u):
                    cut = self._stop_short(hall, rooms, u, inward, extra, must)
                    if cut is None:
                        sound = False
                        break
                    hall, rooms = cut
            if not sound or not self._meets_solid_wall([hall, *(p for _, p in rooms)]):
                continue
            if self.s.way_in and not self._comes_in(hall):
                total += THROUGH_A_ROOM
            missing = Counter(wants)
            for room, _ in rooms:
                missing.subtract(dict(zip(types, room.uses, strict=True)))
            total += fixed + self._arrange(rooms, passage, kinds, doors)
            return _Choice(total, hall, rooms, +missing, self.void, self.doorless)
        return None

    def _comes_in(self, hall: ShapelyPolygon) -> bool:
        """Whether the hall takes a door from the garage."""
        near = hall.difference(self.doorless.buffer(0.3)).buffer(0.01)
        return any(
            LineString(w).intersection(near).length > self.door + BESIDE_DOOR + 0.02
            for w in self.s.way_in
        )

    def _meets_solid_wall(self, parts: Sequence[ShapelyPolygon]) -> bool:
        """Whether every inside wall ends beside the windows and doors of the outside walls: a
        room's corner on the outline that is no corner of the outline is where one ends."""
        corners = {(_r(x), _r(y)) for x, y in self.s.outline.exterior.coords}
        for x, y in {p for poly in parts for p in _corners(poly)} - corners:
            for h in self.s.holes:
                flat = abs(h.a[1] - h.b[1]) < 1e-6
                at, off = (x, y - h.a[1]) if flat else (y, x - h.a[0])
                lo, hi = sorted((h.a[0], h.b[0]) if flat else (h.a[1], h.b[1]))
                if abs(off) < 0.01 and lo - self.clear < at < hi + self.clear:
                    return False
        return True

    def _plain(
        self, band: BaseGeometry, edge: float, lo: float, hi: float
    ) -> list[tuple[float, float, float, float]]:
        """The stretches (u from, u to, v from, v to) where the band is one rectangle along the
        hall's edge."""
        out: list[tuple[float, float, float, float]] = []
        us = {lo, hi}
        for g in getattr(band, "geoms", [band]):
            if isinstance(g, ShapelyPolygon) and not g.is_empty:
                us |= {_r(p[0]) for ring in (g.exterior, *g.interiors) for p in ring.coords}
        for a, b in itertools.pairwise(sorted(u for u in us if lo <= u <= hi)):
            mid = (a + b) / 2
            cut = band.intersection(LineString([(mid, -1e3), (mid, 1e3)]))
            if b - a < 0.002 or not isinstance(cut, LineString) or cut.is_empty:
                continue
            _, v0, _, v1 = (_r(c) for c in cut.bounds)
            if min(abs(v0 - edge), abs(v1 - edge)) > 0.001:
                continue
            if out and out[-1][1] == a and out[-1][2:] == (v0, v1):
                out[-1] = (out[-1][0], b, v0, v1)
            else:
                out.append((a, b, v0, v1))
        return out

    def _stop_short(
        self,
        hall: ShapelyPolygon,
        rooms: list[tuple[_Kind, ShapelyPolygon]],
        u: float,
        inward: int,
        extra: Sequence[BaseGeometry],
        must: Sequence[float],
    ) -> tuple[ShapelyPolygon, list[tuple[_Kind, ShapelyPolygon]]] | None:
        """Where a hall wall would meet a window in the outside wall at the hall's end, the hall
        stops after its last door and a room beside it takes the rest. None: it cannot."""
        clear = self._end_walls(u, extra)
        if all(clear):
            return hall, rooms
        beside: dict[int, int] = {}  # 0: the room below the strip's end, 1: above it
        for n, (_, poly) in enumerate(rooms):
            for side, v in enumerate((self.v0, self.v1)):
                near = LineString([(u + inward * 0.05, v), (u + inward * 0.4, v)])
                if poly.exterior.intersection(near.buffer(0.002)).length > 0.3:
                    beside[side] = n
        if len(beside) < 2:
            return None
        reach = self.door + 2 * self.clear + 0.02
        starts = [rooms[n][1].bounds[0 if inward < 0 else 2] for n in beside.values()]
        need = [v + (reach if inward < 0 else -reach) for v in starts]
        stop = max([*need, *must]) if inward < 0 else min([*need, *must])
        if (u - stop) * -inward < 0.3:
            return None
        a, b = sorted((_r(stop), u))
        cap = box(a, self.v0, b, self.v1)
        if _area(hall.intersection(cap)) < 0.98 * _area(cap):
            return None
        if any(
            h.kind == "entrance" and LineString([h.a, h.b]).intersects(cap.buffer(0.02))
            for h in self.s.holes
        ):
            return None  # the front door opens into the hall
        for side in (0, 1):
            if not clear[1 - side]:
                continue  # the wall that stays would still meet the window
            n = beside[side]
            grown, rest = _single(rooms[n][1].union(cap)), _single(hall.difference(cap))
            if grown is not None and rest is not None:
                out = list(rooms)
                out[n] = (rooms[n][0], grown)
                return rest, out
        return None

    def _arrange(
        self,
        rooms: list[tuple[_Kind, ShapelyPolygon]],
        passage: BaseGeometry,
        kinds: list[_Kind],
        doors: list[Hole] | None,
    ) -> float:
        """Swap what two rooms are for while that brings kitchen, dining and living together;
        returns what the rooms that stay apart cost."""
        ways = passage.boundary.buffer(0.002)
        fits = [
            {k: cost for k, cost, _ in self._suits(poly, ways, kinds, doors)} for _, poly in rooms
        ]
        index = {id(k): i for i, k in enumerate(kinds)}
        now = [index[id(k)] for k, _ in rooms]
        near = {
            (a, b)
            for a, b in itertools.permutations(range(len(rooms)), 2)
            if rooms[a][1].exterior.intersection(rooms[b][1].exterior.buffer(0.002)).length > 0.8
        }

        def apart(plan: list[int]) -> float:
            cost = 0.0
            for one, other, price in TOGETHER:
                mine = [n for n, k in enumerate(plan) if one in _parts(kinds[k])]
                theirs = [n for n, k in enumerate(plan) if other in _parts(kinds[k])]
                if mine and theirs and not set(mine) & set(theirs):
                    cost += 0.0 if any((a, b) in near for a in mine for b in theirs) else price
            return cost

        def price(plan: list[int]) -> float:
            return sum(fits[n].get(k, 1e6) for n, k in enumerate(plan)) + apart(plan)

        before = [fits[n].get(k) for n, k in enumerate(now)]
        if any(b is None for b in before):
            return apart(now)
        start = sum(b for b in before if b is not None)
        cost = price(now)
        better = True
        while better:
            better = False
            for a, b in itertools.combinations(range(len(rooms)), 2):
                swapped = list(now)
                swapped[a], swapped[b] = now[b], now[a]
                new = price(swapped)
                if new < cost - 1e-6:
                    now, cost, better = swapped, new, True
        for n, k in enumerate(now):
            rooms[n] = (kinds[k], rooms[n][1])
        return cost - start

    def _suits(
        self,
        poly: ShapelyPolygon,
        near: BaseGeometry | None,
        kinds: list[_Kind],
        doors: list[Hole] | None,
        way: float = 0.0,
    ) -> list[tuple[int, float, ShapelyPolygon]]:
        """Which types this outline can be, and what each would cost. `near`: the edge of the
        hall doors may open from, a hair wide (None: `way` m of it are known)."""
        x0, y0, x1, y1 = poly.bounds
        area = _area(poly)
        out: list[tuple[int, float, ShapelyPolygon]] = []
        if near is not None:
            edge = poly.exterior.intersection(near)
            for g in getattr(edge, "geoms", [edge]):
                if isinstance(g, LineString) and not g.is_empty:
                    pts = list(g.simplify(0.003).coords)
                    way = max(way, *(math.dist(a, b) for a, b in itertools.pairwise(pts)))
        if way < 1.0:
            return out
        plain = area > 0.995 * (x1 - x0) * (y1 - y0)
        if not plain and _narrow(poly):
            return out
        out.append((HALL_PART, 2.0 + 2.0 * area, poly))  # an alcove of the hall
        if way < self.wet_door + BESIDE_DOOR:
            return out
        width = (
            min(x1 - x0, y1 - y0)
            if plain
            else clear_width([(x, y) for x, y in poly.exterior.coords[:-1]])
        )
        length = max(x1 - x0, y1 - y0)
        light = 0.0
        windows = glass = 0
        entrance = False
        ring = poly.exterior.buffer(0.02) if not plain else poly
        for h in self.s.holes:
            mx, my = (h.a[0] + h.b[0]) / 2, (h.a[1] + h.b[1]) / 2
            if not (x0 - 0.02 < mx < x1 + 0.02 and y0 - 0.02 < my < y1 + 0.02):
                continue
            if not plain and not ring.contains(ShapelyPoint(mx, my)):
                continue
            if plain and min(mx - x0, x1 - mx, my - y0, y1 - my) > 0.02:
                continue
            if h.kind == "entrance":
                entrance = True
                continue
            light += h.area
            windows += 1
            glass += h.kind == "glass_door"
        if entrance and doors is None:
            return []
        ratio = self.profile.windows.min_glazing_to_floor_ratio
        for i, kind in enumerate(kinds):
            t, taste = kind.type, kind.taste
            rule = self.profile.room(t)
            if t not in WET and way < self.door + BESIDE_DOOR:
                continue
            if area < rule.min_area_m2 or width < rule.min_width_m:
                continue
            if entrance and t not in (T.LIVING, T.OPEN_KITCHEN_LIVING):
                continue
            cost = kind.more + (9.0 if entrance else 0.0)
            if rule.requires_window:
                if not windows:
                    continue
                cost += 12.0 * max(0.0, 1 - light / (ratio * area))
            elif t in WET:
                cost += 9.0 * glass + 1.0 * max(0, windows - 1)
            else:
                cost += 5.0 * glass + 1.5 * windows
            cost += 14.0 * max(0.0, 1 - area / taste.low)
            over = max(0.0, area / taste.high - 1)
            cost += 14.0 * over + (40.0 if t in WET or t in SERVICE else 12.0) * over * over
            cost += 3.0 * max(0.0, length / width - 1.9)
            cost += 0.0 if plain else 1.5
            out.append((i, cost, poly))
        return out


# --- the whole house -------------------------------------------------------------------------


def _places(
    storeys: Sequence[Storey], flight: Flight | None, flipped: bool, step: float
) -> list[_Place]:
    _, lo, _, hi = storeys[0].outline.bounds
    grid = [_r(lo + i * step) for i in range(int((hi - lo - HALL_WIDTH) / step) + 1)]
    top = _r(hi - HALL_WIDTH)
    if flight is None:
        return [_Place(v) for v in sorted({*grid, top})]
    if flight.turns:
        return _turning_places(storeys[0].outline.bounds, flight, flipped, step, grid)
    w, inset = flight.width, 0.2
    beside = {_r(lo + inset + w), _r(hi - inset - w - HALL_WIDTH)}
    out: list[_Place] = []
    u0, _, u1, _ = storeys[0].outline.bounds
    for v in sorted({*grid, top, *beside}):
        for v_from in (_r(v - w), _r(v + HALL_WIDTH)):
            if v_from < lo or v_from + w > hi:
                continue
            for i in range(int((u1 - u0 - flight.run) / step) + 1):
                u = _r(u0 + 0.2 + i * step)
                rect = (u, v_from, _r(u + flight.run), _r(v_from + w))
                for up in (1, -1):
                    run = (0.0, float(up)) if flipped else (float(up), 0.0)
                    if flight.fits(_flip_box(rect) if flipped else rect, run):
                        out.append(_Place(v, rect, up, stair=flight))
    return out


def _turning_places(
    bounds: Bounds, flight: Flight, flipped: bool, step: float, grid: list[float]
) -> list[_Place]:
    """Places of a half-turn stair: across the hall, its open side facing the strip, or along
    it like a straight flight."""
    u_lo, lo, u_hi, hi = bounds
    run, w, inset, top = flight.run, flight.width, 0.2, _r(hi - HALL_WIDTH)
    out: list[_Place] = []

    def line(size: float, step: float) -> list[float]:
        last = _r(u_hi - inset - size)
        n = int((last - u_lo - inset) / step) + 1
        return sorted({_r(u_lo + inset + i * step) for i in range(n)} | {last})

    def tried(turn: Literal["along", "across"], long: float, deep: float) -> None:
        to_the_wall = {_r(lo + inset + deep), _r(hi - inset - deep - HALL_WIDTH)}
        for v in sorted({*grid, top, *to_the_wall}):
            for v_from in (_r(v - deep), _r(v + HALL_WIDTH)):
                if v < lo or v > top or v_from < lo or v_from + deep > hi:
                    continue
                # Against an outside wall it takes the least of a small house: a closer look.
                outside = min(v_from - lo, hi - v_from - deep) < inset + 0.01
                for u in line(long, min(step, STEP) if outside else step):
                    rect = (u, v_from, _r(u + long), _r(v_from + deep))
                    for up in (1, -1):
                        if turn == "across" and up != (1 if v_from > v else -1):
                            continue
                        p = _Place(v, rect, up, turn, flight)
                        if flight.fits(_flip_box(rect) if flipped else rect, _run(p, flipped)):
                            out.append(p)

    tried("across", w, run)
    tried("along", run, w)
    return out


def _run(place: _Place, flipped: bool) -> Point:
    """The direction the (first) flight climbs, in the plan."""
    along_x = (place.turn == "across") == flipped
    return (float(place.up), 0.0) if along_x else (0.0, float(place.up))


def _promise(place: _Place, storeys: Sequence[Storey]) -> tuple[float, float, float, float, int]:
    """A quick guess of how well rooms fit on both sides, to plan the likeliest places first."""
    guess = 0.0
    _, lo, _, hi = storeys[-1].outline.bounds
    f = place.flight
    for depth in (place.v - lo, hi - place.v - HALL_WIDTH):
        if depth < 0.05:
            continue
        guess += 6.0 * max(0.0, 3.0 - depth) + 2.0 * max(0.0, depth - 4.6)
    if f is not None:
        # The flight against an outside wall, or with a whole room behind it.
        behind = f[1] - lo if f[1] < place.v else hi - f[3]
        guess += 0.0 if behind < 0.3 else 5.0 * max(0.0, 2.7 - behind)
        for s in storeys:
            guess += 4.0 * sum(
                min(h.a[0], h.b[0]) < f[2] + 0.3
                and max(h.a[0], h.b[0]) > f[0] - 0.3
                and min(h.a[1], h.b[1]) < f[3] + 0.3
                and max(h.a[1], h.b[1]) > f[1] - 0.3
                for h in s.holes
            )
    return (guess, place.v, f[0] if f else 0.0, f[1] if f else 0.0, place.up)


def _makes_sense(choice: _Choice, wants: Counter[RoomType]) -> bool:
    return not any(0 < wants[t] <= choice.missing[t] for t in NEEDED)


def _without_strips(s: Storey) -> Storey:
    """The storey without parts too narrow for any room (beside a garage): they are given to
    the room next to them afterwards."""
    half = 0.45
    wide = _grown(_grown(s.outline, -half), half)
    core = _single(wide.simplify(0.001))
    if core is None or s.outline.area - core.area < 0.05:
        return s
    ring = [(_r(x), _r(y)) for x, y in core.exterior.coords]
    return replace(s, outline=ShapelyPolygon(ring))


def _with_strips(rooms: list[PlannedRoom], whole: ShapelyPolygon, taken: BaseGeometry) -> None:
    rest = whole.difference(unary_union([taken, *(r.poly for r in rooms)]))
    for part in getattr(rest, "geoms", [rest]):
        if part.area < 0.05:
            continue
        i = max(
            range(len(rooms)),
            key=lambda n: (round(part.boundary.intersection(rooms[n].poly.boundary).length, 3), -n),
        )
        grown = _single(rooms[i].poly.union(part))
        if grown is not None:
            rooms[i] = replace(rooms[i], poly=grown)


def _varied(places: list[_Place], most: int) -> list[_Place]:
    """The most promising places, but not many with the same hall and nearly the same flight."""
    out: list[_Place] = []
    for p in places:
        f = p.flight
        near = [
            q
            for q in out
            if q.flight
            and f
            and (q.up, q.turn) == (p.up, p.turn)
            and abs(q.v - p.v) < 0.15
            and abs(q.flight[1] - f[1]) < 0.5
        ]
        if len(near) >= (4 if most == TRY else 8) or any(
            q.flight and f and abs(q.flight[0] - f[0]) < 0.75 for q in near
        ):
            continue
        out.append(p)
        if len(out) == most:
            break
    return out


def _turned(s: Storey) -> Storey:
    holes = tuple(replace(h, a=_flip(h.a), b=_flip(h.b)) for h in s.holes)
    way_in = tuple((_flip(a), _flip(b)) for a, b in s.way_in)
    return replace(s, outline=_flip_poly(s.outline), holes=holes, way_in=way_in)


def _scouted(
    flight: Flight,
    both: Sequence[Sequence[Storey]],
    rough: Callable[[_Place, int, float], float | None],
    most: float,
) -> list[tuple[int, _Place]]:
    """The best places of a turning stair by a quick look at both storeys: first at places far
    apart, the more promising half of them, then around the best ones. What a place is worth can
    hardly be guessed in a small house, where one window decides."""
    seen: set[tuple[int, _Place]] = set()
    good: list[tuple[float, int, int, _Place]] = []

    def look(flipped: int, p: _Place) -> None:
        if (flipped, p) in seen:
            return
        seen.add((flipped, p))
        cost = rough(p, flipped, min([most, *(g[0] for g in good)]) + 25.0)
        if cost is not None:
            good.append((round(cost, 6), len(good), flipped, p))

    fine = [_places(s, flight, bool(n), STEP) for n, s in enumerate(both)]
    for n, s in enumerate(both):
        far = sorted(_places(s, flight, bool(n), 2 * STEP), key=lambda p: _promise(p, s))
        for p in far[: (len(far) + 1) // 2]:
            look(n, p)
    tried: set[int] = set()
    for _ in range(3):
        for _, i, n, p in [g for g in sorted(good, key=lambda g: g[:2]) if g[1] not in tried][:4]:
            tried.add(i)
            for q in fine[n]:
                if _beside(p, q):
                    look(n, q)
    return [(n, p) for _, _, n, p in sorted(good, key=lambda g: g[:2])[:KEEP]]


def _beside(p: _Place, q: _Place) -> bool:
    if p.flight is None or q.flight is None or (p.turn, p.up) != (q.turn, q.up):
        return False
    below = (p.flight[1] < p.v) == (q.flight[1] < q.v)
    near = 1.1 * STEP
    return below and abs(p.v - q.v) < near and abs(p.flight[0] - q.flight[0]) < near


def plan_interior(
    storeys: Sequence[Storey],
    wants: Sequence[Want],
    stairs: Sequence[Flight],
    profile: BuildingRulesProfile,
    config: LayoutConfig,
) -> list[InteriorPlan]:
    """The best few interiors, best first; empty when no storey plan works. One storey, or two
    joined by a stair: the first kind of `stairs`; the next only while a room of the program
    (more than a store) finds no place."""
    program = [Counter(w.type for w in wants if w.storey == k) for k in range(len(storeys))]
    for c in program:
        c[T.STORAGE] += 1  # leftover space
    whole = storeys
    # A small floor has few places for a room and is quick to plan: more is tried.
    more = 2 if min(s.outline.area for s in storeys) < SMALL else 1
    keep = KEEP * more
    storeys = [_without_strips(s) for s in storeys]
    found: list[tuple[float, int, _Place, list[_Choice]]] = []
    both = [storeys, [_turned(s) for s in storeys]]  # the hall along x, along y

    def plan(p: _Place, k: int, flipped: bool, bound: float, rough: bool = False) -> _Choice | None:
        landing = p.stair.landing if p.stair is not None else 0.0
        floor = _Floor(both[flipped][k], p, landing, k > 0, profile, config, rough)
        got = floor.plan(program[k], k == 0, bound)
        return got if got is not None and _makes_sense(got, program[k]) else None

    def dearest(costs: list[float], most: int) -> float:
        return sorted(costs)[most - 1] if len(costs) >= most else 1e9

    kinds: list[Flight | None] = [*stairs] or [None]
    for flight, flipped in itertools.product([k for k in kinds if not k or not k.turns], (0, 1)):
        turned = both[flipped]
        places = _places(turned, flight, bool(flipped), STEP / 2 if more > 1 else STEP)
        places = _varied(sorted(places, key=lambda p: _promise(p, turned)), TRY * more)
        tops: list[tuple[float, int, _Place, _Choice | None]] = []
        if len(turned) == 1:
            tops = [(0.0, n, p, None) for n, p in enumerate(places)]
        else:
            for n, p in enumerate(places):
                got = plan(p, 1, bool(flipped), dearest([t[0] for t in tops], keep))
                if got is not None:
                    tops.append((got.cost, n, p, got))
            tops = sorted(tops, key=lambda t: t[:2])[:keep]
        for cost, _, p, up in tops:
            low = plan(p, 0, bool(flipped), dearest([f[0] for f in found], OFFER) - cost)
            if low is not None:
                chosen = [low] if up is None else [low, up]
                found.append((cost + low.cost, flipped, p, chosen))

    best = min(found, key=_rank, default=None)
    turning = [k for k in stairs if k.turns]
    if turning and (
        best is None or any(t not in SERVICE for c in best[3] for t in c.missing)
    ):  # a stair that turns takes less of a small house

        def rough(p: _Place, flipped: int, bound: float) -> float | None:
            low = plan(p, 0, bool(flipped), bound, True)
            up = plan(p, 1, bool(flipped), bound - low.cost, True) if low is not None else None
            return low.cost + up.cost if low is not None and up is not None else None

        most = best[0] if best is not None else 1e9
        for flipped, p in _scouted(turning[0], both, rough, most):
            low = plan(p, 0, bool(flipped), 1e9)
            up = plan(p, 1, bool(flipped), 1e9) if low is not None else None
            if low is not None and up is not None:
                found.append((low.cost + up.cost, flipped, p, [low, up]))
    found.sort(key=_rank)
    return [_finish(f[2], bool(f[1]), f[3], wants, whole, config) for f in found[:OFFER]]


def _rank(
    f: tuple[float, int, _Place, list[_Choice]],
) -> tuple[float, int, float, tuple[float, ...], int, str]:
    place = f[2]
    return (round(f[0], 6), f[1], place.v, place.flight or (), place.up, place.turn)


def _finish(
    place: _Place,
    flipped: bool,
    chosen: list[_Choice],
    wants: Sequence[Want],
    whole: Sequence[Storey],
    config: LayoutConfig,
) -> InteriorPlan:
    storeys: list[StoreyPlan] = []
    missing: list[Want] = []
    for k, choice in enumerate(chosen):
        rooms = [
            PlannedRoom(f"L{k}:hall", T.HALL, "Entrance hall" if k == 0 else "Landing", choice.hall)
        ]
        by_kind: dict[tuple[RoomType, str], list[ShapelyPolygon]] = {}
        for kind, poly in choice.rooms:
            by_kind.setdefault((kind.type, kind.name or ""), []).append(poly)
        for (t, joined), found in sorted(by_kind.items()):
            named = [w for w in wants if w.storey == k and w.type == t]
            polys = sorted(found, key=lambda p: (-round(p.area, 3), p.bounds))
            for i, poly in enumerate(polys):
                w = named[i] if i < len(named) and not joined else None
                key = w.key if w else f"L{k}:{t.value}:{'joined' if joined else 'extra'}"
                rooms.append(PlannedRoom(key, t, w.name if w else joined or "Store", poly))
        for t, n in choice.missing.items():
            missing += [w for w in wants if w.storey == k and w.type == t][-n:]
        void, body = choice.void, choice.flight
        if flipped:
            rooms = [replace(r, poly=_flip_poly(r.poly)) for r in rooms]
            void, body = (
                _flip_poly(g) if isinstance(g, ShapelyPolygon) and not g.is_empty else g
                for g in (void, body)
            )
        _with_strips(rooms, whole[k].outline, void)
        hole = box(*place.flight) if place.flight else ShapelyPolygon()
        storeys.append(
            _storey_plan(rooms, void, body, _flip_poly(hole) if flipped else hole, config)
        )
    rect = place.flight
    way = _run(place, flipped)
    return InteriorPlan(
        storeys,
        ((_flip_box(rect) if flipped else rect), way) if rect else None,
        missing,
        bool(place.turn),
    )


def _segments(geom: BaseGeometry) -> list[tuple[Point, Point]]:
    out = []
    for g in getattr(geom, "geoms", [geom]):
        if isinstance(g, LineString) and g.length > 0.01:
            pts = list(g.simplify(0.0005).coords)
            out += [(a, b) for a, b in itertools.pairwise(pts)]
    return [((_r(a[0]), _r(a[1])), (_r(b[0]), _r(b[1]))) for a, b in out]


def _storey_plan(
    rooms: list[PlannedRoom],
    void: BaseGeometry,
    body: BaseGeometry,
    hole: ShapelyPolygon,
    config: LayoutConfig,
) -> StoreyPlan:
    """Walls between the rooms (and around the stair opening, not towards the hall), and a door
    from the hall to every room."""
    hall = rooms[0]
    runs: dict[tuple[bool, float], list[tuple[float, float]]] = {}

    def wall(a: Point, b: Point) -> None:
        across = abs(a[0] - b[0]) < 1e-6
        line, i = (a[0], 1) if across else (a[1], 0)
        runs.setdefault((across, line), []).append((min(a[i], b[i]), max(a[i], b[i])))

    for r, o in itertools.combinations(rooms, 2):
        for a, b in _segments(r.poly.boundary.intersection(o.poly.boundary)):
            wall(a, b)
    if not void.is_empty:
        for r in rooms:
            edge = r.poly.boundary.intersection(void.boundary)
            if r is hall:  # open to the opening itself, a wall where one stands beside it
                edge = edge.difference(hole.buffer(0.01))
            for a, b in _segments(edge):
                wall(a, b)
    walls: list[tuple[Point, Point]] = []
    for (across, line), spans in sorted(runs.items()):
        merged: list[list[float]] = []
        for a0, b0 in sorted(spans):
            if merged and a0 <= merged[-1][1] + 0.002:
                merged[-1][1] = max(merged[-1][1], b0)
            else:
                merged.append([a0, b0])
        for a0, b0 in merged:
            walls.append(((line, a0), (line, b0)) if across else ((a0, line), (b0, line)))
    doors: list[tuple[str, str, Point, Point]] = []
    front: BaseGeometry = hall.poly.boundary
    if not body.is_empty:
        front = front.difference(body.buffer(0.01))

    def door(r: PlannedRoom, other: PlannedRoom, edge: BaseGeometry) -> None:
        best = max(
            _segments(edge),
            key=lambda s: (round(abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1]), 3), s),
            default=None,
        )
        if best is None:
            return
        (ax, ay), (bx, by) = best
        length = abs(ax - bx) + abs(ay - by)
        width = (config.wet_room_door if r.type in WET else config.interior_door)[0]
        if length < width + config.interior_wall_thickness:
            return
        doors.append((other.key, r.key, *best))

    for r in rooms[1:]:
        door(r, hall, r.poly.boundary.intersection(front.buffer(0.001)))
    for r, o in itertools.combinations(rooms[1:], 2):
        if {r.type, o.type} in ({T.KITCHEN, T.DINING}, {T.LIVING, T.DINING}):
            door(r, o, r.poly.boundary.intersection(o.poly.boundary))
    return StoreyPlan(rooms, walls, doors)


__all__ = [
    "Flight",
    "Hole",
    "InteriorPlan",
    "PlannedRoom",
    "Storey",
    "StoreyPlan",
    "Want",
    "plan_interior",
]
