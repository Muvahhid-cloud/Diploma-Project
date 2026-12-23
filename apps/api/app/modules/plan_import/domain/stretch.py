"""Fit a designed house to the size written on its drawing (docs/plan-import.md §6.8).

The layout engine plans on its own grid, so the block it builds is a few percent off the overall
dimensions written on the elevations. This stretches the whole model along x and y so that the
exterior walls land exactly on the written size: a piecewise-linear map per axis that scales the
inside of the block (wall centrelines) and translates everything outside it (wall faces beyond
the centrelines, roof overhangs, canopies), so thicknesses and overhangs never change. Doors,
windows, stairs, stair openings, columns and furniture keep their sizes; only their positions
move. The caller re-validates the result and keeps the engine's model when a rule would break
(e.g. a room becoming too narrow). Pure.
"""

import itertools
import math
from dataclasses import dataclass

from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import (
    Door,
    Element,
    Roof,
    Room,
    Slab,
    Stair,
    Wall,
    Window,
)
from app.modules.building.enums import RelationshipKind, WallKind
from app.modules.building.geometry import stair_region, to_absolute
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Vec2

#: Larger corrections are not a grid effect: something else is off, leave the model alone.
MAX_STRETCH = 0.12


def _r(v: float) -> float:
    return round(v, 3)


@dataclass(frozen=True)
class _Axis:
    """Piecewise-linear map of one axis. Every wall line (`knots`: centreline, half thickness)
    moves rigidly with its thickness band, so wall faces stay exactly half a thickness from
    their centrelines; only the space between walls stretches; beyond the outer walls
    everything is translated (overhangs, canopies)."""

    knots: tuple[tuple[float, float, float], ...]  # (centre, half thickness, new centre)

    def __call__(self, v: float) -> float:
        k = self.knots
        if v <= k[0][0] - k[0][1]:
            return v + (k[0][2] - k[0][0])
        for c, h, n in k:
            if c - h - 1e-9 <= v <= c + h + 1e-9:
                return v + (n - c)
        for (c0, h0, n0), (c1, h1, n1) in itertools.pairwise(k):
            a, b = c0 + h0, c1 - h1
            if a <= v <= b:
                a2, b2 = n0 + h0, n1 - h1
                return a2 + (v - a) * (b2 - a2) / (b - a)
        return v + (k[-1][2] - k[-1][0])


def _knots(
    lines: dict[float, float], c0: float, scale: float
) -> tuple[tuple[float, float, float], ...]:
    """Merge wall lines closer than their bands; new centre = uniform scale about `c0`."""
    out: list[tuple[float, float, float]] = []
    for c in sorted(lines):
        h = lines[c]
        if out and c - h <= out[-1][0] + out[-1][1] + 1e-6:
            pc, ph, _ = out[-1]
            lo, hi = min(pc - ph, c - h), max(pc + ph, c + h)
            mid = (lo + hi) / 2
            out[-1] = (mid, (hi - lo) / 2, c0 + (mid - c0) * scale)
        else:
            out.append((c, h, c0 + (c - c0) * scale))
    return tuple(out)


@dataclass(frozen=True)
class Stretched:
    model: BuildingModel
    sx: float
    sy: float


def _rel(points: list[tuple[float, float]]) -> tuple[tuple[float, float], list[Vec2]]:
    ox, oy = _r(min(x for x, _ in points)), _r(min(y for _, y in points))
    return (ox, oy), [Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in points]


