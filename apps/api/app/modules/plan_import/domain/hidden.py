"""The sides of a house no picture shows, guessed from the sides it does (docs/plan-import.md
§6.18).

One photo shows one or two sides of a house. The rest is designed, not measured: the windows of
an unseen facade take the size, sill and head of the windows that were seen, the rear keeps the
rhythm of the front and gets a garden door, side walls get fewer windows (rooms open to the
street and the garden first), windows of different storeys stand above each other. These are
general habits of house design, never facts read from the picture, and the review says so.

Pure and deterministic. Only facades without any seen opening are completed; a facade whose
opening pattern was read (glazed, ribbon, blank) keeps it.
"""

from dataclasses import dataclass, field
from statistics import median

from app.modules.building.enums import RoofType
from app.modules.building.specification import (
    FacadeSide,
    OpeningPattern,
    Shell,
    ShellOpening,
    ShellVolume,
)

#: One window per this length of a side wall (m).
SIDE_SPACING = 4.5
#: The rear keeps the front's rhythm within these spacings (m per opening).
REAR_SPACING = (2.6, 4.5)
#: The widest window repeated on an unseen wall (m): a big living-room window is not a rhythm.
MAX_REPEATED_WIDTH = 1.8
GARDEN_DOOR = (2.4, 2.2)  # width, height (m)
#: Shorter stretches of wall stay blank (m).
MIN_WALL = 1.8
#: Boxes this close to a facade's plane stand against it (m).
TOUCH = 0.35
MAX_OPENINGS = 80  # Shell.openings

SIDES = (FacadeSide.FRONT, FacadeSide.REAR, FacadeSide.LEFT, FacadeSide.RIGHT)


@dataclass
class Completed:
    shell: Shell
    guessed: list[FacadeSide] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Style:
    width: float
    height: float
    sill: float


def _across(side: FacadeSide) -> bool:
    return side in (FacadeSide.FRONT, FacadeSide.REAR)


def _span(v: ShellVolume, side: FacadeSide) -> tuple[float, float]:
    return (v.x_m, v.x_m + v.width_m) if _across(side) else (v.y_m, v.y_m + v.depth_m)


def _plane(v: ShellVolume, side: FacadeSide) -> float:
    return {
        FacadeSide.FRONT: v.y_m,
        FacadeSide.REAR: v.y_m + v.depth_m,
        FacadeSide.LEFT: v.x_m,
        FacadeSide.RIGHT: v.x_m + v.width_m,
    }[side]


def _on(v: ShellVolume, storey: int) -> bool:
    return v.base_storey <= storey < v.base_storey + v.storeys


def _free(shell: Shell, v: ShellVolume, side: FacadeSide, storey: int) -> list[tuple[float, float]]:
    """The stretches of a facade no other box stands against, along x or y."""
    free = [_span(v, side)]
    plane = _plane(v, side)
    normal = FacadeSide.LEFT if _across(side) else FacadeSide.FRONT
    for o in shell.volumes:
        if o is v or not _on(o, storey):
            continue
        near, far = _span(o, normal)
        if not near - TOUCH <= plane <= far + TOUCH:
            continue
        a, b = _span(o, side)
        free = [
            piece
            for lo, hi in free
            for piece in ((lo, min(hi, a)), (max(lo, b), hi))
            if piece[1] - piece[0] > 0
        ]
    return [(lo, hi) for lo, hi in free if hi - lo >= MIN_WALL]


def _center(v: ShellVolume, side: FacadeSide, coord: float) -> float:
    """Along the facade as seen from outside, 0 = its left end."""
    lo, hi = _span(v, side)
    share = (coord - lo) / (hi - lo)
    return round(share if side in (FacadeSide.FRONT, FacadeSide.RIGHT) else 1.0 - share, 3)


def _pattern_read(shell: Shell, v: ShellVolume, side: FacadeSide, storey: int) -> bool:
    """The reading says how this facade is glazed, other than with separate windows."""
    pattern: OpeningPattern | None = None
    for f in shell.faces:
        if (
            f.openings is not None
            and f.volume in (None, v.key)
            and (not f.facades or side in f.facades)
            and (f.storeys == "all" or (f.storeys == "ground") == (storey == 0))
        ):
            pattern = f.openings
    return pattern not in (None, OpeningPattern.PUNCHED)


