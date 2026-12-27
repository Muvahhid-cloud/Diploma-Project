"""Walls photographed at an angle, straightened (docs/plan-import.md §6.18, decision 26).

A photo from a street corner shows two sides of a house, each getting smaller with distance. The
AI marks a wall's two vertical edges (top and bottom of each) and the openings on it; the edges'
drawn heights then give everything else, because equal heights look smaller in proportion to
their distance:

- where along the wall an opening really is (`WallMark.along`) and how high (`WallMark.up`);
- whether the two edges can belong to one wall at all (`believable`): its top and bottom lines
  meet at the height of the camera. When they cannot, the openings are kept by number, order and
  storey only (`loose_openings`), measured by their own rows.

The wall's length is not taken from an angled view: small errors of the marked edges change it
too much (tried on the test pictures: worse than the size read by eye).

Assumes upright verticals (a level or corrected photo) and no lens distortion. Pure.
"""

from statistics import median
from typing import Any

from pydantic import Field, model_validator

from app.modules.building.specification import ShellOpening, ShellVolume
from app.modules.plan_import.domain.marks_base import (
    ColorText,
    Fraction,
    Mark,
    OpeningMark,
    ViewSide,
    fractions,
    valid,
)

#: Height of the camera above the ground (m): a wall's top and bottom lines meet at it. Marked
#: edges that say otherwise are wrong (a low garage's edge joined to the tall house's).
EYE_HEIGHT = (0.3, 6.0)
#: A gap this large (share of the wall's drawn height) between two openings splits two storeys.
ROW_GAP = 0.3
DOOR_HEIGHT = 2.1
#: How far off a marked edge's height usually is (share of the height).
MARK_ERROR = 0.06


class WallMark(Mark):
    """One whole wall of a box, from the ground to under the roof's edge."""

    volume: str = Field(max_length=40)
    facade: ViewSide
    left_x: float = Fraction
    left_top_y: float = Fraction
    left_bottom_y: float = Fraction
    right_x: float = Fraction
    right_top_y: float = Fraction
    right_bottom_y: float = Fraction
    openings: list[OpeningMark] = Field(default_factory=list, max_length=30)
    #: The user put the edges right on the picture (§6.19): they are believed as they are.
    checked: bool = False

    @model_validator(mode="before")
    @classmethod
    def _tolerant(cls, data: object) -> object:
        if isinstance(data, dict) and isinstance(data.get("openings"), list):
            return {**data, "openings": [o for o in data["openings"] if valid(OpeningMark, o)]}
        return data

    @model_validator(mode="after")
    def _is_a_wall(self) -> "WallMark":
        if self.right_x - self.left_x < 0.01:
            raise ValueError("left_x must be left of right_x")
        if self.left_height < 0.02 or self.right_height < 0.02:
            raise ValueError("a wall's top_y must be above its bottom_y at both edges")
        return self

    @property
    def left_height(self) -> float:
        return self.left_bottom_y - self.left_top_y

    @property
    def right_height(self) -> float:
        return self.right_bottom_y - self.right_top_y

    def _share(self, x: float) -> float:
        return (x - self.left_x) / (self.right_x - self.left_x)

    def along(self, x: float) -> float:
        """The true place along the wall of a point at `x`: 0 = the left edge, 1 = the right."""
        s = self._share(x)
        near = s * self.right_height + (1 - s) * self.left_height
        return s * self.right_height / near if near > 0 else s

    def up(self, x: float, y: float) -> float:
        """The share of the wall's height a point is at."""
        s = self._share(x)
        top = self.left_top_y + s * (self.right_top_y - self.left_top_y)
        bottom = self.left_bottom_y + s * (self.right_bottom_y - self.left_bottom_y)
        return (bottom - y) / (bottom - top)


def believable(w: WallMark, height_m: float) -> bool:
    """The two marked edges can belong to one wall of that height, seen from eye height: the far
    edge's foot is drawn higher in proportion to how much smaller that edge is. Edges the user
    checked always can."""
    if w.checked:
        return True
    shrink = w.right_height - w.left_height
    slack = MARK_ERROR * max(w.left_height, w.right_height)
    foot = w.right_bottom_y - w.left_bottom_y
    ends = [eye / height_m * s for eye in EYE_HEIGHT for s in (shrink - slack, shrink + slack)]
    return min(ends) <= foot <= max(ends)


