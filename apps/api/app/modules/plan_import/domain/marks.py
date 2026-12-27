"""What an AI marks on the pictures of a house, and the sizes measured from it (decision 26).

The sheet reading says which boxes a house has; its metres are judged by eye and often wrong. Here
the AI only marks **where** things are on the picture (image fractions, like the plan boxes of
decision 21): the ground line, each box's wall edges, eaves and roof top, cross gables, windows and
doors. `measure_shell` (pure, deterministic) turns the marks into metres:

1. **Ruler.** Every view has its own scale. Known heights give it: the shell's walls (storeys x
   storey height, ground to eaves) and doors (about 2.2 m). One wrong mark would spoil a view, so
   all views vote on the height of the whole house and marks that disagree are not used.
2. **Boxes.** Widths and x from the front and rear views, depths and y from the side views. An edge
   no view shows moves with its neighbours, keeping the proportions of the reading.
3. **Slopes, eaves, gables, openings** from the same marks.

The marks never add or remove a box: structure stays the (voted) reading's. A result that is not a
valid shell, or whose boxes would overlap, is not used, and the notes say so.
"""

import itertools
import math
from collections.abc import Collection
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from pydantic import Field, ValidationError, model_validator

from app.modules.building.enums import RoofType
from app.modules.building.specification import (
    CrossGable,
    FacadeSide,
    OpeningPattern,
    Shell,
    ShellFace,
    ShellOpening,
    ShellVolume,
)
from app.modules.layout.street_gables import with_street_gables
from app.modules.plan_import.domain.angled import (
    AngledMarks,
    WallMark,
    believable,
    loose_openings,
    regrouped,
    wall_openings,
)
from app.modules.plan_import.domain.marks_base import (
    ColorText,
    Fraction,
    Mark,
    OpeningMark,
    SpanMark,
    ViewSide,
    fractions,
    grid_schema,
    valid,
)
from app.modules.plan_import.domain.reading import Box

#: The roof's own thickness between the wall top and the visible roof line (m).
ROOF_BUILD_UP = 0.25
#: Distance and eye height a street picture is assumed to be taken from (m): a ridge stands half
#: the house behind the facade and looks lower than it is.
CAMERA_DISTANCE = 20.0
EYE_HEIGHT = 1.6
#: A measured view is not believed when it makes the house wider or narrower than this (m).
PLAUSIBLE = (4.0, 40.0)
#: Edges of the read shell this close belong together (boxes that touch).
TOUCH = 0.35
MIN_SIDE = 0.6
DOOR_HEIGHT = 2.2
#: Heights of the house given by different marks agree when they are this close (share).
AGREE = 0.12
#: Weight of a view the user checked against the others' when they disagree on the scale.
CHECKED_WEIGHT = 4.0
#: A box whose eaves are this far (m) below full walls, with windows above them, has low eaves.
LOW_EAVES = 1.2
#: A garage door that starts this far (m) inside the front of the house: the garage is under it.
REACHES_IN = 1.0
#: How far such a garage stands forward of the house when its own roof shows below the upper
#: windows (m): no single view gives the distance.
FORWARD = 1.2
#: From a garage door to the garage's side wall (m).
DOOR_JAMB = 0.4
GARAGE_DOOR = (2.2, 6.0)
#: Shutters whose colour no view gave.
SHUTTERS = "#2b2d30"
#: A front door this many door heights above the ground is up an outside stair.
RAISED = 0.35
#: Walls of the top storey this low, as a share of full ones: the storey is inside the roof.
LOW_STOREY = 0.6
#: Eaves or a porch a house was marked out to, at most, as a share of its width.
EAVES_SHARE = 0.15
#: A pitched roof seen from any side is at least this much of its walls' height.
MIN_RISE = 0.06


class _RoofedSpan(SpanMark):
    volume: str = Field(max_length=40)
    eaves_y: float = Fraction
    top_y: float = Fraction

    @model_validator(mode="before")
    @classmethod
    def _top_first(cls, data: object) -> object:
        """A roof's top is above its eaves, whichever way round the two were given."""
        if isinstance(data, dict):
            a, b = data.get("eaves_y"), data.get("top_y")
            if isinstance(a, int | float) and isinstance(b, int | float) and b > a:
                return {**data, "eaves_y": b, "top_y": a}
        return data


class BoxMark(_RoofedSpan):
    """One box of the house on a view: its wall edges, eaves and roof top."""


class GableMark(_RoofedSpan):
    """A cross gable or dormer on a view: the edges of its wall, its eaves and its peak."""


_PARTS: dict[str, type[SpanMark]] = {
    "boxes": BoxMark,
    "gables": GableMark,
    "openings": OpeningMark,
}


class ViewMarks(Mark):
    """The marks on one view of the house."""

    #: None: the picture shows no facade of the house (an aerial view, a detail).
    facade: ViewSide | None = None
    #: The facade is seen straight on. An angled view gives openings only, never sizes.
    straight: bool = True
    ground_y: float = Fraction
    boxes: list[BoxMark] = Field(default_factory=list, max_length=8)
    gables: list[GableMark] = Field(default_factory=list, max_length=8)
    openings: list[OpeningMark] = Field(default_factory=list, max_length=40)
    porch: SpanMark | None = None
    #: The colour of the shutters seen on this view ("#rrggbb" or a palette name).
    shutter_color: ColorText = None
    #: A narrow roof runs along this facade between two storeys; None: not looked for.
    skirt_roof: bool | None = None
    #: The user put the marks right on the picture (§6.19): they weigh more than other views'.
    checked: bool = False

    @model_validator(mode="before")
    @classmethod
    def _tolerant(cls, data: object) -> object:
        """One bad mark is left out; it does not cost the whole view."""
        if not isinstance(data, dict):
            return data
        out: dict[str, Any] = fractions(data)
        for name, model in _PARTS.items():
            if isinstance(out.get(name), list):
                kept = [m for m in out[name] if valid(model, m)]
                if out[name] and not kept:
                    raise ValueError(f"none of the {name} has usable positions (0-1000)")
                out[name] = kept
        if out.get("porch") is not None and not valid(SpanMark, out["porch"]):
            out["porch"] = None
        return out


def marks_schema() -> dict[str, Any]:
    """The JSON Schema of a view's marks as the AI answers it: positions 0-1000."""
    return grid_schema(ViewMarks)


