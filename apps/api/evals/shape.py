"""Shape score: how closely the built house's elevations match the picture's (S6, score v2).

The checklist (`evals/checklist.py`) asks whether the right parts exist; it cannot see that a
gable is too small or a window sits in the wrong place. This module compares geometry. A trace
(`evals/pictures/<name>.trace.json`) holds what a person traced over each straight elevation of
the picture: the skyline, the visible roof surfaces and the openings. The built model is drawn
in the same elevation and three things are compared, 0-100 each:

- skyline  — overlap of the two silhouettes. Two unrelated houses already overlap by more than
             half, so an overlap of SKYLINE_FLOOR or less scores 0.
- roof     — overlap (intersection / union) of the visible roof surfaces. This is what tells a
             gable wall from a roof slope, and low eaves from high ones. Left out where neither
             house shows roof in that view.
- openings — each traced opening is paired with a built one; a pair earns by position and size,
             and a missing or an extra opening earns nothing.

A view is compared at its own width (left end 0, right end 1, heights in the same unit, z = 0 on
the ground), because a picture has no scale: wrong proportions still cost. A photo is taken from
close by, so ridges look shorter than eaves; the model is therefore drawn from the camera
distance (CAMERA_DISTANCES, in house widths) that matches best. Chimneys, railings and outside
stairs are left out of both. Not measured: materials, colours and surface detail such as timber
framing.

A trace is made from the picture only. Never change one to match a result.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.building.elements import Chimney, Door, Element, Railing, Roof, Slab, Stair, Window
from app.modules.building.enums import DoorKind, RoofType, SlabKind
from app.modules.building.model import BuildingModel
from app.modules.plan_import.domain.views import (
    ELEVATIONS,
    Camera,
    Face,
    _dot,
    _Panel,
    _raster,
    element_faces,
)

View = Literal["front", "rear", "left", "right"]
Kind = Literal["window", "door", "garage"]
Point = tuple[float, float]
Box = tuple[float, float, float, float]

VIEW_WEIGHTS: dict[View, int] = {"front": 2, "rear": 1, "left": 1, "right": 1}
PART_WEIGHTS = {"skyline": 0.35, "roof": 0.35, "openings": 0.30}
SKYLINE_FLOOR = 0.6
ROOF_MIN_SHARE = 0.03  # of the silhouette; below it in both houses the view shows no roof
OPENING_REACH = 0.12  # share of the view's width (about one window) at which a pair earns nothing
OPENING_MIN_VISIBLE = 0.4  # share of an opening not hidden behind something nearer
CAMERA_DISTANCES = (1.0, 1.4, 2.0, 3.0, 6.0, math.inf)
EYE_HEIGHT_M = 1.6
GRID = 240  # cells across a view

CAMERAS: dict[View, Camera] = {
    "front": ELEVATIONS[0][1],
    "rear": ELEVATIONS[1][1],
    "left": ELEVATIONS[2][1],
    "right": ELEVATIONS[3][1],
}
_SCREEN = Camera(toward=(0.0, 0.0, -1.0), right=(1.0, 0.0, 0.0), up=(0.0, 1.0, 0.0))


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TracedOpening(_Model):
    kind: Kind
    box: Box  # left, top, right, bottom

    @model_validator(mode="after")
    def _ordered(self) -> "TracedOpening":
        x0, y0, x1, y1 = self.box
        if x0 >= x1 or y0 >= y1:
            raise ValueError("an opening's box is left, top, right, bottom")
        return self


class TracedView(_Model):
    """One elevation in panel pixels (y down)."""

    ground: float
    skyline: list[Point] = Field(min_length=2)  # left to right, without chimneys
    roofs: list[list[Point]] = Field(default_factory=list)  # visible roof surfaces
    openings: list[TracedOpening] = Field(default_factory=list)

    @model_validator(mode="after")
    def _skyline_runs_right(self) -> "TracedView":
        xs = [p[0] for p in self.skyline]
        if xs != sorted(xs) or xs[0] == xs[-1]:
            raise ValueError("the skyline runs from left to right")
        if any(y >= self.ground for _, y in self.skyline):
            raise ValueError("the skyline is above the ground line")
        return self


class Trace(_Model):
    version: Literal[1] = 1
    panel_width: float = Field(gt=0)  # the width one view's panel was scaled to for tracing
    views: dict[View, TracedView] = Field(min_length=1)


@dataclass(frozen=True)
class Opening:
    kind: Kind
    box: Box  # x0, z0, x1, z1 in view widths, z up


@dataclass(frozen=True)
class Elevation:
    """One view on the common grid: heights per column, roof cells (row 0 at the ground)."""

    skyline: list[float]
    roof: frozenset[int]  # row * GRID + column
    openings: list[Opening]


class ViewScore(_Model):
    score: float
    skyline: float
    roof: float | None
    openings: float | None
    camera: float | None  # house widths; None = parallel projection
    openings_seen: int
    openings_built: int


class ShapeScore(_Model):
    score: float  # 0-100
    views: dict[View, ViewScore]


# --- the picture ------------------------------------------------------------------------------


def traced_elevation(view: TracedView) -> Elevation:
    left, right = view.skyline[0][0], view.skyline[-1][0]
    width = right - left

    def norm(p: Point) -> Point:
        return (p[0] - left) / width, (view.ground - p[1]) / width

    line = [norm(p) for p in view.skyline]
    heights = []
    for i in range(GRID):
        x = (i + 0.5) / GRID
        tops = [
            za + (zb - za) * (x - xa) / (xb - xa)
            for (xa, za), (xb, zb) in pairwise(line)
            if xa <= x <= xb and xb > xa
        ]
        heights.append(max(tops, default=0.0))
    rows = math.ceil(max(heights) * GRID) + 1
    mask = Image.new("1", (GRID, rows))
    draw = ImageDraw.Draw(mask)
    for polygon in view.roofs:
        draw.polygon([(x * GRID - 0.5, z * GRID - 0.5) for x, z in map(norm, polygon)], fill=1)
    pixels = mask.convert("L").tobytes()
    openings = []
    for o in view.openings:
        x0, z1 = norm((o.box[0], o.box[1]))
        x1, z0 = norm((o.box[2], o.box[3]))
        openings.append(Opening(o.kind, (x0, z0, x1, z1)))
    return Elevation(heights, frozenset(i for i, v in enumerate(pixels) if v), openings)


# --- the built house --------------------------------------------------------------------------


def _is_roof(el: Element, face: Face) -> bool:
    if isinstance(el, Slab):
        return el.properties.slab_kind == SlabKind.CANOPY
    if isinstance(el, Roof):
        # A flat roof shows its edge; a pitched one its slopes (gable walls and verges do not count)
        return el.properties.roof_type == RoofType.FLAT or face.normal[2] > 0.05
    return False


def _kind(el: Element) -> Kind | None:
    if isinstance(el, Window):
        return "window"
    if isinstance(el, Door):
        return "garage" if el.properties.door_kind == DoorKind.GARAGE else "door"
    return None


def _screen_faces(faces: Sequence[Face], cam: Camera, distance: float) -> list[Face]:
    """The faces in screen space (x, height, depth), seen from `distance` house widths. The
    perspective map keeps planes flat, so the depth buffer stays exact. A face turned away from
    the eye is made edge-on, so it is not drawn (a roof seen from below is a soffit, not roof)."""
    pts = [
        [(_dot(p, cam.right), _dot(p, cam.up), -_dot(p, cam.toward)) for p in f.points]
        for f in faces
    ]
    flat = [p for face in pts for p in face]
    x0, x1 = min(p[0] for p in flat), max(p[0] for p in flat)
    near = min(p[2] for p in flat)
    middle, away = (x0 + x1) / 2, distance * (x1 - x0)
    out = []
    for f, face in zip(faces, pts, strict=True):
        if math.isinf(away):
            to_eye = cam.toward
        else:  # the eye in model axes, relative to the face's first point
            x, z, d = face[0]
            rx, rz, rd = middle - x, EYE_HEIGHT_M - z, away - near + d
            to_eye = (
                rx * cam.right[0] + rz * cam.up[0] + rd * cam.toward[0],
                rx * cam.right[1] + rz * cam.up[1] + rd * cam.toward[1],
                rx * cam.right[2] + rz * cam.up[2] + rd * cam.toward[2],
            )
        hidden = not f.two_sided and _dot(f.normal, to_eye) <= 0
        moved = []
        for x, z, d in face:
            s = 1.0 if math.isinf(away) else away / (away + d - near)
            height = EYE_HEIGHT_M + (z - EYE_HEIGHT_M) * s
            moved.append((middle + (x - middle) * s, height, (d - near) * s))
        nx = ny = nz = 0.0
        for a, b in zip(moved, moved[1:] + moved[:1], strict=True):
            nx += (a[1] - b[1]) * (a[2] + b[2])
            ny += (a[2] - b[2]) * (a[0] + b[0])
            nz += (a[0] - b[0]) * (a[1] + b[1])
        size = math.sqrt(nx * nx + ny * ny + nz * nz)
        normal = (
            (nx / size, ny / size, nz / size) if size > 1e-12 and not hidden else (1.0, 0.0, 0.0)
        )
        out.append(Face(tuple(moved), normal, f.color, f.group, two_sided=True))
    return out


def built_elevation(model: BuildingModel, view: View, distance: float = math.inf) -> Elevation:
    pairs = [
        (el, face)
        for el, faces in element_faces(model, {})
        if not isinstance(el, Chimney | Railing | Stair)
        for face in faces
    ]
    if not pairs:
        return Elevation([0.0] * GRID, frozenset(), [])
    faces = _screen_faces([f for _, f in pairs], CAMERAS[view], distance)
    xs = [p[0] for f in faces for p in f.points]
    left, width = min(xs), max(xs) - min(xs)
    scale = GRID / width
    rows = max(1, math.ceil(max(p[1] for f in faces for p in f.points) * scale) + 1)
    panel = _Panel(GRID, rows, scale, -left * scale, float(rows), [])
    _raster(panel, _SCREEN, faces)

    heights = [0.0] * GRID
    roof: set[int] = set()
    seen: dict[int, int] = {}  # opening (index into `pairs` of its first face) -> visible cells
    first: dict[object, int] = {}
    for k, (el, _) in enumerate(pairs):
        first.setdefault(el.id, k)
    for cell, k in enumerate(panel.face):
        if k < 0:
            continue
        up, col = rows - 1 - cell // GRID, cell % GRID
        heights[col] = max(heights[col], (up + 0.5) / GRID)
        el, original = pairs[k]
        if _is_roof(el, original):
            roof.add(up * GRID + col)
        elif _kind(el) is not None:
            seen[first[el.id]] = seen.get(first[el.id], 0) + 1
    openings = []
    for k, cells in sorted(seen.items()):
        points = faces[k].points
        x0, x1 = min(p[0] for p in points), max(p[0] for p in points)
        z0, z1 = min(p[1] for p in points), max(p[1] for p in points)
        kind = _kind(pairs[k][0])
        if kind and cells >= OPENING_MIN_VISIBLE * (x1 - x0) * (z1 - z0) * scale * scale:
            openings.append(
                Opening(kind, ((x0 - left) / width, z0 / width, (x1 - left) / width, z1 / width))
            )
    return Elevation(heights, frozenset(roof), openings)


# --- comparing --------------------------------------------------------------------------------


def _alike(a: Opening, b: Opening) -> float:
    if (a.kind == "garage") != (b.kind == "garage"):
        return 0.0  # a glass door may be a window in either house, a garage door may not
    (ax0, az0, ax1, az1), (bx0, bz0, bx1, bz1) = a.box, b.box
    apart = math.hypot((ax0 + ax1 - bx0 - bx1) / 2, (az0 + az1 - bz0 - bz1) / 2)
    widths, heights = (ax1 - ax0, bx1 - bx0), (az1 - az0, bz1 - bz0)
    size = min(widths) / max(widths) * min(heights) / max(heights)
    return max(0.0, 1.0 - apart / OPENING_REACH) * math.sqrt(size)


def openings_score(seen: Sequence[Opening], built: Sequence[Opening]) -> float | None:
    """2 x the pairs' earnings / all openings of both houses; None when neither has any."""
    if not seen and not built:
        return None
    pairs = sorted(
        ((_alike(a, b), i, j) for i, a in enumerate(seen) for j, b in enumerate(built)),
        key=lambda p: (-p[0], p[1], p[2]),
    )
    used_a: set[int] = set()
    used_b: set[int] = set()
    earned = 0.0
    for value, i, j in pairs:
        if value > 0 and i not in used_a and j not in used_b:
            used_a.add(i)
            used_b.add(j)
            earned += value
    return 200.0 * earned / (len(seen) + len(built))