class AngledMarks(Mark):
    """The walls an AI marked on one view taken at an angle."""

    walls: list[WallMark] = Field(default_factory=list, max_length=6)
    shutter_color: ColorText = None

    @model_validator(mode="before")
    @classmethod
    def _keep_usable(cls, data: object) -> object:
        """One bad wall is left out; it does not cost the view."""
        if not isinstance(data, dict) or not isinstance(data.get("walls"), list):
            return data
        data = fractions(data)
        kept = [w for w in data["walls"] if valid(WallMark, w)]
        if data["walls"] and not kept:
            raise ValueError("none of the walls has usable positions (0-1000)")
        return {**data, "walls": kept}


def named_by_place(view: AngledMarks, titled: ViewSide | None = None) -> AngledMarks:
    """The side walls named by where they stand beside the front or rear: seen from the street,
    a side wall right of the front is the right one; seen from the garden it is the left one. A
    title that names a side ("RIGHT VIEW") names the side wall. An AI often mixes these up."""

    def middle(w: WallMark) -> float:
        return (w.left_x + w.right_x) / 2

    ends = [w for w in view.walls if w.facade in ("front", "rear")]
    walls = []
    for w in view.walls:
        side: ViewSide = w.facade
        if side in ("left", "right"):
            if titled in ("left", "right"):
                side = titled
            elif ends:
                end = max(ends, key=lambda e: e.right_x - e.left_x)
                to_the_right = middle(w) > middle(end)
                side = "right" if to_the_right == (end.facade == "front") else "left"
        walls.append(w.model_copy(update={"facade": side}))
    return view.model_copy(update={"walls": walls})


def regrouped(view: AngledMarks) -> AngledMarks:
    """When the user moved a wall's edges, every opening of the view belongs to the wall it now
    lies on, not to the one the AI had put it on. One that lies on no wall stays where it was."""
    if not any(w.checked for w in view.walls):
        return view

    def holds(w: WallMark, o: OpeningMark) -> bool:
        x, y = (o.x0 + o.x1) / 2, (o.y0 + o.y1) / 2
        return w.left_x <= x <= w.right_x and -0.05 <= w.up(x, y) <= 1.05

    # Walls the user checked first; the AI's guess before other walls that hold it too.
    kept: list[list[OpeningMark]] = [[] for _ in view.walls]
    for n, wall in enumerate(view.walls):
        for o in wall.openings:
            on = [i for i, w in enumerate(view.walls) if holds(w, o)]
            best = min(on, key=lambda i: (not view.walls[i].checked, i != n, i), default=n)
            kept[best].append(o)
    walls = [w.model_copy(update={"openings": k}) for w, k in zip(view.walls, kept, strict=True)]
    return view.model_copy(update={"walls": walls})


def rows(openings: list[OpeningMark], w: WallMark) -> list[list[OpeningMark]]:
    """The openings of a wall whose edges cannot be believed, by storey, the lowest first: two
    rows of windows are clearly apart even then."""
    high = sorted(openings, key=lambda o: w.up((o.x0 + o.x1) / 2, (o.y0 + o.y1) / 2))
    out: list[list[OpeningMark]] = []
    last = None
    for o in high:
        at = w.up((o.x0 + o.x1) / 2, (o.y0 + o.y1) / 2)
        if last is None or at - last > ROW_GAP:
            out.append([])
        out[-1].append(o)
        last = at
    return out


def _row_scale(found: list[list[OpeningMark]], storey_height: float) -> float | None:
    """Metres per picture height from the openings themselves: the heads of two rows of windows
    are one storey apart, a door is about 2.1 m high."""
    if len(found) > 1:
        gap = median(o.y0 for o in found[0]) - median(o.y0 for o in found[1])
        if gap > 0.02:
            return storey_height / gap
    doors = [o.y1 - o.y0 for r in found for o in r if o.kind == "entrance"]
    return DOOR_HEIGHT / doors[0] if doors else None


def _kind(o: OpeningMark, facade: ViewSide, storey: int) -> str:
    if o.kind == "entrance":
        return "entrance" if facade == "front" and storey == 0 else "glass_door"
    return o.kind