def on_sheet(view: ViewMarks, box: Box) -> ViewMarks:
    """Marks made on a cropped view (fractions of the crop) as fractions of the whole image."""

    def x(value: float) -> float:
        return round(box.x0 + value * (box.x1 - box.x0), 5)

    def y(value: float) -> float:
        return round(box.y0 + value * (box.y1 - box.y0), 5)

    def moved[T: SpanMark](m: T) -> T:
        update = {k: x(getattr(m, k)) for k in ("x0", "x1")}
        update |= {k: y(getattr(m, k)) for k in ("y0", "y1", "eaves_y", "top_y") if hasattr(m, k)}
        return m.model_copy(update=update)

    return view.model_copy(
        update={
            "ground_y": y(view.ground_y),
            "boxes": [moved(b) for b in view.boxes],
            "gables": [moved(g) for g in view.gables],
            "openings": [moved(o) for o in view.openings],
            "porch": moved(view.porch) if view.porch else None,
        }
    )


class PictureMarks(Mark):
    """The marks on all views of one picture (at most one view per facade)."""

    views: list[ViewMarks] = Field(default_factory=list, max_length=8)
    #: Views at an angle, for the facades no straight view shows (angled.py).
    angled: list[AngledMarks] = Field(default_factory=list, max_length=4)
    #: The user arranged the parts of the house on its plan (§6.20): their places and sizes are
    #: kept as they are; the marks still give the openings and the slopes of the roofs.
    placed: bool = False

    @property
    def facades(self) -> set[str]:
        """Every side of the house some view shows."""
        straight = {v.facade for v in self.views if v.facade is not None}
        return straight | {w.facade for a in self.angled for w in a.walls}

    @property
    def has_openings(self) -> bool:
        return any(v.openings for v in self.views) or any(
            w.openings for a in self.angled for w in a.walls
        )

    @model_validator(mode="after")
    def _one_per_facade(self) -> "PictureMarks":
        best: dict[str, ViewMarks] = {}
        for v in self.views:
            if v.facade is None:
                continue
            old = best.get(v.facade)
            if old is None or (v.straight, len(v.boxes)) > (old.straight, len(old.boxes)):
                best[v.facade] = v
        object.__setattr__(self, "views", list(best.values()))
        return self


@dataclass
class Measured:
    shell: Shell
    porch_width_m: float | None = None
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _View:
    """A view with its ruler: `k` metres per picture unit (the image's height is one unit)."""

    marks: ViewMarks
    k: float
    aspect: float

    def across(self, a: float, b: float) -> float:
        return (b - a) * self.aspect * self.k

    def up(self, y: float) -> float:
        """Height above the ground (m)."""
        return (self.marks.ground_y - y) * self.k


Edges = dict[str, tuple[float, float]]


