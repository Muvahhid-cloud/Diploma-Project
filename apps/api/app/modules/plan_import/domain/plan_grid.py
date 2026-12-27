"""Room areas on a picture → rooms on one grid of wall lines (docs/recognizer.md, "Floor plans").

A room box by itself is a little too small or too large, and boxes pushed together afterwards
overlap or leave gaps. Here the walls are shared from the start: every wall is split along its
middle between what lies on both sides, those middles become a few straight lines, and every
cell between the lines belongs to one room or to the outside. Pure numpy, like `plan_map.py`."""

import numpy as np
from numpy.typing import NDArray

Labels = NDArray[np.int_]  # a room number per pixel or cell, OUT outside, FREE undecided
OUT, FREE = -1, -2
Cells = tuple[int, int, int, int]  # x0, y0, x1, y1

LINE = 0.35  # metres: how far the pieces of one wall line lie apart
APART = 0.75  # metres between two wall lines: a narrower space would be read as a thick wall
LONG = 0.6  # metres of wall that a line needs
HOLE = 1.0  # m2: a smaller space that belongs to no room goes to its neighbours
BESIDE = 0.25  # of the house: a smaller part standing apart is a balcony or a shed


def spread(labels: Labels, stay: NDArray[np.bool_] | None = None) -> Labels:
    """FREE pixels go to what is nearest, step by step from all sides: walls split in the middle.
    Nothing spreads from where it has to `stay`."""
    if stay is not None:
        return _within(labels, stay)
    out = np.pad(labels, 1, constant_values=OUT)
    for _ in range(2 * max(labels.shape)):
        free = out == FREE
        if not free.any():
            break
        new = out.copy()
        for axis, way in ((0, 1), (0, -1), (1, 1), (1, -1)):
            near = np.roll(out, way, axis)
            take = free & (new == FREE) & (near != FREE)
            new[take] = near[take]
        out = new
    return out[1:-1, 1:-1]


def _within(labels: Labels, stay: NDArray[np.bool_]) -> Labels:
    out = np.pad(np.where(stay, FREE, labels), 1, constant_values=FREE)
    closed = np.pad(stay, 1, constant_values=True)
    for _ in range(2 * max(labels.shape)):
        free = (out == FREE) & ~closed
        new = out.copy()
        for axis, way in ((0, 1), (0, -1), (1, 1), (1, -1)):
            near = np.roll(out, way, axis)
            take = free & (new == FREE) & (near != FREE)
            new[take] = near[take]
        if (new == out).all():
            break
        out = new
    return out[1:-1, 1:-1]


def _lines(change: NDArray[np.bool_], scale: float) -> list[int]:
    """Where walls stand across the last axis: places where much of the picture changes rooms."""
    weight = change.sum(0).astype(float)
    reach = max(1, round(LINE * scale / 2))
    near = np.convolve(weight, np.ones(2 * reach + 1), "same")
    found: list[int] = []
    while near.max(initial=0.0) >= LONG * scale:
        at = int(near.argmax())
        a, b = max(0, at - reach), min(len(weight), at + reach + 1)
        middle = round(float(np.average(np.arange(a, b), weights=weight[a:b])))
        weight[a:b] = 0
        near = np.convolve(weight, np.ones(2 * reach + 1), "same")
        if all(abs(middle - f) >= APART * scale for f in found):
            found.append(middle)
    return sorted(found)


def _pieces(cells: Labels) -> list[tuple[int, list[tuple[int, int]]]]:
    """The connected areas of the cells: their label and cells, in reading order."""
    seen = np.zeros(cells.shape, bool)
    out: list[tuple[int, list[tuple[int, int]]]] = []
    for start in np.ndindex(cells.shape):
        if seen[start]:
            continue
        label, todo, mine = int(cells[start]), [(start[0], start[1])], []
        seen[start] = True
        while todo:
            r, c = todo.pop()
            mine.append((r, c))
            for v in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
                if (
                    0 <= v[0] < cells.shape[0]
                    and 0 <= v[1] < cells.shape[1]
                    and not seen[v]
                    and cells[v] == label
                ):
                    seen[v] = True
                    todo.append(v)
        out.append((label, sorted(mine)))
    return out


def _around(cells: Labels, mine: list[tuple[int, int]]) -> set[int]:
    """What lies on the sides of some cells; the picture's edge counts as outside."""
    own, out = set(mine), set()
    for r, c in mine:
        for v in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if v not in own:
                inside = 0 <= v[0] < cells.shape[0] and 0 <= v[1] < cells.shape[1]
                out.add(int(cells[v]) if inside else OUT)
    return out


def _give(
    cells: Labels, mine: list[tuple[int, int]], xs: list[int], ys: list[int], *, rooms_only: bool
) -> bool:
    """Cells to the neighbour with the longest common side; False without one."""
    side: dict[int, int] = {}
    own = set(mine)
    for r, c in mine:
        high, wide = ys[r + 1] - ys[r], xs[c + 1] - xs[c]
        for v, long in (
            ((r - 1, c), wide),
            ((r + 1, c), wide),
            ((r, c - 1), high),
            ((r, c + 1), high),
        ):
            if v in own or not (0 <= v[0] < cells.shape[0] and 0 <= v[1] < cells.shape[1]):
                continue
            label = int(cells[v])
            if label >= 0 or not rooms_only:
                side[label] = side.get(label, 0) + long
    if not side:
        return False
    best = max(sorted(side), key=lambda k: side[k])
    for v in mine:
        cells[v] = best
    return True