def wall_openings(
    w: WallMark,
    v: ShellVolume,
    *,
    length: float,
    height_m: float,
    storey_height: float,
    shutters: str | None = None,
) -> list[ShellOpening]:
    """A believable wall's windows and doors at their true places on the box's facade."""
    out = []
    last = v.base_storey + v.storeys - 1
    for o in w.openings:
        a, b = w.along(o.x0), w.along(o.x1)
        middle = (o.x0 + o.x1) / 2
        if o.kind == "garage_door" or not 0 <= (a + b) / 2 <= 1:
            continue
        top, bottom = w.up(middle, o.y0) * height_m, w.up(middle, o.y1) * height_m
        storey = min(max(int(max((top + bottom) / 2, 0) // storey_height), v.base_storey), last)
        kind = _kind(o, w.facade, storey)
        out.append(
            ShellOpening.model_validate(
                {
                    "volume": v.key,
                    "facade": w.facade,
                    "storey": storey,
                    "center": round((a + b) / 2, 3),
                    "width_m": round(min(max((b - a) * length, 0.4), 8.0), 2),
                    "height_m": round(min(max(top - bottom, 0.4), 4.0), 2),
                    "sill_m": round(min(max(bottom - storey * storey_height, 0.0), 6.0), 2)
                    if kind == "window"
                    else None,
                    "kind": kind,
                    "shutters": shutters if o.shutters and kind != "entrance" else None,
                }
            )
        )
    return out


def loose_openings(
    w: WallMark, volumes: list[ShellVolume], *, storey_height: float, shutters: str | None = None
) -> list[ShellOpening]:
    """The openings of a wall whose edges cannot be believed: their number, order and storey are
    kept, on whichever box stands outermost there; heights come from the rows' own scale."""
    across = w.facade in ("front", "rear")
    from_low = w.facade in ("front", "right")  # the wall's left end is its low x or y

    def span(v: ShellVolume) -> tuple[float, float]:
        return (v.x_m, v.x_m + v.width_m) if across else (v.y_m, v.y_m + v.depth_m)

    def out_there(v: ShellVolume) -> float:
        return {
            "front": -v.y_m,
            "rear": v.y_m + v.depth_m,
            "left": -v.x_m,
            "right": v.x_m + v.width_m,
        }[w.facade]

    found = rows([o for o in w.openings if o.kind != "garage_door"], w)
    # More rows than the named box has storeys: the wall runs on over the boxes beside it.
    own = [v for v in volumes if v.key == w.volume and v.base_storey + v.storeys >= len(found)]
    volumes = own or volumes
    low, high = min(span(v)[0] for v in volumes), max(span(v)[1] for v in volumes)
    top = max(v.base_storey + v.storeys for v in volumes) - 1
    out = []
    scale = _row_scale(found, storey_height)
    for storey, row in enumerate(found):
        for o in row:
            share = w._share((o.x0 + o.x1) / 2)
            at = low + (share if from_low else 1 - share) * (high - low)
            level = min(storey, top)
            here = [
                v
                for v in volumes
                if v.base_storey <= level < v.base_storey + v.storeys
                and span(v)[0] <= at <= span(v)[1]
            ]
            if not here or not 0 <= share <= 1:
                continue
            v = max(here, key=lambda v: (out_there(v), v.key))
            a, b = span(v)
            place = (at - a) / (b - a)
            kind = _kind(o, w.facade, level)
            width = (w._share(o.x1) - w._share(o.x0)) * (high - low)
            height = min(max((o.y1 - o.y0) * scale, 0.5), 2.6) if scale else None
            out.append(
                ShellOpening.model_validate(
                    {
                        "volume": v.key,
                        "facade": w.facade,
                        "storey": level,
                        "center": round(place if from_low else 1 - place, 3),
                        "width_m": round(min(max(width, 0.5), 4.0), 2),
                        "height_m": round(height, 2) if height else None,
                        "sill_m": round(max(DOOR_HEIGHT + 0.1 - height, 0.0), 2)
                        if height and kind == "window"
                        else None,
                        "kind": kind,
                        "shutters": shutters if o.shutters and kind != "entrance" else None,
                    }
                )
            )
    return out


def on_sheet(view: AngledMarks, box: tuple[float, float, float, float]) -> AngledMarks:
    """Marks made on a cropped view as fractions of the whole picture."""
    bx0, by0, bx1, by1 = box

    def moved(m: Mark) -> dict[str, Any]:
        return {
            k: round(bx0 + v * (bx1 - bx0), 5)
            if k.endswith("_x") or k in ("x0", "x1")
            else round(by0 + v * (by1 - by0), 5)
            for k, v in m
            if isinstance(v, float)
        }

    walls = [
        w.model_copy(
            update={**moved(w), "openings": [o.model_copy(update=moved(o)) for o in w.openings]}
        )
        for w in view.walls
    ]
    return AngledMarks(walls=walls)
