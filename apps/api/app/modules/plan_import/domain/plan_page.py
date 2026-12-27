"""Where the floor plans stand on a whole page (docs/recognizer.md, "Several plans on one page").

A page can show pictures of the house, several floor plans and texts. The page reader names these
areas, but plans that stand close together become one area. The walls of one storey hang together
and those of two storeys do not: every connected set of walls inside the plan areas is one plan.
Pure: maps of names in, boxes out."""

from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from app.modules.plan_import.domain.plan_map import (
    PLAN_PARTS,
    Fractions,
    Mask,
    Names,
    Shape,
    labelled,
)

# In the order the page model was trained with.
SHEET_PARTS = ("paper", "picture", "plan", "text")
MOST_PLANS = 4  # `ImportReading` takes no more
DRAWN = 0.047  # a wall is darker or lighter than the paper beside it by this much (0..1) ...
DARK = 0.43  # ... or simply dark
NEAR = 0.01  # of the page's width: walls this close belong to one plan
PIECE_AWAY = 0.03  # of the page's width: a smaller piece this close to one plan only is part of it
SMALLEST_PLAN = 0.15  # of the largest one: less is an icon, a legend or a piece of a frame
AROUND = 0.12  # paper kept around the walls, of the plan's longer side: steps, sizes, a porch
LIST_AWAY = 0.35  # a list of rooms stands this close to its plan, of the page's width
PICTURE_SHARE = 0.1  # of the page: a picture this large makes it more than a plan alone

_WALLS = [PLAN_PARTS.index(n) for n in ("wall", "window", "door")]
_TERRACE = PLAN_PARTS.index("terrace")


def _drawn(grey: NDArray[np.float32]) -> Mask:
    """Where something is drawn: the brightness changes within two pixels, or it is dark."""
    around = np.pad(grey, 2, mode="edge")
    h, w = grey.shape
    spots = [around[y : y + h, x : x + w] for y in range(5) for x in range(5)]
    changes = np.max(spots, axis=0) - np.min(spots, axis=0)
    return np.asarray((changes > DRAWN) | (grey < DARK), bool)


def _at(names: Names, shape: tuple[int, ...]) -> Names:
    """A map at another size (nearest pixel)."""
    rows = np.arange(shape[0]) * names.shape[0] // shape[0]
    cols = np.arange(shape[1]) * names.shape[1] // shape[1]
    return np.asarray(names[rows[:, None], cols], np.int64)


def _size(b: Sequence[int]) -> int:
    return (b[2] - b[0]) * (b[3] - b[1])


def _apart(a: Sequence[int], b: Sequence[int]) -> int:
    """The gap between two boxes; negative when they overlap."""
    return max(max(a[0], b[0]) - min(a[2], b[2]), max(a[1], b[1]) - min(a[3], b[3]))


def _both(a: Sequence[int], b: Sequence[int]) -> list[int]:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _merged(boxes: list[list[int]], gap: int) -> list[list[int]]:
    """Boxes that overlap or nearly touch become one, until none do."""
    todo, done = list(boxes), []
    while todo:
        box = todo.pop()
        close = next((b for b in todo if _apart(b, box) < gap), None)
        if close is None:
            done.append(box)
            continue
        todo.remove(close)
        todo.append(_both(close, box))
        todo += done
        done = []
    return done


def _with_pieces(boxes: list[list[int]], pieces: list[list[int]], away: float) -> list[list[int]]:
    """Pieces of a plan that hang on it by a wall nobody saw."""
    out = [list(b) for b in boxes]
    for p in sorted(pieces, key=lambda p: min((_apart(p, b) for b in boxes), default=0)):
        near = [i for i, b in enumerate(out) if _apart(p, b) < away]
        if len(near) == 1:
            out[near[0]] = _both(out[near[0]], p)
    return out


def _shapes(mask: Mask, least: float) -> list[Shape]:
    return [s for s in labelled(mask)[1] if s[4] >= least]