def _under_the_roof(v: ShellVolume, side: FacadeSide, storey: int) -> bool:
    """No wall for windows there: the roof comes down over the top storey (low eaves)."""
    if v.roof.eaves_m is None or storey != v.base_storey + v.storeys - 1:
        return False
    if v.roof.type != RoofType.GABLE:
        return True
    along_street = v.roof.ridge == "along_street" if v.roof.ridge else v.width_m >= v.depth_m
    return _across(side) == along_street


def _style(windows: list[ShellOpening], storey: int) -> _Style | None:
    """The usual window of a storey, else of the other storeys."""
    here = [w for w in windows if (w.storey == 0) == (storey == 0)] or windows
    if not here:
        return None
    return _Style(
        width=round(min(median(w.width_m for w in here), MAX_REPEATED_WIDTH), 2),
        height=round(median(w.height_m or 1.4 for w in here), 2),
        sill=round(min(median(w.sill_m if w.sill_m is not None else 0.9 for w in here), 2.5), 2),
    )


def _rear_spacing(shell: Shell) -> float:
    """Metres of wall per opening on the front, kept within what houses have."""
    lo, hi = REAR_SPACING
    count = sum(1 for o in shell.openings if o.facade == FacadeSide.FRONT)
    length = sum(
        b - a
        for v in shell.volumes
        for s in range(v.base_storey, v.base_storey + v.storeys)
        if not (v.garage and s == 0) and not _under_the_roof(v, FacadeSide.FRONT, s)
        for a, b in _free(shell, v, FacadeSide.FRONT, s)
    )
    return min(max(length / count, lo), hi) if count else (lo + hi) / 2


def complete_hidden_sides(shell: Shell, seen: set[str]) -> Completed:
    """`shell` with openings on the facades no view showed. `seen`: facades a view shows, also
    when it shows them without any opening. Unchanged when no window was seen at all."""
    shown = {FacadeSide(s) for s in seen} | {o.facade for o in shell.openings}
    windows = [o for o in shell.openings if o.kind == "window"]
    hidden = [s for s in SIDES if s not in shown]
    if not windows or not hidden:
        return Completed(shell)
    added: list[ShellOpening] = []
    guessed: list[FacadeSide] = []
    for side in hidden:
        spacing = _rear_spacing(shell) if side == FacadeSide.REAR else SIDE_SPACING
        new: list[ShellOpening] = []
        for v in shell.volumes:
            for storey in range(v.base_storey, v.base_storey + v.storeys):
                style = _style(windows, storey)
                if (
                    style is None
                    or (v.garage and storey == 0)
                    or _pattern_read(shell, v, side, storey)
                    or _under_the_roof(v, side, storey)
                ):
                    continue
                for lo, hi in _free(shell, v, side, storey):
                    n = max(1, round((hi - lo) / spacing))
                    new += [
                        ShellOpening(
                            volume=v.key,
                            facade=side,
                            storey=storey,
                            center=_center(v, side, lo + (k + 0.5) * (hi - lo) / n),
                            width_m=min(style.width, round((hi - lo) / n * 0.7, 2)),
                            height_m=style.height,
                            sill_m=style.sill,
                            kind="window",
                        )
                        for k in range(n)
                    ]
        if side == FacadeSide.REAR:
            new = _with_garden_door(shell, new)
        if new:
            guessed.append(side)
            added += new
    if not added or len(shell.openings) + len(added) > MAX_OPENINGS:
        return Completed(shell)
    done = Shell.model_validate(
        shell.model_copy(update={"openings": [*shell.openings, *added]}).model_dump()
    )
    names = ", ".join(s.value for s in guessed)
    return Completed(
        done,
        guessed,
        [
            f"Not seen on the pictures, designed to match the rest: the windows of the {names} "
            f"side{'s' if len(guessed) > 1 else ''}."
        ],
    )


def _with_garden_door(shell: Shell, openings: list[ShellOpening]) -> list[ShellOpening]:
    """The ground-storey window nearest the middle of the longest rear wall becomes the way to
    the garden, unless a glass door was seen on another side."""
    if any(o.kind == "glass_door" for o in shell.openings if o.facade != FacadeSide.FRONT):
        return openings
    ground = [o for o in openings if o.storey == 0]
    if not ground:
        return openings
    size = {v.key: v.width_m for v in shell.volumes}
    pick = min(ground, key=lambda o: (-size[o.volume], abs(o.center - 0.5), o.center))
    width, height = GARDEN_DOOR
    door = pick.model_copy(
        update={
            "kind": "glass_door",
            "width_m": min(width, round(size[pick.volume] * 0.6, 2)),
            "height_m": height,
            "sill_m": None,
        }
    )
    return [door if o is pick else o for o in openings]