class _Measurer:
    def __init__(self, shell: Shell, aspect: float, f2f: float, wall: float) -> None:
        self.shell = shell
        self.aspect = aspect
        self.f2f = f2f
        self.wall = wall
        self.volumes = {v.key: v for v in shell.volumes}
        house = [v for v in shell.volumes if not v.garage]
        self.main = max(house, key=lambda v: v.width_m * v.depth_m * v.storeys)
        self.notes: list[str] = []
        self.turned: set[str] = set()

    def wall_top(self, v: ShellVolume) -> float:
        return (v.base_storey + v.storeys - 1) * self.f2f + self.wall

    def corner_height(self, v: ShellVolume) -> float:
        """The wall's height at its corners: lower than `wall_top` under low eaves."""
        low = v.roof.eaves_m
        return self.wall_top(v) if low is None else self.wall_top(v) - self.wall + low

    # --- the ruler -------------------------------------------------------------------------

    def _rulers(self, m: ViewMarks) -> list[tuple[float, float]]:
        """Metres per unit by everything in the view whose real height is known, with weights:
        full-height walls, the wall of a dormer over low eaves, and doors."""
        out: list[tuple[float, float]] = []
        parts: list[tuple[bool, BoxMark | GableMark]] = [(False, b) for b in m.boxes]
        parts += [(True, g) for g in m.gables]
        for low, b in parts:
            v = self.volumes.get(b.volume)
            drawn = m.ground_y - b.eaves_y
            pitched = v is not None and v.roof.type != RoofType.FLAT
            if pitched and b.eaves_y - b.top_y < MIN_RISE * drawn:
                continue  # the eaves were marked at the roof's top
            if v is not None and (v.roof.eaves_m is not None) == low and drawn > 0.01:
                out.append((self.wall_top(v) / drawn, 1.0))
        for o in m.openings:
            if o.kind != "window" and m.ground_y - o.y1 < 0.6 * (o.y1 - o.y0):
                out.append((DOOR_HEIGHT / (o.y1 - o.y0), 0.6))
        return out

    def _misnamed(self, v: ShellVolume, view: ViewMarks) -> bool:
        """The view gives a low part's name to a taller one: its eaves are marked as high as
        those of a part with a storey more. Its roof there is not this part's roof."""
        mine = _box(view, v.key)
        if mine is None:
            return False
        for b in view.boxes:
            other = self.volumes.get(b.volume)
            if other is None or self.corner_height(v) > 0.7 * self.corner_height(other):
                continue
            if mine.eaves_y <= b.eaves_y:
                return True
        return False

    def views(self, marks: PictureMarks) -> dict[str, _View]:
        """The straight views with their rulers. Every view shows the same roof top, so each
        known height states how high the house is; the height most of them agree on wins."""
        usable: dict[str, tuple[ViewMarks, float, list[tuple[float, float]]]] = {}
        for m in marks.views:
            tops = [b.top_y for b in (*m.boxes, *m.gables) if b.volume in self.volumes]
            if m.facade is None or not m.straight or not m.boxes or not tops:
                continue
            tall = m.ground_y - min(tops)
            if tall > 0.01:
                usable[m.facade] = (m, tall, self._rulers(m))
        said = [
            (k * tall, w * (CHECKED_WEIGHT if m.checked else 1.0))
            for m, tall, ks in usable.values()
            for k, w in ks
        ]
        if not said:
            return {}

        def near(a: float, b: float) -> bool:
            return abs(a - b) <= AGREE * b

        height = max(said, key=lambda c: (sum(w for h, w in said if near(h, c[0])), -c[0]))[0]
        agreed = [(h, w) for h, w in said if near(h, height)]
        height = sum(h * w for h, w in agreed) / sum(w for _, w in agreed)
        out: dict[str, _View] = {}
        for facade, (m, tall, ks) in usable.items():
            own = [(k, w) for k, w in ks if near(k * tall, height)]
            own = [c for c in own if c[1] >= 1] or own  # walls are the better ruler
            k = sum(k * w for k, w in own) / sum(w for _, w in own) if own else height / tall
            view = _View(m, k, self.aspect)
            boxes = [b for b in m.boxes if b.volume in self.volumes]
            if not boxes:
                continue
            size = view.across(min(b.x0 for b in boxes), max(b.x1 for b in boxes))
            if not PLAUSIBLE[0] <= size <= PLAUSIBLE[1]:
                self.notes.append(
                    f"The {facade} view was not measured: the house would be {size:.1f} m."
                )
                continue
            out[facade] = view
        self._find_low_eaves(out)
        return out

    def storey_in_the_roof(self, marks: PictureMarks) -> None:
        """A raised house read with one full storey too many: seen up from its floor instead of
        the ground, its walls are far lower than its doors say full walls would be. The storey
        is then inside the roof, as low eaves are found otherwise (`_find_low_eaves`)."""
        v = self.volumes[self.main.key]
        if v.roof.eaves_m is not None or v.storeys < 2 or v.roof.type != RoofType.GABLE:
            return
        sides = ("left", "right") if v.roof.ridge == "across_street" else ("front", "rear")
        doors, walls = [], []
        for m in marks.views:
            if not m.straight or m.facade is None:
                continue
            doors += [
                DOOR_HEIGHT / (o.y1 - o.y0)
                for o in m.openings
                if o.kind in ("entrance", "glass_door")
            ]
            if m.facade in sides:
                walls += [m.ground_y - b.eaves_y for b in m.boxes if b.volume == v.key]
        if len(doors) < 2 or not walls:
            return
        up = median(doors) * median(walls)
        low = up - (self.wall_top(v) - self.wall)
        if low < LOW_STOREY * self.wall:
            eaves = round(_clamp(low, 0.5, self.wall), 2)
            roof = v.roof.model_copy(update={"eaves_m": eaves})
            self.volumes[v.key] = v.model_copy(update={"roof": roof})
            self.notes.append(
                f"The top storey of {v.key} is inside the roof: its walls end {up:.1f} m above "
                "the floor, by the height of its doors."
            )

    def _find_low_eaves(self, views: dict[str, _View]) -> None:
        """A gabled box read with full walls whose eaves are marked far lower, below windows of
        its top storey, on every view of its eaves side: a storey inside the roof."""
        for key, v in list(self.volumes.items()):
            if v.roof.eaves_m is not None or v.storeys < 2:
                continue
            if v.roof.type != RoofType.GABLE:
                continue  # rare on hips, and dormers do not fit near a hip's corners
            sides = ("left", "right") if v.roof.ridge == "across_street" else ("front", "rear")
            low: list[bool] = []
            for side in sides:
                view = views.get(side)
                box = _box(view.marks, key) if view else None
                if view is None or box is None:
                    continue
                above = [
                    o
                    for o in view.marks.openings
                    if o.kind == "window" and o.y1 < box.eaves_y and box.x0 < o.x0 < box.x1
                ]
                deep = self.wall_top(v) - view.up(box.eaves_y) > LOW_EAVES
                low.append(bool(above) and deep)
            if low and all(low):
                roof = v.roof.model_copy(update={"eaves_m": 0.5})  # measured in `eaves`
                self.volumes[key] = v.model_copy(update={"roof": roof})
                self.notes.append(f"The top storey of {key} is partly inside the roof.")

    # --- plan edges ------------------------------------------------------------------------

    def edges(self, view: _View) -> Edges:
        """Box edges along the facade in metres, in the street frame's direction (x to the
        right seen from the street, y away from it)."""
        mirrored = view.marks.facade in ("rear", "left")
        out: Edges = {}
        for b in view.marks.boxes:
            if b.volume in self.volumes and b.volume not in out:
                a, c = view.across(0, b.x0), view.across(0, b.x1)
                out[b.volume] = (-c, -a) if mirrored else (a, c)
        return out

    def without_eaves(self, seen: Edges) -> Edges:
        """One view's edges along the street. A pitched house marked out to its eaves or porch,
        past the corner where the garage beside it begins, ends at that corner. (Within one view:
        edges of two views may overlap only by how the two were laid over each other.)"""
        out = dict(seen)
        for key, (a, b) in seen.items():
            for other, (c, d) in seen.items():
                house, garage = self.volumes[key], self.volumes[other]
                if house.garage or not garage.garage or house.roof.type == RoofType.FLAT:
                    continue
                beside = min(
                    abs(garage.x_m - house.x_m - house.width_m),
                    abs(house.x_m - garage.x_m - garage.width_m),
                )
                if beside >= TOUCH:
                    continue
                if a < c < b < d and b - c <= EAVES_SHARE * (b - a):
                    out[key] = (out[key][0], c)
                elif c < a < d < b and d - a <= EAVES_SHARE * (b - a):
                    out[key] = (d, out[key][1])
        return out

    def whole_garages(self, edges: dict[str, Edges], views: dict[str, _View]) -> Edges | None:
        """The rear view's edges. From behind, the house hides part of a garage: one narrower
        than its doors (marked on the front) and the wall beside them is that wide at least,
        measured from its free end; it only counts where that agrees with the front view."""
        front, rear = views.get("front"), edges.get("rear")
        if front is None or rear is None:
            return rear
        out = dict(rear)
        for key, (a, b) in rear.items():
            doors = [o for o in front.marks.openings if o.kind == "garage_door" and o.volume == key]
            if key not in edges["front"] or not doors:
                continue
            door = front.across(min(o.x0 for o in doors), max(o.x1 for o in doors))
            shown = _length(edges["front"][key])
            least = min(door + 2 * DOOR_JAMB, shown)
            if b - a < least and shown - least <= AGREE * shown:
                others = [e for k, e in rear.items() if k != key]
                free_right = all(b >= e[1] for e in others)
                out[key] = (b - least, b) if free_right else (a, a + least)
        return out

    def angled_walls(self, marks: PictureMarks) -> list[WallMark]:
        """The walls seen at an angle on facades no straight view shows; of a wall two views
        show, the one drawn wider."""
        straight = {v.facade for v in marks.views}
        best: dict[tuple[str, str], WallMark] = {}
        for w in (w for view in marks.angled for w in regrouped(view).walls):
            if w.volume not in self.volumes or w.facade in straight:
                continue
            old = best.get((w.volume, w.facade))
            if old is None or w.right_x - w.left_x > old.right_x - old.left_x:
                best[(w.volume, w.facade)] = w
        return list(best.values())

    def merge(self, first: Edges | None, second: Edges | None, read: Edges) -> Edges:
        """Two opposite views of one axis, the second laid over the first at their outer ends.
        A box both show about equally wide is averaged; where they differ, one of them shows it
        partly hidden and the size nearer to the reading is kept."""
        if not first or not second:
            return dict(first or second or {})

        def middle(e: Edges) -> float:
            return (min(a for a, _ in e.values()) + max(b for _, b in e.values())) / 2

        shift = middle(first) - middle(second)
        out = dict(first)
        for k, (a, b) in second.items():
            a, b = a + shift, b + shift
            if k not in first:
                out[k] = (a, b)
                continue
            fa, fb = first[k]
            if abs((b - a) - (fb - fa)) <= AGREE * max(b - a, fb - fa):
                out[k] = ((fa + a) / 2, (fb + b) / 2)
            elif abs((b - a) - _length(read[k])) < 0.7 * abs((fb - fa) - _length(read[k])):
                out[k] = (a, b)
        return out

    def axis(self, read: Edges, seen: Edges, other_ratio: float | None) -> tuple[Edges, float]:
        """The edges of every box: measured where seen, else moved with the measured edges
        around them. Returns the edges and measured / read size."""
        # Eyes are not wrong by half: such a mark is of another part of the house.
        seen = {k: e for k, e in seen.items() if 0.5 <= _length(e) / _length(read[k]) <= 2}
        ratios = [(seen[k][1] - seen[k][0]) / (read[k][1] - read[k][0]) for k in seen if k in read]
        ratio = median(ratios) if ratios else (other_ratio or 1.0)
        pairs = sorted({(read[k][i], seen[k][i]) for k in seen for i in (0, 1)})
        known: list[tuple[float, float]] = []
        for old, new in pairs:  # one place per read position, in order
            if known and old - known[-1][0] < 0.01:
                continue
            if known and new < known[-1][1]:
                continue
            known.append((old, new))

        def move(value: float) -> float:
            if not known:
                return value * ratio
            if value <= known[0][0]:
                return known[0][1] - (known[0][0] - value) * ratio
            if value >= known[-1][0]:
                return known[-1][1] + (value - known[-1][0]) * ratio
            for (a, na), (b, nb) in itertools.pairwise(known):
                if a <= value <= b:
                    return na + (nb - na) * (value - a) / (b - a)
            return value * ratio

        out = {k: seen.get(k) or (move(a), move(b)) for k, (a, b) in read.items()}
        # Boxes that touched still touch: the smaller one's edge goes to the larger one's.
        order = sorted(read, key=lambda k: -(read[k][1] - read[k][0]))
        for n, small in enumerate(order):
            for big in order[:n]:
                for i, j in itertools.product((0, 1), (0, 1)):
                    if abs(read[small][i] - read[big][j]) >= TOUCH:
                        continue
                    if abs(out[small][i] - out[big][j]) < 3 * TOUCH or small not in seen:
                        edge = list(out[small])
                        edge[i] = out[big][j]
                        if edge[1] - edge[0] >= MIN_SIDE:
                            out[small] = (edge[0], edge[1])
        return out, ratio

    # --- roofs -----------------------------------------------------------------------------

    def pitch(
        self, v: ShellVolume, views: dict[str, _View], width: float, depth: float
    ) -> float | None:
        """The slope of a gable or hip roof: from a view of its gable end if there is one (it
        stands in the picture's plane), else from the ridge height over the eaves side."""
        if v.roof.type not in (RoofType.GABLE, RoofType.HIP):
            return None
        across = v.roof.ridge == "across_street"
        ends = self.ends(v)
        half = min(width, depth) / 2 if v.roof.type == RoofType.HIP else 0.0
        half = half or (width if across else depth) / 2
        exact: list[float] = []
        rough: list[float] = []
        for side, view in views.items():
            for b in [] if self._misnamed(v, view.marks) else view.marks.boxes:
                if b.volume != v.key or view.up(b.top_y) - self.eaves_height(v, views) < 0.3:
                    continue
                low, high = self.eaves_height(v, views), view.up(b.top_y)
                if v.roof.type == RoofType.GABLE and side in ends:
                    exact.append(high - low)
                else:  # the ridge stands `half` behind the facade
                    far = (CAMERA_DISTANCE + half) / CAMERA_DISTANCE
                    rough.append(EYE_HEIGHT + (high - EYE_HEIGHT) * far - low)
        rises = exact or rough
        if not rises:
            return None
        rise = sum(rises) / len(rises) - ROOF_BUILD_UP
        return _clamp(math.degrees(math.atan2(max(rise, 0.0), half)), 5, 60)

    @staticmethod
    def ends(v: ShellVolume) -> tuple[str, str]:
        """The facades with the box's gable ends."""
        return ("front", "rear") if v.roof.ridge == "across_street" else ("left", "right")

    def eaves_height(self, v: ShellVolume, views: dict[str, _View]) -> float:
        """The top of the box's walls under its eaves, above the ground (m)."""
        low = self.eaves(v, views)
        if low is None:
            return self.wall_top(v)
        return (v.base_storey + v.storeys - 1) * self.f2f + low

    def eaves(self, v: ShellVolume, views: dict[str, _View]) -> float | None:
        """Low eaves above the floor of the top storey, from the views that show them."""
        if v.roof.eaves_m is None:
            return None
        floor = (v.base_storey + v.storeys - 1) * self.f2f
        found = [
            view.up(b.eaves_y) - floor
            for side, view in views.items()
            for b in view.marks.boxes
            if b.volume == v.key and (v.roof.type == RoofType.HIP or side not in self.ends(v))
        ]
        found = [e for e in found if e < self.wall - LOW_EAVES / 2]
        if not found:
            return v.roof.eaves_m
        return round(_clamp(sum(found) / len(found), 0.0, 2.2), 2)

    def gables(self, views: dict[str, _View]) -> list[CrossGable]:
        out: list[CrossGable] = []
        used: set[tuple[str, int]] = set()
        for g in self.shell.gables:
            view = views.get(g.facade)
            box = _box(view.marks, g.volume) if view else None
            if view is None or box is None:
                out.append(g)
                continue
            if g.volume in self.turned and g.facade == FacadeSide.FRONT:
                # The whole front is the gable, however narrow its triangle was marked.
                width = round(_clamp(view.across(box.x0, box.x1), 1.5, 14.0), 2)
                out.append(g.model_copy(update={"width_m": width}))
                continue
            options = [
                (abs((m.x0 + m.x1) / 2 - box.x0 - g.center * (box.x1 - box.x0)), i, m)
                for i, m in enumerate(view.marks.gables)
                if m.volume == g.volume and (g.facade, i) not in used
            ]
            if not options:
                out.append(g)
                continue
            _, i, m = min(options, key=lambda o: o[:2])
            used.add((g.facade, i))
            if m.top_y > box.eaves_y:
                # All of it is below the eaves: the porch's own roof, not a gable of the house.
                self.notes.append(f"The small gable on the {g.facade} is the porch's roof.")
                continue
            width = view.across(m.x0, m.x1)
            rise = (m.eaves_y - m.top_y) * view.k - ROOF_BUILD_UP
            update: dict[str, Any] = {
                "center": round(_share((m.x0 + m.x1) / 2, box), 3),
                "width_m": round(_clamp(width, 1.5, 14.0), 2),
            }
            if g.type == "gable" and rise > 0:
                update["pitch_deg"] = round(
                    _clamp(math.degrees(math.atan2(rise, width / 2)), 5, 60), 1
                )
            out.append(g.model_copy(update=update))
        return out

    def box(self, v: ShellVolume, views: dict[str, _View], xs: Edges, ys: Edges) -> ShellVolume:
        x0, y0 = min(a for a, _ in xs.values()), min(a for a, _ in ys.values())
        (xa, xb), (ya, yb) = xs[v.key], ys[v.key]
        roof: dict[str, float | None] = {"eaves_m": self.eaves(v, views)}
        pitch = self.pitch(v, views, xb - xa, yb - ya)
        if pitch is not None:
            roof["pitch_deg"] = round(pitch, 1)
        return v.model_copy(
            update={
                "x_m": round(xa - x0, 2),
                "y_m": round(ya - y0, 2),
                "width_m": round(xb - xa, 2),
                "depth_m": round(yb - ya, 2),
                "roof": v.roof.model_copy(update=roof),
            }
        )

    # --- openings --------------------------------------------------------------------------

    def _hides(self, other: str, key: str, facade: str) -> bool:
        """`other` stands clearly nearer to someone looking at that side of the house."""
        a, b = self.volumes.get(other), self.volumes[key]
        if a is None or a.garage:
            return False
        ahead = {
            "left": b.x_m - a.x_m,
            "right": a.x_m + a.width_m - b.x_m - b.width_m,
            "rear": a.y_m + a.depth_m - b.y_m - b.depth_m,
        }
        return ahead.get(facade, 0.0) > TOUCH

    def _over_a_garage(self, v: ShellVolume, share: float) -> bool:
        """A place along the front of a box where a garage reaches under it."""
        x = v.x_m + share * v.width_m
        return any(
            g.garage and g.x_m - 0.5 <= x <= g.x_m + g.width_m + 0.5 and _overlap(g, v)
            for g in self.volumes.values()
        )

    def garage_fronts(self, marks: PictureMarks) -> dict[str, "_GarageFront"]:
        """Each garage as the pictures of the front show it against the house's front, in metres:
        where it ends and where its doors are."""
        main = self.volumes[self.main.key]
        out: dict[str, _GarageFront] = {}

        def add(
            key: str,
            ends: tuple[float, float],
            doors: list[tuple[float, float]],
            own_roof: bool = False,
        ) -> None:
            if key in self.volumes and self.volumes[key].garage and doors and key not in out:
                out[key] = _GarageFront(ends, sorted(doors), own_roof)

        for m in marks.views:
            box = _box(m, main.key)
            if m.facade != "front" or box is None:
                continue
            scale = main.width_m / (box.x1 - box.x0)

            def at(x: float, box: BoxMark = box, scale: float = scale) -> float:
                return main.x_m + (x - box.x0) * scale

            for g in m.boxes:
                doors = [
                    (at(o.x0), at(o.x1))
                    for o in m.openings
                    if o.kind == "garage_door" and g.x0 - 0.01 <= (o.x0 + o.x1) / 2 <= g.x1 + 0.01
                ]
                # Its own roof ends below the house's eaves: it stands in front of the wall.
                own = g.eaves_y - g.top_y > 0.05 * (m.ground_y - box.eaves_y) and g.top_y > (
                    box.eaves_y + 0.05 * (m.ground_y - box.eaves_y)
                )
                add(g.volume, (at(g.x0), at(g.x1)), doors, own)
        for a in marks.angled:
            walls = {w.volume: w for w in regrouped(a).walls if w.facade == "front"}
            house = walls.get(main.key)
            if house is None or not believable(house, self.corner_height(main)):
                continue

            def along(x: float, house: WallMark = house) -> float:
                return main.x_m + house.along(x) * main.width_m

            for key, w in walls.items():
                if key != main.key:
                    doors = [
                        (along(o.x0), along(o.x1)) for o in w.openings if o.kind == "garage_door"
                    ]
                    add(key, (along(w.left_x), along(w.right_x)), doors)
        return out

    def under_the_house(self, fronts: dict[str, "_GarageFront"]) -> set[str]:
        """The garages whose door starts well inside the front of the house: the garage reaches
        under the upper storey (or the main roof). They get the ends the picture shows."""
        main = self.volumes[self.main.key]
        left, right = main.x_m, main.x_m + main.width_m
        out: set[str] = set()
        for key, f in fronts.items():
            g = self.volumes[key]
            if key in self.turned or (
                g.roof.type == RoofType.GABLE and g.roof.ridge == "across_street"
            ):
                continue  # its gable stands in front of the house: a wing beside it
            door = (f.doors[0][0], f.doors[-1][1])
            on_right = g.x_m + g.width_m / 2 > (left + right) / 2
            if (right - door[0] if on_right else door[1] - left) < REACHES_IN:
                continue
            a = min(max(f.ends[0], left), door[0] - DOOR_JAMB) if on_right else f.ends[0]
            b = f.ends[1] if on_right else max(min(f.ends[1], right), door[1] + DOOR_JAMB)
            # Rooms over the garage are the house's only when the garage is all under the house.
            if g.storeys > 1 and (a < left - TOUCH or b > right + TOUCH):
                continue
            if on_right and abs(b - right) < TOUCH:
                b = right
            if not on_right and abs(a - left) < TOUCH:
                a = left
            if not (left - 12 < a < b < right + 12) or b - a < 2.6 or b - a > main.width_m:
                continue
            front = min(g.y_m, main.y_m)
            if f.own_roof:
                front = min(front, main.y_m - FORWARD)
            self.volumes[key] = g.model_copy(
                update={
                    "x_m": round(a, 2),
                    "width_m": round(b - a, 2),
                    "y_m": round(front, 2),
                    "depth_m": round(min(g.y_m + g.depth_m, main.y_m + main.depth_m) - front, 2),
                    "storeys": 1,
                }
            )
            inside = min(b, right) - max(a, left)
            self.notes.append(f"The garage reaches {inside:.1f} m under the house.")
            out.add(key)
        return out

    def with_front_slope(self, g: ShellVolume, views: dict[str, _View]) -> ShellVolume:
        """The slope of the garage's roof measured across its depth: it rises from the front."""
        if g.roof.type not in (RoofType.GABLE, RoofType.HIP):
            return g
        roof = g.roof.model_copy(update={"type": RoofType.GABLE, "ridge": "along_street"})
        front = {side: v for side, v in views.items() if side == "front"}
        pitch = self.pitch(g.model_copy(update={"roof": roof}), front, g.width_m, g.depth_m)
        if pitch is None:
            return g
        update = {"pitch_deg": round(_clamp(pitch, 12.0, 35.0), 1)}
        return g.model_copy(update={"roof": g.roof.model_copy(update=update)})

    def without_false_bands(self, shell: Shell, marks: PictureMarks) -> Shell:
        """The first read sees a porch or garage roof from its end as a narrow roof along the
        wall. A facade seen straight on without one has none, when the marks did find one on
        another facade: marks that find none anywhere do not tell such roofs from the rest, and
        the first read stands."""
        found = {str(v.facade) for v in marks.views if v.facade and v.skirt_roof}
        if not found:
            return shell
        none: set[str] = {
            str(v.facade) for v in marks.views if v.facade and v.straight and v.skirt_roof is False
        } - found
        bands, gone = [], set()
        for b in shell.bands:
            asked = b.facades or list(FacadeSide)
            kept = [f for f in asked if f.value not in none]
            gone |= {f.value for f in asked if f.value in none}
            if kept:
                bands.append(b.model_copy(update={"facades": kept}))
        if not gone:
            return shell
        self.notes.append(
            f"No narrow roof between the storeys on the {', '.join(sorted(gone))} side: "
            "none is seen there."
        )
        return shell.model_copy(update={"bands": bands})

    def garage_doors(self, fronts: dict[str, "_GarageFront"]) -> list[ShellOpening]:
        out = []
        for key, f in fronts.items():
            g = self.volumes[key]
            for a, b in f.doors:
                center = ((a + b) / 2 - g.x_m) / g.width_m
                if 0 < center < 1:
                    out.append(
                        ShellOpening(
                            volume=key,
                            facade=FacadeSide.FRONT,
                            center=round(center, 3),
                            width_m=round(_clamp(b - a, *GARAGE_DOOR), 2),
                            kind="garage_door",
                        )
                    )
        return out

    def openings(self, marks: PictureMarks, views: dict[str, _View]) -> list[ShellOpening]:
        """Every marked window and door on the box it is in. Its place and width are shares of
        the box's facade, so they fit the box however it was measured."""
        out: list[ShellOpening] = []
        entrance = False
        color = _shutter_color(marks)
        for m in sorted(marks.views, key=lambda v: v.facade != "front"):
            if m.facade is None:
                continue
            view = views.get(m.facade)
            for o in m.openings:
                if o.kind == "garage_door":
                    continue
                middle = (o.x0 + o.x1) / 2
                named = [b for b in m.boxes if b.volume == o.volume]
                inside = [b for b in m.boxes if b.x0 <= middle <= b.x1]
                boxes = [b for b in named if b in inside] or inside
                boxes = [b for b in boxes if b.volume in self.volumes]
                if not boxes:
                    continue
                box = boxes[0]
                if self.volumes[box.volume].garage and m.facade != "front":
                    # Behind the house on this side: the window is in the house's wall.
                    nearer = [b for b in inside if self._hides(b.volume, box.volume, m.facade)]
                    box = nearer[0] if nearer else box
                v = self.volumes[box.volume]
                k = view.k if view else self.wall_top(v) / max(m.ground_y - box.eaves_y, 0.01)
                top, bottom = (m.ground_y - o.y0) * k, (m.ground_y - o.y1) * k
                storey = int(_clamp((top + bottom) / 2 // self.f2f, 0, 2))
                last = v.base_storey + v.storeys - 1
                storey = min(max(storey, v.base_storey), last)
                length = v.width_m if m.facade in ("front", "rear") else v.depth_m
                kind = o.kind
                if (
                    kind == "entrance"
                    and storey > 0
                    and not entrance
                    and m.facade == "front"
                    and v.base_storey == 0
                    and not self._over_a_garage(v, _share(middle, box))
                ):
                    # Up an outside stair, which is not built: the front door is on the front
                    # all the same, on the ground, never a side door instead of it.
                    storey, bottom, top = 0, 0.0, top - bottom
                if kind == "entrance" and (entrance or storey > 0):
                    kind = "glass_door"
                entrance = entrance or kind == "entrance"
                sill = _clamp(bottom - storey * self.f2f, 0.0, 6.0)
                out.append(
                    ShellOpening(
                        volume=v.key,
                        facade=m.facade,
                        storey=storey,
                        center=round(_share(middle, box), 3),
                        width_m=round(
                            _clamp((o.x1 - o.x0) / (box.x1 - box.x0) * length, 0.4, 8.0), 2
                        ),
                        height_m=round(_clamp(top - bottom, 0.4, 4.0), 2),
                        sill_m=round(sill, 2) if kind == "window" else None,
                        kind=kind,  # garage doors are skipped above
                        shutters=color if o.shutters and kind != "entrance" else None,
                    )
                )
        for w in self.angled_walls(marks):
            v = self.volumes[w.volume]
            length = v.width_m if w.facade in ("front", "rear") else v.depth_m
            height = self.corner_height(v)
            for found in (
                wall_openings(
                    w, v, length=length, height_m=height, storey_height=self.f2f, shutters=color
                )
                if believable(w, height)
                else loose_openings(
                    w, list(self.volumes.values()), storey_height=self.f2f, shutters=color
                )
            ):
                if found.kind == "entrance" and entrance:
                    found = found.model_copy(update={"kind": "glass_door"})
                entrance = entrance or found.kind == "entrance"
                out.append(found)
        return out[:80]


def _shutter_color(marks: PictureMarks) -> str:
    """One colour for every shutter of the house: the one most views show, the front first."""
    views = sorted(marks.views, key=lambda v: v.facade != "front")
    seen = [v.shutter_color for v in views if any(o.shutters for o in v.openings)]
    seen += [
        a.shutter_color
        for a in marks.angled
        if any(o.shutters for w in a.walls for o in w.openings)
    ]
    named = [c for c in seen if c is not None]
    return max(named, key=named.count) if named else SHUTTERS


@dataclass(frozen=True)
class _GarageFront:
    ends: tuple[float, float]
    doors: list[tuple[float, float]]
    own_roof: bool = False


def _length(edge: tuple[float, float]) -> float:
    return edge[1] - edge[0]


def _box(m: ViewMarks, volume: str) -> BoxMark | None:
    return next((b for b in m.boxes if b.volume == volume), None)


def _share(x: float, box: BoxMark) -> float:
    return _clamp((x - box.x0) / (box.x1 - box.x0), 0.0, 1.0)


def _clamp(value: float, lo: float, hi: float) -> float:
    return min(max(value, lo), hi)


def _overlap(a: ShellVolume, b: ShellVolume) -> tuple[float, float] | None:
    """How far two boxes stand in each other (x, y); None when they do not."""
    if a.base_storey >= b.base_storey + b.storeys or b.base_storey >= a.base_storey + a.storeys:
        return None
    ox = min(a.x_m + a.width_m, b.x_m + b.width_m) - max(a.x_m, b.x_m)
    oy = min(a.y_m + a.depth_m, b.y_m + b.depth_m) - max(a.y_m, b.y_m)
    return (ox, oy) if ox > 0.011 and oy > 0.011 else None


def _under(a: ShellVolume, b: ShellVolume, inside: Collection[str]) -> bool:
    """One of the two is a garage that reaches under the other (layout/shell.py)."""
    garage, house = (a, b) if a.garage else (b, a)
    return garage.key in inside and garage.storeys == 1 and not house.garage


def _fitted(shell: Shell, volumes: list[ShellVolume], inside: Collection[str] = ()) -> Shell | None:
    """The shell with these boxes, if it is valid and no two boxes of a storey overlap. An
    overlap is taken from the smaller box, in the direction in which the reading has the two
    beside each other; one that takes most of a box means the marks do not fit."""
    read = {v.key: v for v in shell.volumes}
    boxes = {v.key: v for v in volumes}
    order = [v.key for v in sorted(volumes, key=lambda v: -v.width_m * v.depth_m)]
    for n, small in enumerate(order):
        for big in order[:n]:
            a, b = boxes[small], boxes[big]
            over = _overlap(a, b)
            if over is None or _under(a, b, inside):
                continue
            w, d = a.width_m - over[0], a.depth_m - over[1]
            ra, rb = read[small], read[big]
            beside_x = min(ra.x_m + ra.width_m, rb.x_m + rb.width_m) - max(ra.x_m, rb.x_m) < 0.05
            beside_y = min(ra.y_m + ra.depth_m, rb.y_m + rb.depth_m) - max(ra.y_m, rb.y_m) < 0.05
            along_x = w / a.width_m >= d / a.depth_m if beside_x == beside_y else beside_x
            if (w / a.width_m if along_x else d / a.depth_m) < 0.25:
                return None
            if along_x:
                x = b.x_m + b.width_m if a.x_m >= b.x_m else a.x_m
                size: dict[str, float] = {"x_m": x, "width_m": w}
            else:
                y = b.y_m + b.depth_m if a.y_m >= b.y_m else a.y_m
                size = {"y_m": y, "depth_m": d}
            boxes[small] = a.model_copy(update={k: round(value, 2) for k, value in size.items()})
    done = [boxes[v.key] for v in volumes]
    if any(
        _overlap(a, b) and not _under(a, b, inside) for i, a in enumerate(done) for b in done[:i]
    ):
        return None
    try:
        return Shell.model_validate(shell.model_copy(update={"volumes": done}).model_dump())
    except ValidationError:
        return None


def _blank_where_seen(shell: Shell, marks: PictureMarks) -> Shell:
    """A side seen straight on shows all its windows: walls there without a marked one stay
    blank instead of getting the usual pattern. On a side seen at an angle something may be
    hidden, and a part the user added is on no picture: those keep their pattern."""
    blank: list[ShellFace] = []
    for m in marks.views:
        if m.facade is None or not m.straight or not m.openings:
            continue
        shown = {b.volume for b in m.boxes}
        keys: list[str | None] = [None]
        if marks.placed:
            keys = [v.key for v in shell.volumes if v.key in shown]
        blank += [
            ShellFace(volume=k, facades=[FacadeSide(m.facade)], openings=OpeningPattern.SOLID)
            for k in keys
        ]
    room = max(16 - len(shell.faces), 0)
    return shell.model_copy(update={"faces": [*shell.faces, *blank[:room]]}) if blank else shell


@dataclass(frozen=True)
class _Raise:
    """The house stands above the ground: the marks with the floor as their ground line."""

    marks: PictureMarks
    front: float  # picture height from the floor down to the ground on the front view


def _raise_of(marks: PictureMarks) -> _Raise | None:
    """A front door well above the ground is up an outside stair, so the ground floor is too. The
    other views show the same share of the wall below the floor; a view whose ground line was
    marked at the floor already is told by where its ground-floor windows are."""
    front = next((v for v in marks.views if v.facade == "front" and v.straight and v.boxes), None)
    if front is None:
        return None
    door = next((o for o in front.openings if o.kind == "entrance"), None)
    box = max(front.boxes, key=lambda b: b.x1 - b.x0)
    wall = front.ground_y - box.eaves_y
    if door is None or wall <= 0 or door.y1 >= front.ground_y:
        return None
    if front.ground_y - door.y1 < RAISED * (door.y1 - door.y0) or door.y1 <= box.eaves_y:
        return None
    share = (front.ground_y - door.y1) / wall

    def heads(v: ViewMarks, floor: float) -> float | None:
        """How high the lowest row of windows ends, as a share of the wall above the floor."""
        eaves = max(v.boxes, key=lambda b: b.x1 - b.x0).eaves_y
        tops = [o.y0 for o in v.openings if o.kind in ("window", "glass_door") and o.y0 > eaves]
        return (floor - max(tops)) / (floor - eaves) if tops and floor > eaves else None

    usual = heads(front, door.y1)
    views = []
    for v in marks.views:
        if not v.straight or not v.boxes or v.facade is None:
            views.append(v)
            continue
        eaves = max(v.boxes, key=lambda b: b.x1 - b.x0).eaves_y
        floor = door.y1 if v is front else v.ground_y - share * (v.ground_y - eaves)
        as_marked, lifted = heads(v, v.ground_y), heads(v, floor)
        if usual is None or as_marked is None or lifted is None or v is front:
            pass
        elif abs(as_marked - usual) < abs(lifted - usual):
            floor = v.ground_y
        views.append(v.model_copy(update={"ground_y": round(floor, 5)}))
    return _Raise(marks.model_copy(update={"views": views}), front.ground_y - door.y1)


def measure_shell(
    shell: Shell, marks: PictureMarks, *, aspect: float, storey_height: float, slab: float
) -> Measured:
    """The read shell with the sizes the marks give. `aspect` = image width / height."""
    m = _Measurer(shell, aspect, storey_height, storey_height - slab)
    raised = _raise_of(marks)
    marks = raised.marks if raised is not None else marks
    # Which garages reach under the house decides which boxes may overlap when they are fitted.
    under: set[str] = set()
    if not marks.placed:
        under = m.under_the_house(m.garage_fronts(marks))
        m.volumes, m.notes = {v.key: v for v in shell.volumes}, []
    # A garage whose gable faces the street beside a taller house: its ridge runs the other way,
    # which decides the views its slope is measured on.
    read = shell
    shell = m.shell = with_street_gables(read)
    m.volumes = {v.key: v for v in shell.volumes}
    m.turned = {v.key for v, was in zip(shell.volumes, read.volumes, strict=True) if v != was}
    if raised is not None and not marks.placed:
        m.storey_in_the_roof(marks)
    views = m.views(marks)
    sized = shell
    if marks.placed:
        xs = {v.key: (v.x_m, v.x_m + v.width_m) for v in shell.volumes}
        ys = {v.key: (v.y_m, v.y_m + v.depth_m) for v in shell.volumes}
        base = shell.model_copy(update={"gables": m.gables(views)})
        arranged = _fitted(
            base,
            [m.box(v, views, xs, ys) for v in m.volumes.values()],
            {v.key for v in shell.volumes if v.garage},
        )
        sized = arranged or shell  # parts that cannot stand like this: the builder says why
        m.notes.append("The places and sizes of the parts are the ones you set.")
    elif views:
        read_x = {v.key: (v.x_m, v.x_m + v.width_m) for v in shell.volumes}
        read_y = {v.key: (v.y_m, v.y_m + v.depth_m) for v in shell.volumes}
        edges = {s: m.edges(v) for s, v in views.items()}
        edges |= {s: m.without_eaves(edges[s]) for s in ("front", "rear") if s in edges}
        seen_x = m.merge(edges.get("front"), m.whole_garages(edges, views), read_x)
        seen_y = m.merge(edges.get("right"), edges.get("left"), read_y)
        base = shell.model_copy(update={"gables": m.gables(views)})
        # Marks that contradict each other between the axes: one axis alone, then none.
        for use_x, use_y in ((seen_x, seen_y), (seen_x, {}), ({}, seen_y)):
            if not use_x and not use_y:
                continue
            rx = m.axis(read_x, use_x, None)[1] if use_x else None
            ry = m.axis(read_y, use_y, None)[1] if use_y else None
            xs, _ = m.axis(read_x, use_x, ry)
            ys, _ = m.axis(read_y, use_y, rx)
            boxes = [m.box(v, views, xs, ys) for v in m.volumes.values()]
            if under:
                boxes = [
                    v.model_copy(update={"storeys": 1}) if v.key in under else v for v in boxes
                ]
            fitted = _fitted(base, boxes, under)
            if fitted is None:
                continue
            sized = fitted
            sides: list[str] = [s for s in ("front", "rear") if use_x and s in views]
            sides += [s for s in ("left", "right") if use_y and s in views]
            old, new = m.main, next(v for v in sized.volumes if v.key == m.main.key)
            m.notes.insert(
                0,
                f"Sizes measured on the {', '.join(sides)} view: {new.key} {new.width_m:.1f} x "
                f"{new.depth_m:.1f} m (read by eye: {old.width_m:.1f} x {old.depth_m:.1f} m).",
            )
            break
        else:
            m.notes.append("The measured boxes do not fit together; the read sizes were kept.")
    m.volumes = {v.key: v for v in sized.volumes}
    fronts = m.garage_fronts(marks)
    if not marks.placed:
        inside = m.under_the_house(fronts)
        for key in inside:
            m.volumes[key] = m.with_front_slope(m.volumes[key], views)
        reaching = _fitted(sized, list(m.volumes.values()), inside) if inside else None
        sized = reaching or sized
        m.volumes = {v.key: v for v in sized.volumes}
    openings = [*m.openings(marks, views), *m.garage_doors(fronts)][:80]
    if openings:
        sized = Shell.model_validate(sized.model_copy(update={"openings": openings}).model_dump())
    sized = _blank_where_seen(sized, marks)
    sized = m.without_false_bands(sized, marks)
    front = views.get("front")
    if raised is not None and front is not None:
        up = round(_clamp(raised.front * front.k, 0.5, 2.5), 2)
        sized = sized.model_copy(update={"raised_m": up})
        m.notes.append(f"The house stands {up:.1f} m above the ground, measured at its front door.")
    porch = None
    if front is not None and front.marks.porch is not None:
        p = front.marks.porch
        porch = round(_clamp(front.across(p.x0, p.x1), 1.8, 12.0), 2)
    return Measured(sized, porch, m.notes)