def _with_terraces(box: list[int], terraces: list[Shape], gap: int) -> list[int]:
    """A terrace against the house belongs to its plan when it is no wider than the house."""
    out = box
    for t in terraces:
        across = min(t[2], box[2]) - max(t[0], box[0]) >= 0.9 * (t[2] - t[0])
        along = min(t[3], box[3]) - max(t[1], box[1]) >= 0.9 * (t[3] - t[1])
        if (across or along) and _apart(t, box) < gap and _size(t) < _size(box):
            out = _both(out, t)
    return out


def _roomy(i: int, boxes: list[list[int]], width: int, height: int) -> list[int]:
    """The box with some paper around it, but never more than half way to another plan."""
    box = boxes[i]
    more = round(AROUND * max(box[2] - box[0], box[3] - box[1]))
    out = [box[0] - more, box[1] - more, box[2] + more, box[3] + more]
    for j, b in enumerate(boxes):
        if j == i:
            continue
        beside = min(b[3], out[3]) > max(b[1], out[1])
        above = min(b[2], out[2]) > max(b[0], out[0])
        if beside and b[0] >= box[2]:
            out[2] = min(out[2], (box[2] + b[0]) // 2)
        if beside and b[2] <= box[0]:
            out[0] = max(out[0], (box[0] + b[2]) // 2)
        if above and b[1] >= box[3]:
            out[3] = min(out[3], (box[3] + b[1]) // 2)
        if above and b[3] <= box[1]:
            out[1] = max(out[1], (box[1] + b[3]) // 2)
    return [max(0, out[0]), max(0, out[1]), min(width, out[2]), min(height, out[3])]


def _with_list(
    box: list[int], others: list[list[int]], texts: list[Shape], width: int
) -> list[int]:
    """The list of rooms beside a plan is read with it, unless another plan stands between."""
    out = box
    for t in texts:
        level = min(t[3], box[3]) - max(t[1], box[1]) >= 0.6 * (t[3] - t[1])
        tall = t[3] - t[1] >= 0.15 * (box[3] - box[1])
        if not (level and tall and _apart(t, box) < LIST_AWAY * width):
            continue
        wider = _both(out, t)
        if all(_apart(wider, o) >= 0 for o in others):
            out = wider
    return out


def plans_on(areas: Names, parts: Names, grey: NDArray[np.float32]) -> list[Fractions] | None:
    """The floor plans on a page as boxes, from the top left; empty when there is none, and None
    when the page is one floor plan and nothing else (it is read as it is).

    `areas`: SHEET_PARTS of the page; `parts`: PLAN_PARTS of the same page, `grey`: how bright it
    is (0..1), both at one size."""
    h, w = parts.shape
    area = _at(areas, parts.shape)
    walls = np.isin(parts, _WALLS) & (area == SHEET_PARTS.index("plan")) & _drawn(grey)
    gap = max(1, round(NEAR * w))
    boxes = [list(s[:4]) for s in _shapes(walls, 12)]
    largest = max((_size(b) for b in boxes), default=0)
    found = _merged([b for b in boxes if _size(b) >= 0.01 * largest], gap)
    largest = max((_size(b) for b in found), default=0)
    boxes = [b for b in found if _size(b) >= SMALLEST_PLAN * largest and _size(b) > 0.02 * w * w]
    boxes = sorted(boxes, key=_size, reverse=True)[:MOST_PLANS]
    pieces = [p for p in found if p not in boxes and _size(p) >= 0.02 * largest]
    boxes = _with_pieces(boxes, pieces, PIECE_AWAY * w)
    pictures = float((area == SHEET_PARTS.index("picture")).mean())
    if len(boxes) == 1 and pictures < PICTURE_SHARE:
        return None
    terraces = _shapes((parts == _TERRACE) & (area == SHEET_PARTS.index("plan")), 0.001 * w * h)
    boxes = _merged([_with_terraces(b, terraces, 2 * gap) for b in boxes], 0)
    roomy = [_roomy(i, boxes, w, h) for i in range(len(boxes))]
    texts = _shapes(area == SHEET_PARTS.index("text"), 0.0005 * w * h)
    out = [_with_list(b, [o for o in roomy if o is not b], texts, w) for b in roomy]
    out.sort(key=lambda b: (round(4 * b[1] / h), b[0], b[1]))
    return [(b[0] / w, b[1] / h, b[2] / w, b[3] / h) for b in out]