def compare(seen: Elevation, built: Elevation, camera: float = math.inf) -> ViewScore:
    both = sum(map(min, seen.skyline, built.skyline))
    either = sum(map(max, seen.skyline, built.skyline))
    overlap = both / either if either else 0.0
    parts: dict[str, float | None] = {
        "skyline": 100.0 * max(0.0, overlap - SKYLINE_FLOOR) / (1 - SKYLINE_FLOOR),
        "roof": None,
        "openings": openings_score(seen.openings, built.openings),
    }
    if any(len(e.roof) >= ROOF_MIN_SHARE * sum(e.skyline) * GRID for e in (seen, built) if e.roof):
        parts["roof"] = 100.0 * len(seen.roof & built.roof) / len(seen.roof | built.roof)
    counted = {k: v for k, v in parts.items() if v is not None}
    total = sum(PART_WEIGHTS[k] * v for k, v in counted.items())

    def r(value: float | None) -> float | None:
        return None if value is None else round(value, 1)

    return ViewScore(
        score=round(total / sum(PART_WEIGHTS[k] for k in counted), 1),
        skyline=round(parts["skyline"] or 0.0, 1),
        roof=r(parts["roof"]),
        openings=r(parts["openings"]),
        camera=None if math.isinf(camera) else camera,
        openings_seen=len(seen.openings),
        openings_built=len(built.openings),
    )


