"""A floor plan from the names of its pixels (docs/recognizer.md, "Floor plans").

Our own recognizer says for every pixel of a plan what it is (`PLAN_PARTS`) and what stands there
(`THINGS`). This module turns those two maps into rooms, doors, windows and furniture in image
fractions; `fit.py` and `things.py` make the geometry. Pure numpy: the training programs
(tools/recognizer) use this same code in their own environment, so it imports nothing else."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import numpy as np
from numpy.typing import NDArray

from app.modules.plan_import.domain.plan_grid import FREE, OUT, on_grid, spread

Names = NDArray[np.integer]  # one PLAN_PARTS or THINGS number per pixel
Mask = NDArray[np.bool_]
Fractions = tuple[float, float, float, float]  # x0, y0, x1, y1 of the picture

# In the order the models were trained with (tests compare them with the drawing programs).
PLAN_PARTS = ("outside", "floor", "wall", "window", "door", "stair", "terrace")
THINGS = (
    *("nothing", "bed", "sofa", "table", "chair", "tv", "cupboard", "kitchen", "desk"),
    *("toilet", "basin", "bath", "shower", "car"),
)
INSIDE = np.array([p in ("floor", "stair") for p in PLAN_PARTS])
OPEN = np.array([p in ("outside", "terrace") for p in PLAN_PARTS])
SMALLEST = 0.004  # of everything inside the house
MOST_ROOMS = 40  # `PlanReading` takes no more
NO_ROOM = -2  # in the map of rooms: open ground that looked like a floor

Shape = tuple[int, int, int, int, int]  # x0, y0, x1, y1 and the number of pixels


def labelled(mask: Mask) -> tuple[NDArray[np.int_], list[Shape]]:
    """The connected areas of a mask: a map of their numbers (-1 = none) and their shapes."""
    parent: list[int] = []
    runs: list[tuple[int, int, int]] = []

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    above: list[int] = []
    for y in range(mask.shape[0]):
        edges = np.flatnonzero(np.diff(np.concatenate(([0], mask[y].astype(np.int8), [0]))))
        here = []
        for a, b in zip(edges[::2].tolist(), edges[1::2].tolist(), strict=True):
            mine = len(runs)
            parent.append(mine)
            runs.append((y, a, b))
            here.append(mine)
            for other in above:
                if runs[other][1] < b and runs[other][2] > a:
                    parent[root(mine)] = root(other)
        above = here
    number: dict[int, int] = {}
    boxes: list[list[int]] = []
    out = np.full(mask.shape, -1, int)
    for i, (y, a, b) in enumerate(runs):
        n = number.setdefault(root(i), len(number))
        if n == len(boxes):
            boxes.append([a, y, b, y + 1, 0])
        x0, y0, x1, _, count = boxes[n]
        boxes[n] = [min(x0, a), y0, max(x1, b), y + 1, count + b - a]
        out[y, a:b] = n
    return out, [(b[0], b[1], b[2], b[3], b[4]) for b in boxes]


@dataclass(frozen=True)
class Room:
    box: Fractions
    share: float  # of everything inside the house


def grown(mask: Mask, steps: int) -> Mask:
    """The mask, `steps` pixels wider on every side."""
    out = mask.copy()
    for axis in (0, 1):
        wide = out.copy()
        for k in range(1, steps + 1):
            ahead, back = np.roll(out, k, axis), np.roll(out, -k, axis)
            cut = (slice(None),) * axis
            ahead[(*cut, slice(0, k))] = False
            back[(*cut, slice(-k, None))] = False
            wide |= ahead | back
        out = wide
    return out


def rooms(
    parts: Names, close: int = 5, enclosed: float = 0.75
) -> tuple[NDArray[np.int_], list[Room]]:
    """A map of room numbers (-1 = none) and the rooms. Walls grow by `close` pixels first, so
    that a small gap in a wall line does not join two rooms. At least `enclosed` of a room's edge is
    wall, window or door: a terrace or a piece of the garden is no room."""
    inside = INSIDE[parts]
    free = ~grown(~inside, close)
    numbers, found = labelled(free)
    high, wide = parts.shape
    whole = max(1, int(free.sum()))
    out, kept = np.full(parts.shape, -1, int), list[Room]()
    for n, (x0, y0, x1, y1, count) in enumerate(found):
        if count < SMALLEST * whole:
            continue
        spot = np.s_[
            max(0, y0 - close - 2) : y1 + close + 2, max(0, x0 - close - 2) : x1 + close + 2
        ]
        mine = numbers[spot] == n
        edge = grown(mine, close + 2) & ~grown(mine, close)
        if OPEN[parts[spot][edge]].mean() > 1 - enclosed:
            out[numbers == n] = NO_ROOM
            continue
        out[numbers == n] = len(kept)
        box = (max(0, x0 - close), max(0, y0 - close), min(wide, x1 + close), min(high, y1 + close))
        size = (wide, high, wide, high)
        kept.append(Room(tuple(v / s for v, s in zip(box, size, strict=True)), count / whole))
    return out, kept


def widest(mask: Mask) -> tuple[int, int, int, int]:
    """The largest upright rectangle inside a mask: x0, y0, x1, y1."""
    best, area = (0, 0, 1, 1), 0
    heights = np.zeros(mask.shape[1] + 1, int)
    for y, row in enumerate(mask):
        heights[:-1] = np.where(row, heights[:-1] + 1, 0)
        open_: list[tuple[int, int]] = []  # where a column block starts, and its height
        for x, h in enumerate(heights.tolist()):
            start = x
            while open_ and open_[-1][1] >= h:
                start, tall = open_.pop()
                if tall * (x - start) > area:
                    area, best = tall * (x - start), (start, y + 1 - tall, x, y + 1)
            open_.append((start, h))
    return best


@dataclass
class _Opening:
    kind: str
    a: int  # the room above or left of it, -1 = outside
    b: int
    flat: bool  # it lies along the picture's width
    across: float
    lo: float
    hi: float
    count: int


def _joined(pieces: list[_Opening]) -> list[_Opening]:
    """Openings the names broke up, as one again (named as most of its pixels); crumbs go."""
    sizes = sorted(p.hi - p.lo for p in pieces if p.kind == "door")
    usual = sizes[len(sizes) // 2] if sizes else 0.0
    out: list[_Opening] = []
    votes: list[dict[str, int]] = []

    def one(a: _Opening, b: _Opening) -> bool:
        """Whether b, the next one on the wall, is a part of the same opening as a."""
        gap = (b.lo - a.hi) / usual
        if -1 not in (a.a, a.b):
            return gap < 0.35
        thin = max(a.hi - a.lo, b.hi - b.lo) < THIN_DOOR * usual
        halves = thin and a.kind == b.kind == "door"  # the two leaves of a double door
        return gap < (1.2 if halves else 0.6)  # glass walls have thin posts

    for p in sorted(pieces, key=lambda p: (p.flat, p.a, p.b, p.lo, p.across)):
        last = out[-1] if out else None
        if (
            last is not None
            and (last.flat, last.a, last.b) == (p.flat, p.a, p.b)
            and abs(last.across - p.across) < 0.5 * usual
            and one(last, p)
        ):
            last.hi = max(last.hi, p.hi)
        else:
            out.append(replace(p))
            votes.append({})
        votes[-1][p.kind] = votes[-1].get(p.kind, 0) + p.count
    for o, v in zip(out, votes, strict=True):
        o.kind = max(sorted(v), key=lambda k: v[k])
        if -1 in (o.a, o.b) and o.hi - o.lo < THIN_DOOR * usual:
            o.kind = "window"  # nobody enters a house through it: a piece of a glass wall
    return [o for o in out if o.hi - o.lo >= 0.5 * usual]


@dataclass(frozen=True)
class FoundRoom:
    ref: str
    boxes: tuple[Fractions, ...]  # an angled room has more than one, the largest first
    floor: float = 0.0  # pixels between its walls


@dataclass(frozen=True)
class FoundOpening:
    """A door or window where it is drawn: its centre and its width along the wall."""

    room: str
    other: str  # a room or "outside" (doors), the side of the room (windows)
    x: float
    y: float
    width: float


@dataclass(frozen=True)
class FoundPlan:
    rooms: list[FoundRoom] = field(default_factory=list)
    doors: list[FoundOpening] = field(default_factory=list)
    windows: list[FoundOpening] = field(default_factory=list)
    metre: float | None = None  # pixels per metre
    stairs: tuple[Fractions, ...] = ()  # the largest first
    outer_wall: float | None = None  # how thick the walls to the outside are drawn, in pixels


def split(
    numbers: NDArray[np.int_], found: list[Room], free: Mask, marks: Sequence[tuple[float, float]]
) -> None:
    """Two names in one room: its wall may have a gap. Such a room is parted (in place) where the
    gap closes when its walls grow, if every part then holds a name; an open kitchen and living
    room stays one, its opening is too wide to close."""
    high, wide = numbers.shape
    at = [(min(high - 1, round(y * high)), min(wide - 1, round(x * wide))) for x, y in marks]
    for n in range(len(found)):
        for more in (4, 8, 12, 16):
            mine = numbers == n
            names = [v for v in at if grown_at(mine, v)]
            if len(names) < 2:
                break
            parts, pieces = labelled(mine & ~grown(~free, more))
            holds = {int(v) for r, c in names for v in _near(parts, r, c, 14 + more) if v >= 0}
            large = [k for k, p in enumerate(pieces) if k in holds and p[4] > 0.05 * mine.sum()]
            if len(large) < 2:
                continue
            kept = np.where(mine, FREE, OUT)
            for k in large:
                kept[parts == k] = k
            kept = np.where(mine, spread(kept, stay=~mine), OUT)
            for k in large[1:]:
                numbers[kept == k] = len(found)
                found.append(found[n])
            for number in (n, *range(len(found) - len(large) + 1, len(found))):
                ys, xs = np.nonzero(numbers == number)
                x0, x1 = float(xs.min()) / wide, float(xs.max() + 1) / wide
                y0, y1 = float(ys.min()) / high, float(ys.max() + 1) / high
                found[number] = Room((x0, y0, x1, y1), found[number].share)
            break


def _near(numbers: NDArray[np.int_], r: int, c: int, reach: int) -> list[int]:
    spot = numbers[max(0, r - reach) : r + reach + 1, max(0, c - reach) : c + reach + 1]
    kinds, counts = np.unique(spot[spot >= 0], return_counts=True)
    return [int(kinds[counts.argmax()])] if len(kinds) else []


def grown_at(mask: Mask, at: tuple[int, int], reach: int = 8) -> bool:
    r, c = at
    return bool(mask[max(0, r - reach) : r + reach + 1, max(0, c - reach) : c + reach + 1].any())


def find_plan(
    parts: Names, scale: float | None = None, marks: Sequence[tuple[float, float]] = ()
) -> FoundPlan:
    """The rooms and openings of a plan, from a map of PLAN_PARTS numbers. `scale`: pixels per
    metre when it is known (from written areas), else it is worked out from the doors. `marks`:
    where the names of rooms are written."""
    numbers, found = rooms(parts)
    if marks:
        split(numbers, found, INSIDE[parts], marks)
    high, wide = parts.shape
    scale = scale or _metre(parts, numbers, found)
    if scale is None:
        return FoundPlan()
    mended = _without_patches(parts, scale)
    if mended is not parts:
        parts = mended
        numbers, found = rooms(parts)
        if marks:
            split(numbers, found, INSIDE[parts], marks)
    outside = _open_ground(parts, scale) | (numbers == NO_ROOM)
    boxes = on_grid(numbers, outside, scale)
    for n in range(len(found), max(boxes, default=0) + 1):  # what stood between the rooms
        for x0, y0, x1, y1 in boxes.get(n, ()):
            spot = np.s_[y0:y1, x0:x1]
            numbers[spot] = np.where(INSIDE[parts[spot]] & (numbers[spot] < 0), n, numbers[spot])
    kept = sorted(boxes)[:MOST_ROOMS]
    out = [
        FoundRoom(
            f"R{n + 1}",
            tuple((x0 / wide, y0 / high, x1 / wide, y1 / high) for x0, y0, x1, y1 in boxes[n]),
            float(grown(numbers == n, 5).sum()),
        )
        for n in kept
    ]

    def room_at(x: float, y: float) -> int | None:
        """The room at a spot, None on a wall, -1 outside."""
        u, v = round(x), round(y)
        if not (0 <= u < wide and 0 <= v < high):
            return -1
        near = numbers[max(0, v - 4) : v + 5, max(0, u - 4) : u + 5]
        near = near[np.isin(near, kept)]
        if near.size:
            return int(np.bincount(near).argmax())
        return -1 if OPEN[parts[v, u]] else None

    pieces: list[_Opening] = []
    for kind in ("door", "window"):
        for x0, y0, x1, y1, count in labelled(parts == PLAN_PARTS.index(kind))[1]:
            if count < 12:
                continue
            flat = x1 - x0 >= y1 - y0  # the opening lies along the picture's width
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
            sides: list[int | None] = []
            for sign in (-1, 1):  # what is before and behind it
                seen = None
                for step in range(2, 22):
                    reach = sign * (step + (y1 - y0 if flat else x1 - x0) / 2)
                    seen = room_at(x, y + reach) if flat else room_at(x + reach, y)
                    if seen is not None:
                        break
                sides.append(seen)
            a, b = sides
            if a is None or b is None or a == b:
                continue
            span = (x0, x1) if flat else (y0, y1)
            pieces.append(_Opening(kind, a, b, flat, y if flat else x, *span, count))
    doors: list[FoundOpening] = []
    windows: list[FoundOpening] = []
    for o in _joined(pieces):
        room_no, other = max(o.a, o.b), min(o.a, o.b)
        mid, size = (o.lo + o.hi) / 2, o.hi - o.lo
        x, y = (mid / wide, o.across / high) if o.flat else (o.across / wide, mid / high)
        width = size / (wide if o.flat else high)
        ref = f"R{room_no + 1}"
        if o.kind == "door":
            behind = "outside" if other < 0 else f"R{other + 1}"
            doors.append(FoundOpening(ref, behind, x, y, width))
        elif other == -1:
            names = ("bottom", "top") if o.flat else ("right", "left")
            side = names[0] if o.a != -1 else names[1]  # the room is above or left of it
            windows.append(FoundOpening(ref, side, x, y, width))
    return FoundPlan(out, doors, windows, scale, _stairs(parts, scale), _outer_wall(parts, scale))


def _outer_wall(parts: Names, scale: float) -> float | None:
    """How thick the outer walls are drawn, in pixels: the most common way through a wall from
    the outside to the inside, along the rows and columns of the picture."""
    wall, open_ = parts == PLAN_PARTS.index("wall"), OPEN[parts]
    most = max(3, round(THICKEST * scale))
    seen = np.zeros(most + 2)
    for solid, outside in ((wall, open_), (wall.T, open_.T)):
        edges = np.diff(np.pad(solid.astype(np.int8), ((0, 0), (1, 1))), axis=1)
        (r, a), (_, b) = np.nonzero(edges == 1), np.nonzero(edges == -1)
        inner = (a > 0) & (b < solid.shape[1]) & (b - a <= most)
        r, a, b = r[inner], a[inner], b[inner]
        through = outside[r, a - 1] & INSIDE[parts if solid is wall else parts.T][r, b]
        through |= outside[r, b] & INSIDE[parts if solid is wall else parts.T][r, a - 1]
        seen += np.bincount((b - a)[through], minlength=most + 2)
    if seen.sum() < 50:
        return None
    return float(np.convolve(seen, np.ones(3), "same").argmax())


def _without_patches(parts: Names, scale: float) -> Names:
    """The names with small patches of open ground beside a stair turned into floor: the stripes
    of a stair look like a terrace, and with a terrace in it a hall is no room. The same map when
    there are none."""
    out, stair = parts, PLAN_PARTS.index("stair")
    number, patches = labelled(OPEN[parts])
    for n, (x0, y0, x1, y1, size) in enumerate(patches):
        if size >= SHUT_IN * scale**2:
            continue
        spot = np.s_[max(0, y0 - 2) : y1 + 2, max(0, x0 - 2) : x1 + 2]
        mine = number[spot] == n
        edge = grown(mine, 1) & ~mine
        if edge.any() and (parts[spot][edge] == stair).mean() > 0.25:
            out = parts.copy() if out is parts else out
            out[spot][mine] = PLAN_PARTS.index("floor")
    return out


def _open_ground(parts: Names, scale: float) -> Mask:
    """What is surely not house. The stripes of a stair look like a terrace: a small patch of open
    ground with the house all around it is none."""
    ground = OPEN[parts]
    high, wide = ground.shape
    number, patches = labelled(ground)
    shut = [
        n
        for n, (x0, y0, x1, y1, size) in enumerate(patches)
        if x0 > 0 and y0 > 0 and x1 < wide and y1 < high and size < SHUT_IN * scale**2
    ]
    return np.asarray(ground & ~np.isin(number, shut), bool)


def _stairs(parts: Names, scale: float) -> tuple[Fractions, ...]:
    """Where stairs are drawn; a stair broken by a railing or its arrow is one."""
    high, wide = parts.shape
    seen = grown(parts == PLAN_PARTS.index("stair"), max(1, round(0.15 * scale)))
    found = [s for s in labelled(seen)[1] if s[4] >= STAIR_LEAST * scale**2]
    found.sort(key=lambda s: (-s[4], s))
    return tuple((s[0] / wide, s[1] / high, s[2] / wide, s[3] / high) for s in found[:4])


@dataclass(frozen=True)
class FoundThing:
    what: str
    box: Fractions


# How long and how wide things are on real plans, in metres (generous: they only sort out what
# cannot be one).
SIZES = {
    "bed": ((1.5, 2.7), (0.7, 2.5)),
    "sofa": ((0.6, 4.2), (0.55, 3.2)),
    "table": ((0.3, 3.5), (0.25, 1.8)),
    "chair": ((0.3, 0.9), (0.25, 0.8)),
    "tv": ((0.7, 3.6), (0.15, 0.8)),
    "cupboard": ((0.5, 5.0), (0.25, 1.0)),
    "kitchen": ((0.5, 7.0), (0.4, 3.0)),
    "desk": ((0.8, 2.6), (0.4, 1.3)),
    "toilet": ((0.45, 1.0), (0.3, 0.7)),
    "basin": ((0.35, 1.8), (0.3, 0.8)),
    "bath": ((1.2, 2.3), (0.6, 1.6)),
    "shower": ((0.65, 1.9), (0.6, 1.4)),
    "car": ((3.2, 6.0), (1.3, 2.6)),
}
DOOR = 0.9  # metres: how wide a door is usually drawn, frame included
DRAWN = 0.05  # of a thing's place is lines at least
THICKEST = 0.8  # m: a thicker outer wall is something else
SHUT_IN = 4.0  # m2: a larger open space inside a house may be a courtyard
THIN_DOOR = 0.75  # of the usual door: thinner is no door to the outside
STAIR_LEAST = 1.5  # m2: less is a step or a striped thing
TYPICAL_ROOM = 14.0  # m2: the middle one of a house's rooms
DISAGREE = 1.35  # doors this many times off the typical room were not read well


def metre(parts: Names) -> float | None:
    """Pixels per metre in a map of PLAN_PARTS numbers; None when it shows no plan."""
    numbers, found = rooms(parts)
    return _metre(parts, numbers, found)


def _metre(parts: Names, numbers: NDArray[np.int_], found: list[Room]) -> float | None:
    """Doors give the size closely when they are read whole, and a wildly wrong one when their
    drawing broke into pieces; the rooms are never far off. So: the doors, unless the rooms
    speak clearly against them (measured on nine real plans, docs/recognizer.md)."""
    areas = []
    for n, room in enumerate(found):
        x0, y0, x1, y1 = room.box
        whole = (x1 - x0) * (y1 - y0) * parts.size
        mine = int(grown(numbers == n, 5).sum())
        areas.append(whole if mine >= 0.85 * whole else mine)  # an angled room: its own floor
    areas.sort()
    if not areas:
        return None
    by_rooms = float((areas[len(areas) // 2] / TYPICAL_ROOM) ** 0.5)
    doors = labelled(parts == PLAN_PARTS.index("door"))[1]
    long = sorted(max(x1 - x0, y1 - y0) for x0, y0, x1, y1, n in doors if n >= 12)
    if not long:
        return by_rooms
    long = [v for v in long if v >= 0.5 * long[len(long) // 2]]  # without crumbs
    by_doors = long[len(long) // 2] / DOOR
    apart = max(by_doors / by_rooms, by_rooms / by_doors)
    return by_doors if apart <= DISAGREE else by_rooms


def ink_of(grey: NDArray[np.float32], texts: Sequence[Fractions] = (), least: float = 0.04) -> Mask:
    """Where lines are drawn: a clear step in brightness (0..1), without those of letters."""
    high, wide = grey.shape
    ink = np.zeros(grey.shape, bool)
    ink[:, 1:] |= np.abs(np.diff(grey, axis=1)) > least
    ink[1:] |= np.abs(np.diff(grey, axis=0)) > least
    for x0, y0, x1, y1 in texts:
        ink[
            max(0, int(y0 * high) - 2) : int(y1 * high) + 3,
            max(0, int(x0 * wide) - 2) : int(x1 * wide) + 3,
        ] = False
    return ink


def find_things(
    names: Names,
    scale: float | None = None,
    ink: Mask | None = None,
    smallest: float = 0.00012,
) -> list[FoundThing]:
    """What stands on the plan: the connected areas of each kind in a map of THINGS numbers. With
    the `scale` (pixels per metre) what cannot have that size is left out; with the `ink`
    (`ink_of`) what is not drawn: a model sees sofas on an empty floor at times."""
    high, wide = names.shape
    found: list[tuple[int, str, tuple[int, int, int, int]]] = []
    for n, what in enumerate(THINGS):
        if not n:
            continue
        for x0, y0, x1, y1, count in labelled(names == n)[1]:
            box = (x1 - x0) * (y1 - y0)
            if count < smallest * high * wide or count < 0.35 * box:  # a speck, or a loose streak
                continue
            if scale is not None:
                long, short = (f(x1 - x0, y1 - y0) / scale for f in (max, min))
                (l0, l1), (s0, s1) = SIZES[what]
                if not (l0 <= long <= l1 and s0 <= short <= s1):
                    continue
            if ink is not None and ink[y0:y1, x0:x1].mean() < DRAWN:
                continue
            found.append((box, what, (x0, y0, x1, y1)))
    out: list[tuple[str, tuple[int, int, int, int]]] = []
    for box, what, (x0, y0, x1, y1) in sorted(found, reverse=True):
        inside = any(  # a detail of a larger thing (pillows, a car's windows)
            max(0, min(x1, b[2]) - max(x0, b[0])) * max(0, min(y1, b[3]) - max(y0, b[1]))
            > 0.6 * box
            for _, b in out
        )
        if not inside:
            out.append((what, (x0, y0, x1, y1)))
    return [
        FoundThing(what, (b[0] / wide, b[1] / high, b[2] / wide, b[3] / high)) for what, b in out
    ]


# --- room numbers -----------------------------------------------------------------------------

DIGIT = (16, 14)  # the size digits are compared at: rows, columns
ALIKE = 0.8  # how alike a sign and an example of a digit must be (1 = the same)


@dataclass(frozen=True)
class DigitExamples:
    """How digits look on drawings (`data/recognizer/digits.npz`, tools/recognizer/digits.py)."""

    shapes: NDArray[np.float32]  # one per row, as `digit_shape` gives them
    digits: NDArray[np.int_]


def digit_shape(grey: NDArray[np.float32]) -> NDArray[np.float32]:
    """A cut-out sign at one size, its mean 0 and its length 1: shapes compare by product."""
    high, wide = grey.shape
    rows, columns = DIGIT
    k = high / rows
    # Average over the small square each point stands for; the sign keeps its proportions.
    ys = (np.arange(rows * 2) + 0.5) * k / 2
    xs = wide / 2 + (np.arange(columns * 2) + 0.5 - columns) * k / 2
    dark = float(grey.max()) - grey
    fine = np.zeros((rows * 2, columns * 2), np.float32)
    inside = (xs >= 0) & (xs < wide)
    fine[:, inside] = dark[np.ix_(ys.astype(int).clip(0, high - 1), xs[inside].astype(int))]
    small = fine.reshape(rows, 2, columns, 2).mean((1, 3)).ravel()
    small = small - small.mean()
    return np.asarray(small / (float(np.linalg.norm(small)) or 1.0), np.float32)


def room_numbers(grey: NDArray[np.float32], examples: DigitExamples) -> list[tuple[int, Fractions]]:
    """The numbers 1-40 that stand alone on a drawing, with their places. `grey`: the picture,
    1 = white, its longest side about 1600 pixels."""
    high, wide = grey.shape
    ink = grey < float(np.median(grey)) - 0.27
    signs: list[tuple[int, tuple[int, int, int, int]]] = []
    for x0, y0, x1, y1, count in labelled(ink)[1]:
        w, h = x1 - x0, y1 - y0
        if not (0.012 * high < h < 0.045 * high and 0.25 * h < w < 0.95 * h):
            continue
        if count < 0.12 * w * h:
            continue
        shape = digit_shape(grey[max(0, y0 - 2) : y1 + 2, max(0, x0 - 2) : x1 + 2])
        like = examples.shapes @ shape
        if float(like.max()) >= ALIKE:
            signs.append((int(examples.digits[int(like.argmax())]), (x0, y0, x1, y1)))
    out: list[tuple[int, Fractions]] = []
    signs.sort(key=lambda s: s[1])
    used: set[int] = set()
    for i, (digit, (x0, y0, x1, y1)) in enumerate(signs):
        if i in used:
            continue
        h, number, end = y1 - y0, digit, x1
        for j in range(i + 1, len(signs)):  # the second digit of 10, 11, ...
            other, b = signs[j]
            near = -0.1 * h < b[0] - end < 0.5 * h and abs(b[1] - y0) + abs(b[3] - y1) < 0.4 * h
            if j not in used and number < 10 and near:
                number, end = 10 * number + other, b[2]
                used.add(j)
        m = round(0.35 * h)
        around = ink[max(0, y0 - m) : y1 + m, max(0, x0 - m) : end + m].sum()
        own = ink[y0:y1, x0:end].sum()
        if around - own <= 0.12 * own and 1 <= number <= MOST_ROOMS:
            out.append((number, (x0 / wide, y0 / high, end / wide, y1 / high)))
    return out