def _corners(cells: Labels, xs: list[int], ys: list[int]) -> bool:
    """Areas that touch only at a corner cannot be built: the smaller cell changes hands."""
    for r in range(cells.shape[0] - 1):
        for c in range(cells.shape[1] - 1):
            a, b, d, e = cells[r, c], cells[r, c + 1], cells[r + 1, c], cells[r + 1, c + 1]
            for one, other, p, q in ((a, e, b, d), (b, d, a, e)):
                if one != other or p == one or q == one:
                    continue
                spots = ((r, c + 1), (r + 1, c)) if one is a else ((r, c), (r + 1, c + 1))
                small = min(
                    spots, key=lambda v: ((ys[v[0] + 1] - ys[v[0]]) * (xs[v[1] + 1] - xs[v[1]]), v)
                )
                cells[small] = one
                return True
    return False


def on_grid(numbers: Labels, outside: NDArray[np.bool_], scale: float) -> dict[int, list[Cells]]:
    """Every room as boxes on common wall lines, in pixels, the largest box first. `numbers`: the
    room of a pixel (-1 = none), `outside`: what is surely not house, `scale`: pixels per metre.
    Spaces inside the house that no room claimed get new numbers."""
    labels = np.where(numbers >= 0, numbers, np.where(outside, OUT, FREE))
    full = spread(labels)
    framed = np.pad(full, 1, constant_values=OUT)
    xs = _lines(framed[:, 1:] != framed[:, :-1], scale)
    ys = _lines((framed[1:] != framed[:-1]).T, scale)
    if len(xs) < 2 or len(ys) < 2:
        return {}
    many = int(full.max(initial=0)) + 2
    cells = np.full((len(ys) - 1, len(xs) - 1), OUT, int)
    for r, c in np.ndindex(cells.shape):
        spot = full[ys[r] : ys[r + 1], xs[c] : xs[c + 1]]
        cells[r, c] = int(np.bincount(spot.ravel() + 1, minlength=many).argmax()) - 1

    def area(mine: list[tuple[int, int]]) -> float:
        return sum((ys[r + 1] - ys[r]) * (xs[c + 1] - xs[c]) for r, c in mine) / scale**2

    parts = [p for p in _pieces(np.where(cells >= 0, 1, 0)) if p[0]]
    house = max((area(mine) for _, mine in parts), default=0.0)
    for _, mine in parts:
        if area(mine) < BESIDE * house:
            for v in mine:
                cells[v] = OUT
    edge = (0, cells.shape[0] - 1), (0, cells.shape[1] - 1)
    for _ in range(4 * cells.size):
        pieces = _pieces(cells)
        largest: dict[int, float] = {}
        for label, mine in pieces:
            largest[label] = max(largest.get(label, 0.0), area(mine))
        changed = False
        for label, mine in sorted(pieces, key=lambda p: (area(p[1]), p[1])):
            if label == OUT:
                closed = all(r not in edge[0] and c not in edge[1] for r, c in mine)
                if closed and area(mine) < HOLE:
                    changed = _give(cells, mine, xs, ys, rooms_only=True)
                elif closed:  # a stair or a space nobody read: a room of its own
                    new = int(cells.max()) + 1
                    for v in mine:
                        cells[v] = new
                    changed = True
            elif area(mine) < largest[label]:  # a torn-off bit of a room
                changed = _give(cells, mine, xs, ys, rooms_only=False)
            elif len(_around(cells, mine)) == 1:  # a shaft inside a room: no room can have a hole
                changed = _give(cells, mine, xs, ys, rooms_only=True)
            if changed:
                break
        if not changed and not _corners(cells, xs, ys):
            break
    return {
        int(n): [(xs[a], ys[b], xs[c], ys[d]) for a, b, c, d in _boxes(cells == n, xs, ys)]
        for n in np.unique(cells[cells >= 0])
    }


def _boxes(mask: NDArray[np.bool_], xs: list[int], ys: list[int]) -> list[Cells]:
    """The cells of one room as few boxes, the largest first."""
    left, out = mask.copy(), []
    while left.any():
        best, most = (0, 0, 1, 1), -1
        for r, c in zip(*np.nonzero(left), strict=True):
            wide = left.shape[1]
            for r1 in range(int(r) + 1, left.shape[0] + 1):
                row = left[r1 - 1, c:wide]
                run = int(row.argmin()) if not row.all() else len(row)
                wide = min(wide, int(c) + run)
                if wide <= c:
                    break
                size = (xs[wide] - xs[c]) * (ys[r1] - ys[r])
                if size > most:
                    best, most = (int(c), int(r), wide, r1), size
        out.append(best)
        left[best[1] : best[3], best[0] : best[2]] = False
    return out
