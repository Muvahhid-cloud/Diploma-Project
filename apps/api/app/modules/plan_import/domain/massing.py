"""The building's volumes from its elevations (docs/plan-import.md §6.7, user request 2026-11-16).

An elevation sheet without a floor plan still shows the massing exactly: the front elevation
gives the widths along the street, a side elevation the depths, each with its written overall
size, and both show which stretches are two storeys, which a lower wing or an open covered
terrace. This module reads that into plan rectangles (meters, x east along the front facade,
y north away from the street, origin at the house's south-west corner): the main block (the
tallest volume), the lower volumes beside it, and the canopies on each facade. Pure; positions
are the AI's fractions of the drawn width times the written width, never AI coordinates.
"""

from dataclasses import dataclass, field
from typing import Literal

from app.modules.plan_import.domain.sheet import ElevationPart, ElevationReading, SheetReading

Compass = Literal["S", "N", "W", "E"]
#: Facade -> plan side (front faces the street, south).
SIDE: dict[str, Compass] = {"front": "S", "rear": "N", "left": "W", "right": "E"}
#: Lower volumes thinner than this are drawing noise (a downpipe, a plinth step).
MIN_PART_M = 1.2


@dataclass(frozen=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def depth(self) -> float:
        return self.y1 - self.y0


@dataclass(frozen=True)
class Volume:
    rect: Rect
    storeys: int
    kind: Literal["enclosed", "covered_terrace"]
    #: The main block's side it stands against.
    side: Compass
    use: str | None = None
    railing: bool = False


@dataclass(frozen=True)
class CanopyAt:
    side: Compass
    #: Interval along the side (plan x for S/N, plan y for W/E), meters.
    a: float
    b: float
    storey: int


@dataclass(frozen=True)
class ChimneyAt:
    """A chimney seen on an elevation: along its facade (drawing meters), and its width."""

    side: Compass
    along: float
    width: float


@dataclass
class Massing:
    width: float  # overall, outer faces
    depth: float
    main: Rect
    storeys: int
    volumes: list[Volume] = field(default_factory=list)
    canopies: list[CanopyAt] = field(default_factory=list)
    chimneys: list[ChimneyAt] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)
    #: Facades whose elevation was read mirrored (left for right); positions on them flip.
    mirrored: set[str] = field(default_factory=set)


def _along(e: ElevationReading, u: float, length: float) -> float:
    """Plan coordinate along the facade of drawing fraction `u` (viewer outside, facing it)."""
    reverse = e.facade in ("rear", "left")  # rear: drawing left = east; left: drawing left = north
    return (1 - u if reverse else u) * length


def _interval(e: ElevationReading, u0: float, u1: float, length: float) -> tuple[float, float]:
    a, b = _along(e, u0, length), _along(e, u1, length)
    return (min(a, b), max(a, b))


def _parts(e: ElevationReading | None, length: float) -> list[tuple[float, float, ElevationPart]]:
    if e is None:
        return []
    out = []
    for p in e.parts:
        a, b = _interval(e, p.span.u0, p.span.u1, length)
        out.append((round(a, 3), round(b, 3), p))
    return out


def labelled(sheet: SheetReading) -> SheetReading:
    """Elevations the reading left unlabelled: the first one is the front, the next its right
    side (the consistency rule in `read_massing` mirrors the side when needed). Said so."""
    if all(e.facade is not None for e in sheet.elevations) or not sheet.elevations:
        return sheet
    taken = {e.facade for e in sheet.elevations if e.facade is not None}
    spare = [f for f in ("front", "right", "rear", "left") if f not in taken]
    out = []
    for e in sheet.elevations:
        if e.facade is None and spare:
            e = e.model_copy(update={"facade": spare.pop(0)})
        out.append(e)
    return sheet.model_copy(update={"elevations": out})


def _pick(sheet: SheetReading, facades: tuple[str, ...]) -> ElevationReading | None:
    """The first elevation of these facades that has readings (parts or a written width)."""
    for f in facades:
        e = sheet.elevation(f)  # type: ignore[arg-type]
        if e is not None and (e.parts or e.width_m):
            return e
    return None


