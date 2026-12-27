"""Both finders together: boxes from the window finder, shapes from the what-is-what finder.

- A clear opening of the what-is-what finder decides: boxes that disagree with it (things in a lit
  room, single panes, a box around a whole arch) are replaced by it.
- Elsewhere a box counts when the window finder is sure of it and it lies on the house."""

from dataclasses import dataclass

import numpy as np
from parts_net import PARTS

Box = tuple[float, float, float, float]
OPENING = np.array([p in ("window", "door", "garage_door") for p in PARTS])
WALLS = OPENING | np.array([p == "wall" for p in PARTS])


@dataclass(frozen=True)
class Rules:
    on_house: float = 0.5  # share of a box that is wall or opening
    sure: float = (
        0.45  # a box counts when how sure the finder is, times this look at it, reaches it
    )
    trust: float = 0.4  # how much the finder is believed where no opening is seen
    clear: float = 0.78  # share of its own box that a clear opening fills
    smallest: float = 0.0012  # of the picture: smaller shapes are not added
    same: float = 0.5  # overlap of a box and a clear opening that are one thing


Shape = tuple[int, int, int, int, int]  # x0, y0, x1, y1 and the number of pixels


def labelled(mask: np.ndarray) -> tuple[np.ndarray, list[Shape]]:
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
    return out, [tuple(b) for b in boxes]


def shapes(mask: np.ndarray) -> list[Shape]:
    return labelled(mask)[1]


def together(
    boxes: list[tuple[Box, float]], parts: np.ndarray, rules: Rules | None = None
) -> list[Box]:
    """The openings of the house, as fractions of the picture. A box comes with how sure the
    window finder is of it (0..1)."""
    r = rules or Rules()
    high, wide = parts.shape
    size = np.array((wide, high, wide, high))
    kept: list[np.ndarray] = []
    for box, sure in boxes:
        x0, y0, x1, y1 = (int(v) for v in np.round(np.array(box) * size))
        inside = parts[y0 : max(y0 + 1, y1), x0 : max(x0 + 1, x1)]
        if not inside.size or WALLS[inside].mean() < r.on_house:
            continue
        if sure * (r.trust + (1 - r.trust) * OPENING[inside].mean()) >= r.sure:
            kept.append(np.array(box) * size)

    def area(a: np.ndarray) -> float:
        return float((a[2] - a[0]) * (a[3] - a[1]))

    def shared(a: np.ndarray, b: np.ndarray) -> float:
        w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        return max(0.0, w) * max(0.0, h)

    for x0, y0, x1, y1, count in shapes(OPENING[parts]):
        whole = np.array((x0, y0, x1, y1), float)
        if count < r.clear * area(whole) or area(whole) < r.smallest * wide * high:
            continue
        if min(x1 - x0, y1 - y0) < 6:
            continue
        near = [b for b in kept if shared(b, whole) > 0.5 * min(area(b), area(whole))]
        if any(
            shared(b, whole) >= r.same * (area(b) + area(whole) - shared(b, whole)) for b in near
        ):
            extra = [b for b in near if area(b) < 0.4 * area(whole)]  # a pane or a thing in it
            kept = [b for b in kept if not any(b is e for e in extra)]
            continue
        inside_it = [b for b in near if area(b) < area(whole)]
        if len(inside_it) > 1 and sum(area(b) for b in inside_it) > 0.6 * area(whole):
            continue  # windows side by side that melted into one shape
        kept = [b for b in kept if not any(b is n for n in near)] + [whole]
    return [tuple((b / size).tolist()) for b in kept]