def shape_score(
    trace: Trace, model: BuildingModel | None, cameras: Iterable[float] = CAMERA_DISTANCES
) -> ShapeScore:
    """The weighted mean of the traced views (0 when nothing was built)."""
    cameras = tuple(cameras)
    views: dict[View, ViewScore] = {}
    for view, traced in trace.views.items():
        seen = traced_elevation(traced)
        if model is None:
            views[view] = compare(seen, Elevation([0.0] * GRID, frozenset(), []))
            continue
        tried = [compare(seen, built_elevation(model, view, c), c) for c in cameras]
        views[view] = max(tried, key=lambda s: s.score)
    weight = sum(VIEW_WEIGHTS[v] for v in views)
    return ShapeScore(
        score=round(sum(VIEW_WEIGHTS[v] * s.score for v, s in views.items()) / weight, 1),
        views=views,
    )


# --- a picture of the comparison --------------------------------------------------------------


def draw_comparison(trace: Trace, model: BuildingModel, result: ShapeScore) -> Image.Image:
    """Per view: the traced picture (top) and the built house (bottom) on the same grid. Grey is
    wall, dark is roof, blue is an opening, so a person can see what the score is about."""
    zoom, pad = 2, 12
    cell_h = GRID
    sheet = Image.new(
        "RGB", (len(trace.views) * (GRID * zoom + pad) + pad, 2 * (cell_h * zoom + pad)), "white"
    )
    for n, (view, traced) in enumerate(trace.views.items()):
        distance = result.views[view].camera or math.inf
        for row, e in enumerate((traced_elevation(traced), built_elevation(model, view, distance))):
            img = Image.new("RGB", (GRID, cell_h), "#dbeaf5")
            draw = ImageDraw.Draw(img)
            for col, height in enumerate(e.skyline):
                draw.line([(col, cell_h - 1), (col, cell_h - 1 - height * GRID)], fill="#c9c2b6")
            for cell in e.roof:
                img.putpixel((cell % GRID, max(0, cell_h - 1 - cell // GRID)), (70, 74, 84))
            for o in e.openings:
                x0, z0, x1, z1 = (v * GRID for v in o.box)
                draw.rectangle([x0, cell_h - 1 - z1, x1, cell_h - 1 - z0], outline="#1f5fbf")
            at = (pad + n * (GRID * zoom + pad), row * (cell_h * zoom + pad))
            sheet.paste(img.resize((GRID * zoom, cell_h * zoom), Image.Resampling.NEAREST), at)
    return sheet