def read_massing(sheet: SheetReading) -> Massing | None:
    """The volumes the elevations show, or None when they do not give both sizes."""
    unlabelled = any(e.facade is None for e in sheet.elevations)
    sheet = labelled(sheet)
    b = sheet.building
    ex = _pick(sheet, ("front", "rear"))
    ey = _pick(sheet, ("right", "left"))
    width = (ex.width_m if ex else None) or b.estimated_width_m
    depth = (ey.width_m if ey else None) or b.estimated_depth_m
    if not width or not depth or (ex is None and ey is None):
        return None
    xs, ys = _parts(ex, width), _parts(ey, depth)
    storeys = max([p.storeys for *_, p in xs + ys] or [b.storeys or 1])
    storeys = max(1, min(3, storeys))

    def main_range(
        parts: list[tuple[float, float, ElevationPart]], length: float
    ) -> tuple[float, float]:
        tall = [(a, c) for a, c, p in parts if p.storeys == storeys and p.kind == "enclosed"]
        if not tall:
            return (0.0, length)
        return (min(a for a, _ in tall), max(c for _, c in tall))

    mx0, mx1 = main_range(xs, width)
    my0, my1 = main_range(ys, depth)
    main = Rect(mx0, my0, mx1, my1)
    m = Massing(width, depth, main, storeys)

    def lower(
        parts: list[tuple[float, float, ElevationPart]],
    ) -> list[tuple[float, float, ElevationPart]]:
        return [(a, c, p) for a, c, p in parts if p.storeys < storeys or p.kind != "enclosed"]

    low_x, low_y = lower(xs), lower(ys)
    # Consistency: a lower volume seen in front of the block on the front/rear elevation stands
    # on that side; if the side elevation puts its lower volume at the other end, the side
    # elevation was read mirrored (left for right): mirror it.
    in_front = ex is not None and any(a < mx1 - 0.05 and c > mx0 + 0.05 for a, c, _ in low_x)
    if in_front and ex is not None and low_y:
        want_south = ex.facade == "front"
        ends = [("S" if c <= my0 + 0.05 else "N" if a >= my1 - 0.05 else None) for a, c, _ in low_y]
        if any(e is not None for e in ends) and all(
            e == ("N" if want_south else "S") for e in ends if e is not None
        ):
            ys = [(round(depth - c, 3), round(depth - a, 3), p) for a, c, p in ys]
            my0, my1 = depth - my1, depth - my0
            main = Rect(mx0, my0, mx1, my1)
            m.main = main
            low_y = lower(ys)
            if ey is not None and ey.facade is not None:
                m.mirrored.add(ey.facade)
            m.applied.append("The side elevation was read mirrored; turned to match the front.")
    # Lower volumes beyond the main block in depth (seen on the side elevation): their width
    # along the front comes from the front elevation's lower stretch, else the main width.
    span_x = (min(a for a, _, _ in low_x), max(c for _, c, _ in low_x)) if low_x else (mx0, mx1)
    for a, c, p in low_y:
        if c - a < MIN_PART_M:
            continue
        if c <= my0 + 0.05:
            m.volumes.append(
                Volume(Rect(span_x[0], a, span_x[1], my0), p.storeys, p.kind, "S", p.use, p.railing)
            )
        elif a >= my1 - 0.05:
            m.volumes.append(
                Volume(Rect(span_x[0], my1, span_x[1], c), p.storeys, p.kind, "N", p.use, p.railing)
            )
    # Lower volumes beyond the main block in width (seen on the front elevation).
    span_y = (min(a for a, _, _ in low_y), max(c for _, c, _ in low_y)) if low_y else (my0, my1)
    for a, c, p in low_x:
        if c - a < MIN_PART_M:
            continue
        if c <= mx0 + 0.05:
            m.volumes.append(
                Volume(Rect(a, span_y[0], mx0, span_y[1]), p.storeys, p.kind, "W", p.use, p.railing)
            )
        elif a >= mx1 - 0.05:
            m.volumes.append(
                Volume(Rect(mx1, span_y[0], c, span_y[1]), p.storeys, p.kind, "E", p.use, p.railing)
            )
    for e, length in ((ex, width), (ey, depth)):
        if e is None or e.facade is None:
            continue
        for cp in e.canopies:
            a, c = _interval(e, cp.span.u0, cp.span.u1, length)
            if e.facade in m.mirrored:
                a, c = length - c, length - a
            m.canopies.append(CanopyAt(SIDE[e.facade], a, c, cp.storey))
        for ch in e.chimneys:
            a, c = _interval(e, ch.u0, ch.u1, length)
            if e.facade in m.mirrored:
                a, c = length - c, length - a
            m.chimneys.append(ChimneyAt(SIDE[e.facade], (a + c) / 2, c - a))
    for v in m.volumes:
        what = "covered terrace" if v.kind == "covered_terrace" else f"{v.storeys}-storey wing"
        m.applied.append(
            f"A {what} of about {v.rect.width:.1f} x {v.rect.depth:.1f} m on the "
            f"{_SIDE_NAME[v.side]} side, from the elevations."
        )
    if unlabelled:
        m.applied.insert(
            0, "Facades not labelled on the sheet: the first elevation is taken as the front."
        )
    m.applied.insert(
        0,
        f"Massing from the elevations: {width:.2f} x {depth:.2f} m overall, main block about "
        f"{main.width:.1f} x {main.depth:.1f} m, {storeys} storey(s).",
    )
    return m


_SIDE_NAME = {"S": "front", "N": "rear", "W": "left", "E": "right"}