def stretch_to(
    model: BuildingModel, width: float, depth: float, wall_thickness: float
) -> Stretched | None:
    """`model` stretched so its ground-floor exterior walls measure `width` x `depth` over their
    outer faces; None if there is nothing to do or the correction is not a small one."""
    ground = model.levels[0].id
    ext = [
        e
        for e in model.elements
        if isinstance(e, Wall)
        and e.level_id == ground
        and e.properties.wall_kind == WallKind.EXTERIOR
    ]
    if not ext:
        return None
    pts = [p for w in ext for p in _line(w)]
    cx0, cx1 = min(x for x, _ in pts), max(x for x, _ in pts)
    cy0, cy1 = min(y for _, y in pts), max(y for _, y in pts)
    sx = (width - wall_thickness) / (cx1 - cx0)
    sy = (depth - wall_thickness) / (cy1 - cy0)
    if abs(sx - 1) < 1e-3 and abs(sy - 1) < 1e-3:
        return None
    if abs(sx - 1) > MAX_STRETCH or abs(sy - 1) > MAX_STRETCH:
        return None
    xs: dict[float, float] = {}
    ys: dict[float, float] = {}
    for w in (e for e in model.elements if isinstance(e, Wall)):
        (ax, ay), (bx, by) = _line(w)
        h = w.dimensions.thickness / 2
        if abs(ax - bx) < 1e-6:  # runs along y: a line of constant x
            key = round(ax, 4)
            xs[key] = max(xs.get(key, 0.0), h)
        elif abs(ay - by) < 1e-6:
            key = round(ay, 4)
            ys[key] = max(ys.get(key, 0.0), h)
        else:
            return None  # rectilinear houses only (v1)
    if len(xs) < 2 or len(ys) < 2:
        return None
    fx, fy = _Axis(_knots(xs, cx0, sx)), _Axis(_knots(ys, cy0, sy))

    def f(p: tuple[float, float]) -> tuple[float, float]:
        return (fx(p[0]), fy(p[1]))

    walls = {e.id: e for e in model.elements if isinstance(e, Wall)}
    new_walls: dict[object, Wall] = {}
    for w in walls.values():
        (a, b) = _line(w)
        a2, b2 = f(a), f(b)
        new_walls[w.id] = w.model_copy(
            update={
                "position": w.position.model_copy(update={"x": _r(a2[0]), "y": _r(a2[1])}),
                "dimensions": w.dimensions.model_copy(
                    update={"length": _r(math.hypot(b2[0] - a2[0], b2[1] - a2[1]))}
                ),
            }
        )
    out: list[Element] = []
    for e in model.elements:
        if isinstance(e, Wall):
            out.append(new_walls[e.id])
        elif isinstance(e, Door | Window):
            out.append(_opening(e, walls, new_walls, f))
        elif isinstance(e, Room):
            poly = [f(p) for p in to_absolute(e.properties.boundary, e.position, e.rotation)]
            (ox, oy), rel = _rel(poly)
            shape = ShapelyPolygon([(v.x, v.y) for v in rel])  # as stored (1 mm grid)
            out.append(
                e.model_copy(
                    update={
                        "position": e.position.model_copy(update={"x": ox, "y": oy}),
                        "properties": e.properties.model_copy(update={"boundary": rel}),
                        "dimensions": e.dimensions.model_copy(
                            update={"area": _r(shape.area), "perimeter": _r(shape.length)}
                        ),
                    }
                )
            )
        elif isinstance(e, Slab | Roof):
            out.append(_outlined(e, f))
        elif isinstance(e, Stair):
            region = stair_region(e)
            cx = sum(x for x, _ in region) / len(region)
            cy = sum(y for _, y in region) / len(region)
            nx, ny = f((cx, cy))
            out.append(_moved(e, nx - cx, ny - cy))
        else:  # furniture, columns, railings: moved, never resized
            nx, ny = f((e.position.x, e.position.y))
            out.append(_moved(e, nx - e.position.x, ny - e.position.y))
    return Stretched(model.model_copy(update={"elements": out}), sx, sy)


def _dir(angle: float) -> tuple[float, float]:
    """Direction of an axis angle; a quarter turn stored with rounding noise is snapped."""
    q = round(angle / (math.pi / 2))
    if abs(angle - q * math.pi / 2) < 1e-4:
        return ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[q % 4]
    return (math.cos(angle), math.sin(angle))


def _line(w: Wall) -> tuple[tuple[float, float], tuple[float, float]]:
    c, s = _dir(w.rotation.z)
    x, y, length = w.position.x, w.position.y, w.dimensions.length
    return (x, y), (x + c * length, y + s * length)


def _moved(e: Element, dx: float, dy: float) -> Element:
    p = e.position
    return e.model_copy(
        update={"position": p.model_copy(update={"x": _r(p.x + dx), "y": _r(p.y + dy)})}
    )


def _opening(e: Door | Window, walls: dict, new_walls: dict, f) -> Element:  # type: ignore[type-arg,no-untyped-def]
    host = next(
        (r.target_id for r in e.relationships if r.kind == RelationshipKind.HOSTED_BY), None
    )
    if host is None or host not in walls:
        return e
    old, new = walls[host], new_walls[host]
    c, s = _dir(old.rotation.z)
    centre = e.position.x + e.dimensions.width / 2
    (sx, sy), _ = _line(old)
    mx, my = f((sx + c * centre, sy + s * centre))
    (nx, ny), _ = _line(new)
    along = (mx - nx) * c + (my - ny) * s
    start = min(
        max(along - e.dimensions.width / 2, 0.0), new.dimensions.length - e.dimensions.width
    )
    return e.model_copy(update={"position": e.position.model_copy(update={"x": _r(start)})})


def _outlined(e: Slab | Roof, f) -> Element:  # type: ignore[no-untyped-def]
    poly = [f(p) for p in to_absolute(e.properties.outline, e.position, e.rotation)]
    (ox, oy), rel = _rel(poly)
    if isinstance(e, Roof):
        return e.model_copy(
            update={
                "position": e.position.model_copy(update={"x": ox, "y": oy}),
                "properties": e.properties.model_copy(update={"outline": rel}),
            }
        )
    # Openings (stair wells) stretch with the walls around them; the stair keeps its size.
    holes_abs = [[f(p) for p in to_absolute(h, e.position, e.rotation)] for h in e.properties.holes]
    holes = [[Vec2(x=_r(x - ox), y=_r(y - oy)) for x, y in h] for h in holes_abs]
    area = ShapelyPolygon([(v.x, v.y) for v in rel], [[(v.x, v.y) for v in h] for h in holes]).area
    return e.model_copy(
        update={
            "position": e.position.model_copy(update={"x": ox, "y": oy}),
            "properties": e.properties.model_copy(update={"outline": rel, "holes": holes}),
            "dimensions": e.dimensions.model_copy(update={"area": _r(area)}),
        }
    )
