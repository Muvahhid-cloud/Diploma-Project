"""Facade orientation shared by the fitter and the storey completion (docs/plan-import.md §6.4).

Plan coordinates: x east, y north. A facade is named by the compass side it faces; elevations
are read from outside, so "left to right" on an elevation runs along a fixed plan direction per
facade. Counter-clockwise exterior walls (outside on their right) run in exactly that direction,
so a wall's direction tells its facade.
"""

from typing import Literal

from app.modules.plan_import.domain.sheet import Facade, PlanSide

Compass = Literal["south", "east", "north", "west"]
COMPASS: tuple[Compass, ...] = ("south", "east", "north", "west")  # counter-clockwise

#: Plan direction of "left to right" on the elevation of each facade (seen from outside).
ALONG: dict[Compass, tuple[int, int]] = {
    "south": (1, 0),
    "east": (0, 1),
    "north": (-1, 0),
    "west": (0, -1),
}

PLAN_SIDE: dict[PlanSide, Compass] = {
    "bottom": "south",
    "right": "east",
    "top": "north",
    "left": "west",
}

_TURN: dict[Facade, int] = {"front": 0, "right": 1, "rear": 2, "left": 3}


def facade_compass(front: Compass, facade: Facade) -> Compass:
    """The compass side of a facade, given the front's (left/right as seen facing the front)."""
    return COMPASS[(COMPASS.index(front) + _TURN[facade]) % 4]


def to_local(front: Compass, x: float, y: float) -> tuple[float, float]:
    """(u, v): u along the front from its left to its right, v from the front inwards."""
    if front == "south":
        return x, y
    if front == "east":
        return y, -x
    if front == "north":
        return -x, -y
    return -y, x


def from_local(front: Compass, u: float, v: float) -> tuple[float, float]:
    if front == "south":
        return u, v
    if front == "east":
        return -v, u
    if front == "north":
        return -u, -v
    return v, -u


def wall_compass(start: tuple[float, float], end: tuple[float, float]) -> Compass | None:
    """The facade of a counter-clockwise exterior wall (None when not axis-aligned)."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    tol = 1e-3  # directions from stored rotations carry float noise
    for side, (ax, ay) in ALONG.items():
        if (ax and dx * ax > tol and abs(dy) < tol) or (ay and dy * ay > tol and abs(dx) < tol):
            return side
    return None
