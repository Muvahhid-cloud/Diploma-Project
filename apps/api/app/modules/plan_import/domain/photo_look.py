"""What a photo of the house on the page says about its look (docs/recognizer.md): the kind of
roof and the colours of the walls and the roof. Pure: the trained models run in the adapter.

A photo never says where a wall stands: the plan does. What is unsure is left out, and the house
is built as without a photo."""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from app.modules.building.enums import RoofType
from app.modules.plan_import.domain.plan_map import Names, labelled
from app.modules.plan_import.domain.plan_page import SHEET_PARTS

Values = NDArray[np.float32]
Fractions = tuple[float, float, float, float]

#: The names of the photo model, in its order (`evals.recognizer.render.CLASSES`).
PHOTO_PARTS = (
    *("sky", "wall", "roof", "window", "door", "garage_door", "porch", "plant", "ground"),
    *("chimney", "fence", "neighbour", "vehicle", "person", "object"),
)
HOUSE = tuple(
    PHOTO_PARTS.index(p)
    for p in ("wall", "roof", "window", "door", "garage_door", "porch", "chimney")
)
#: The kinds of the roof model, in its order. A gable is learned from its end and its long side.
ROOF_KINDS = (RoofType.FLAT, RoofType.HIP, RoofType.SHED, RoofType.GABLE, RoofType.GABLE)
SMALLEST_PICTURE = 0.03  # of the page
LEAST_WALL = 0.08  # of a photo of a house
LEAST_OUTSIDE = 0.02  # sky or roof: a photo of a room has neither
SURE = 0.6  # how sure the roof's kind must be ...
#: ... and signs of a flat roof, which the model often takes for a gable seen from its long side:
#: a level top edge over most of the house, and hardly any roof to see under it.
LEVEL, THIN = 0.7, 0.1
MOSTLY_LEVEL = 0.5  # enough when the model is not sure
COLOR_PIXELS = 300


@dataclass(frozen=True)
class PhotoSeen:
    """One photo as the models see it: the names of its pixels, its colours (0..1, height x width
    x 3) and how likely each of ROOF_KINDS is."""

    parts: Names
    colors: Values
    roof: tuple[float, ...]


@dataclass(frozen=True)
class PhotoLook:
    roof: RoofType
    roof_color: str | None
    wall_color: str | None


def _covered(box: Fractions, plan: Fractions) -> float:
    """The share of a box that a floor plan covers."""
    wide = min(box[2], plan[2]) - max(box[0], plan[0])
    high = min(box[3], plan[3]) - max(box[1], plan[1])
    return max(0.0, wide) * max(0.0, high) / ((box[2] - box[0]) * (box[3] - box[1]))


def pictures_on(areas: Names, plans: Sequence[Fractions] = ()) -> list[Fractions]:
    """The photos and renders on a page, the largest first, as fractions of it. What mostly lies
    on one of its floor `plans` is a coloured drawing, no photo."""
    high, wide = areas.shape
    _, found = labelled(areas == SHEET_PARTS.index("picture"))
    kept = [
        (x0 / wide, y0 / high, x1 / wide, y1 / high)
        for x0, y0, x1, y1, count in found
        if count >= SMALLEST_PICTURE * high * wide and count >= 0.6 * (x1 - x0) * (y1 - y0)
    ]
    kept = [b for b in kept if all(_covered(b, p) < 0.5 for p in plans)]
    return sorted(kept, key=lambda b: (-(b[2] - b[0]) * (b[3] - b[1]), b))


def shows_a_house(parts: Names) -> bool:
    """A house from outside: walls, and sky or a roof above them."""

    def share(*names: str) -> float:
        return float(np.isin(parts, [PHOTO_PARTS.index(n) for n in names]).mean())

    return share("wall") >= LEAST_WALL and share("sky", "roof") >= LEAST_OUTSIDE


def _color(photo: PhotoSeen, part: str) -> str | None:
    """The usual colour of a part in the light: of the brighter half of its pixels."""
    mine = photo.colors[photo.parts == PHOTO_PARTS.index(part)]
    if len(mine) < COLOR_PIXELS:
        return None
    light = mine.sum(1)
    red, green, blue = (np.median(mine[light >= np.median(light)], axis=0) * 255).round()
    return f"#{int(red):02x}{int(green):02x}{int(blue):02x}"


def top_edge(parts: Names) -> tuple[float, float]:
    """How much of the house's top edge is level (0..1), and how thick the roof looks there, as
    a share of the height of the house."""
    house = np.isin(parts, HOUSE)
    high, wide = parts.shape
    cols = np.flatnonzero(house.sum(0) > high / 12)
    rows = np.flatnonzero(house.sum(1) > wide / 32)
    step = max(2, round(wide / 14))
    if len(cols) <= step or not len(rows):
        return 0.0, 0.0
    top = house[:, cols].argmax(0)
    spans = np.lib.stride_tricks.sliding_window_view(top, step)
    level = float((np.ptp(spans, axis=1) <= high / 90).mean())
    roof = (parts[:, cols] == PHOTO_PARTS.index("roof")).sum(0).mean()
    return level, float(roof / (rows[-1] - rows[0] + 1))


def roof_kind(photo: PhotoSeen) -> dict[RoofType, float]:
    """How likely each kind of roof is on one photo."""
    shares: dict[RoofType, float] = {}
    for kind, share in zip(ROOF_KINDS, photo.roof, strict=True):
        shares[kind] = shares.get(kind, 0.0) + share
    best = max(shares, key=lambda k: shares[k])
    level, thick = top_edge(photo.parts)
    looks_flat = level >= LEVEL and thick <= THIN and best != RoofType.HIP
    if looks_flat or (shares[best] < SURE and level >= MOSTLY_LEVEL):
        return {RoofType.FLAT: 1.0}
    return shares


def look_of(photos: Sequence[PhotoSeen]) -> PhotoLook | None:
    """The look all photos of the house show together; None without a photo of a house. The
    first (largest) photo gives the colours."""
    photos = [p for p in photos if shows_a_house(p.parts)]
    if not photos:
        return None
    sure: dict[RoofType, float] = {}
    for p in photos:
        for kind, share in roof_kind(p).items():
            sure[kind] = sure.get(kind, 0.0) + share
    roof = max(sure, key=lambda k: sure[k])
    return PhotoLook(
        roof,
        _color(photos[0], "roof") if roof != RoofType.FLAT else None,  # nobody sees it
        _color(photos[0], "wall"),
    )
