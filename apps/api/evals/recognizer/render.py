"""A photo-like picture of a built house, with exact marks for every part.

A pinhole camera and the sun look at the model's outside faces (`views.element_faces`); every
pixel knows the element it shows, so the marks are measured, never guessed. Materials are our CC0
textures; siding, glass, trees and sky are made from noise. Same seed -> the same picture."""

import json
import math
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw, ImageFilter

from app.modules.building.elements import Chimney, Door, Element, Roof, Slab, Window
from app.modules.building.enums import DoorKind, SlabKind
from app.modules.building.model import BuildingModel
from app.modules.plan_import.domain import views
from app.modules.plan_import.domain.views import Face
from evals.recognizer.houses import DATA
from evals.recognizer.street import street

Array = NDArray[Any]
Side = Literal["front", "rear", "left", "right"]
TOWARD: dict[Side, float] = {"front": -90, "rear": 90, "left": 180, "right": 0}  # degrees in plan
# What every pixel is. The first group is built in 3D, the second is only recognised and left out.
CLASSES = (
    *("sky", "wall", "roof", "window", "door", "garage_door", "porch", "plant", "ground"),
    *("chimney", "fence", "neighbour", "vehicle", "person", "object"),
)
WALL, ROOF, WINDOW, DOOR, GARAGE, PORCH, PLANT, GROUND = range(1, 9)
CHIMNEY, FENCE, NEIGHBOUR, VEHICLE, PERSON, OBJECT = range(9, 15)
HOUSE = frozenset((WALL, ROOF, WINDOW, DOOR, GARAGE, PORCH, CHIMNEY))
MIN_VISIBLE = 0.3  # an opening hidden more than this is not marked


@dataclass(frozen=True)
class Mark:
    kind: str
    box: tuple[float, float, float, float]  # left, top, right, bottom in pixels


@dataclass(frozen=True)
class Picture:
    image: Image.Image
    classes: Image.Image  # one CLASSES index per pixel
    marks: list[Mark]


@dataclass(frozen=True)
class _Part:
    face: Face
    element: int
    cls: int
    look: str  # material id | glass | leaf | bar | trim | paint


def _hex(c: str) -> Array:
    return np.array([int(c[i : i + 2], 16) for i in (1, 3, 5)], float) / 255


@cache
def _library() -> tuple[dict[str, Any], dict[str, str]]:
    raw = json.loads((DATA / "materials/library.json").read_text("utf-8"))["materials"]
    # Each material is drawn with its own code colour, so a face says what it is made of.
    codes = {m["id"]: f"#01{i:02x}4d" for i, m in enumerate(raw)}
    return {m["id"]: m for m in raw}, codes


@cache
def _texture(path: str) -> Array:
    img = (
        Image.open(DATA / "materials" / path)
        .convert("RGB")
        .resize((256, 256), Image.Resampling.BOX)
    )
    return np.asarray(img).astype(float) / 255


def _noise(
    rng: np.random.Generator, shape: tuple[int, int], cell: float, octaves: int = 4
) -> Array:
    """Smooth noise in 0..1; `cell` is the size of the largest blobs in pixels."""
    h, w = shape
    out, total = np.zeros(shape), 0.0
    for k in range(octaves):
        size = max(1.0, cell / 2**k)
        small = rng.random((int(h / size) + 2, int(w / size) + 2)).astype(np.float32)
        layer = Image.fromarray(small).resize((w, h), Image.Resampling.BICUBIC)
        out += np.asarray(layer) / 2**k
        total += 1 / 2**k
    return np.clip(out / total, 0, 1)


# --- looking at faces -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Eye:
    """A pinhole at `at`, or parallel rays when `focal` is None (the sun; `scale` px per metre)."""

    at: Array
    forward: Array
    right: Array
    up: Array
    cx: float
    cy: float
    focal: float | None
    scale: float = 1.0

    def project(self, p: Array) -> tuple[Array, Array]:
        d = p - self.at
        s = self.scale if self.focal is None else self.focal / (d @ self.forward)
        return self.cx + d @ self.right * s, self.cy - d @ self.up * s

    def depth(self, normal: Array, point: Array, x: Array, y: Array) -> Array:
        """Distance along `forward` to the plane at the given pixels."""
        with np.errstate(divide="ignore", invalid="ignore"):
            s = self.focal or self.scale
            u, v = (x - self.cx) / s, (self.cy - y) / s
            side = u * (normal @ self.right) + v * (normal @ self.up)
            if self.focal is None:
                return np.asarray((normal @ (point - self.at) - side) / (normal @ self.forward))
            return np.asarray(normal @ (point - self.at) / (normal @ self.forward + side))

    def points(self, depth: Array, x: Array, y: Array) -> Array:
        s = self.focal or self.scale
        k = depth if self.focal is not None else np.ones_like(depth)
        u, v = (x - self.cx) / s * k, (self.cy - y) / s * k
        out = self.at + depth[..., None] * self.forward
        return np.asarray(out + u[..., None] * self.right + v[..., None] * self.up)


def _draw(eye: _Eye, faces: list[Face], w: int, h: int) -> tuple[Array, Array]:
    """Both sides of every face are drawn: a roof has an underside."""
    depth, index = np.full((h, w), np.inf), np.full((h, w), -1)
    for k, f in enumerate(faces):
        pts, n = np.array(f.points), np.array(f.normal)
        if abs(n @ (eye.forward if eye.focal is None else eye.at - pts[0])) <= 1e-9:
            continue  # edge-on
        px, py = eye.project(pts)
        x0, x1 = max(0, math.floor(px.min())), min(w, math.ceil(px.max()) + 1)
        y0, y1 = max(0, math.floor(py.min())), min(h, math.ceil(py.max()) + 1)
        if x0 >= x1 or y0 >= y1:
            continue
        mask = Image.new("1", (x1 - x0, y1 - y0))
        outline = [(float(a) - x0 - 0.5, float(b) - y0 - 0.5) for a, b in zip(px, py, strict=True)]
        ImageDraw.Draw(mask).polygon(outline, fill=1)
        yy, xx = np.mgrid[y0:y1, x0:x1] + 0.5
        d = eye.depth(n, pts[0], xx, yy)
        near = np.asarray(mask) & (d < depth[y0:y1, x0:x1]) & (d > 0)
        depth[y0:y1, x0:x1][near] = d[near]
        index[y0:y1, x0:x1][near] = k
    return depth, index


# --- the house as parts -----------------------------------------------------------------------


def _class(el: Element) -> int:
    if isinstance(el, Window):
        return WINDOW
    if isinstance(el, Door):
        return GARAGE if el.properties.door_kind == DoorKind.GARAGE else DOOR
    if isinstance(el, Roof):
        return ROOF
    if isinstance(el, Chimney):
        return CHIMNEY
    if isinstance(el, Slab):  # the edge of a floor is part of the wall
        outside = el.properties.slab_kind in (SlabKind.CANOPY, SlabKind.BALCONY)
        return PORCH if outside or el.semantic_key == "slab:porch" else WALL
    return WALL if el.type == "wall" else PORCH


def _gable_wall(face: Face) -> bool:
    """The wall under a gable belongs to the roof element, but a person sees a wall. The slanted
    boards along its edge are roof: long, but nowhere thick."""
    if abs(face.normal[2]) > 0.05:
        return False
    pts = np.array(face.points)
    u, z = pts @ np.array([-face.normal[1], face.normal[0], 0.0]), pts[:, 2]
    area = 0.5 * abs(float(np.dot(u, np.roll(z, 1)) - np.dot(z, np.roll(u, 1))))
    return area > 0.4 * max(float(np.ptp(u)), 0.01)


def _gable_glass(face: Face, rng: np.random.Generator) -> list[Face]:
    """Glass under the slope of a gable: one pane field, or one on each side of a post."""
    halved = len(face.points) == 4
    pts = np.array(list(dict.fromkeys(face.points)))
    top = pts[np.argmax(pts[:, 2])]
    low = pts[[i for i in range(3) if i != int(np.argmax(pts[:, 2]))]]
    middle, k = pts.mean(0), rng.uniform(0.5, 0.88)
    push = np.array(face.normal) * 0.03
    top, a, b = (middle + (q - middle) * k + push for q in (top, low[0], low[1]))
    foot = a + (b - a) * float(np.clip((top - a) @ (b - a) / ((b - a) @ (b - a)), 0, 1))
    fields = [(a, b, top)]
    if not halved and rng.random() < 0.6:
        gap = (b - a) / np.linalg.norm(b - a) * 0.08
        lift = np.array([0, 0, 0.12])
        fields = [(a, foot - gap, top - gap - lift), (foot + gap, b, top + gap - lift)]
        if rng.random() < 0.3:
            fields = fields[: 1 if rng.random() < 0.5 else 2][-1:]
    return [
        Face(
            tuple((float(q[0]), float(q[1]), float(q[2])) for q in f),
            face.normal,
            (0, 0, 0),
            0,
            two_sided=True,
        )
        for f in fields
    ]


def _box(face: Face) -> tuple[Array, Array, float, float]:
    """An upright rectangle: lower left corner, direction along it, its width and height."""
    pts = np.array(face.points)
    along = np.array([-face.normal[1], face.normal[0], 0.0])
    s, z = pts @ along, pts[:, 2]
    k = int(np.argmin(s + z))
    return pts[k], along, float(np.ptp(s)), float(np.ptp(z))


def _strip(face: Face, u0: float, u1: float, z0: float, z1: float, proud: float) -> Face:
    at, along, _, _ = _box(face)
    at = at + np.array(face.normal) * proud
    corners = [
        at + along * u + np.array([0, 0, z]) for u, z in ((u0, z0), (u1, z0), (u1, z1), (u0, z1))
    ]
    return Face(
        tuple((float(a), float(b), float(c)) for a, b, c in corners), face.normal, face.color, 0
    )


@dataclass(frozen=True)
class _House:
    parts: list[_Part]
    elements: list[Element]
    openings: dict[int, Face]  # element -> what is marked: the opening with its frame


def _house(model: BuildingModel, rng: np.random.Generator) -> _House:
    _, codes = _library()
    names = {views._rgb(c): m for m, c in codes.items()}
    glass = views._rgb(views.GLASS)
    casing = float(rng.choice((0.0, 0.06, 0.1, 0.14)))
    joined = rng.random() < 0.65  # casing and frame of one colour look like one thing
    bars, sashes = rng.random() < 0.45, rng.random() < 0.5
    post = float(rng.uniform(0.05, 0.18)) if rng.random() < 0.6 else 0.0
    panes, lamps = rng.random() < 0.6, rng.random() < 0.6
    glazed = rng.random() < 0.2  # glass under the gables
    vents = not glazed and rng.random() < 0.4
    out: list[_Part] = []
    elements: list[Element] = []
    openings: dict[int, Face] = {}
    slopes: list[tuple[Element, Face]] = []
    for el, faces in views.element_faces(model, codes):
        k, cls = len(elements), _class(el)
        elements.append(el)
        for i, f in enumerate(faces):
            look = names.get(f.color, "paint")
            if isinstance(el, Roof):
                cls = WALL if _gable_wall(f) else ROOF
                # A pointed gable is drawn as two halves: glass on each side of its middle.
                if cls == WALL and glazed and len(set(f.points)) == 3:
                    slopes += [(el, pane) for pane in _gable_glass(f, rng)]
            opening = cls in (WINDOW, DOOR, GARAGE)
            if opening and i == 0:
                _, _, w, h = _box(f)
                foot = 0.0 if cls != WINDOW else -casing
                openings[k] = f
                if joined:
                    openings[k] = _strip(f, -casing, w + casing, foot, h + casing, 0)
                sides = [(-casing, 0.0, foot, h + casing), (w, w + casing, foot, h + casing)]
                sides += [(0.0, w, h, h + casing)] + [(0.0, w, foot, 0.0)] * (cls == WINDOW)
                for a, b, lo, hi in sides if casing else []:
                    look_ = "bar" if joined else "trim"
                    out.append(
                        _Part(_strip(f, a, b, lo, hi, -0.005), k, cls if joined else WALL, look_)
                    )
                if lamps and cls != WINDOW:
                    for u in (-0.55, w + 0.35):
                        out.append(_Part(_strip(f, u, u + 0.18, 1.6, 2.0, -0.004), k, WALL, "lamp"))
            if f.color == glass or (opening and i == 1):
                look = "glass" if f.color == glass or look == "glass" else "leaf"
                _, _, w, h = _box(f)
                lines: list[tuple[float, float, float, float]] = []
                if look == "glass" and bars:
                    cols, rows = max(2, round(w / 0.45)), max(2, round(h / 0.5))
                    lines += [
                        (w * c / cols - 0.012, w * c / cols + 0.012, 0, h) for c in range(1, cols)
                    ]
                    lines += [
                        (0, w, h * r / rows - 0.012, h * r / rows + 0.012) for r in range(1, rows)
                    ]
                if look == "glass" and sashes and cls == WINDOW and h > 0.8:
                    lines.append((0, w, h / 2 - 0.03, h / 2 + 0.03))
                if look == "glass" and post and w > 1.3:  # one wide window of several units
                    n = max(2, round(w / 0.85))
                    lines += [
                        (w * c / n - post / 2, w * c / n + post / 2, 0, h) for c in range(1, n)
                    ]
                for a, b, lo, hi in lines:
                    out.append(_Part(_strip(f, a, b, lo, hi, 0.004), k, cls, "bar"))
                if look == "leaf" and cls == GARAGE:
                    n = max(3, round(w / 0.6))
                    for c in range(n) if panes else []:
                        a, b = w * (c + 0.12) / n, w * (c + 0.88) / n
                        out.append(
                            _Part(_strip(f, a, b, h * 0.8, h * 0.94, 0.012), k, cls, "glass")
                        )
                    out.append(
                        _Part(
                            _strip(f, w / 2 - 0.05, w / 2 + 0.05, 0.5, 0.8, 0.012), k, cls, "lamp"
                        )
                    )
                elif look == "leaf" and panes:
                    lit = _strip(f, w * 0.2, w * 0.8, h * rng.uniform(0.35, 0.7), h * 0.92, 0.012)
                    out.append(_Part(lit, k, cls, "glass"))
            elif opening and look == "paint":  # a shutter, or the grooves of a garage door
                shutter = cls != GARAGE
                out.append(_Part(f, k, WALL if shutter else cls, "paint" if shutter else "groove"))
                continue
            elif opening and i > 1:
                look = "bar"
            out.append(_Part(f, k, cls, look))
            if cls == WALL and i == 0 and len(f.points) == 4 and abs(f.normal[2]) < 1e-6:
                out += _fittings(f, k, rng)
            if cls == WALL and vents and len(set(f.points)) == 3 and abs(f.normal[2]) < 1e-6:
                out += _vent(f, k, rng)
    out += _porch_rails(elements, model, rng)
    for el, pane in slopes:
        k = len(elements)
        elements.append(el)
        openings[k] = pane
        out.append(_Part(pane, k, WINDOW, "glass"))
        start, end, top = (np.array(q) for q in pane.points)
        run, count = end - start, int(rng.integers(1, 5))
        beside, long = run / np.linalg.norm(run), float(np.linalg.norm(run))
        peak = float((top - start) @ beside)
        for c in range(1, count + 1):  # its upright bars, up to the slope
            u = long * c / (count + 1)
            share = u / peak if u < peak else (long - u) / max(long - peak, 1e-6)
            foot = start + beside * u + np.array(pane.normal) * 0.01
            left, right = (foot + beside * 0.03 * s for s in (-1, 1))
            low, rise = float(foot[2]), float(top[2] - start[2]) * min(1.0, share)
            out.append(_Part(_upright(left[:2], right[:2], low, low + rise), k, WINDOW, "bar"))
    return _House(out, elements, openings)


def _fittings(wall: Face, k: int, rng: np.random.Generator) -> list[_Part]:
    """Things on a wall that are no windows: meters, vents, downpipes, half-timbering."""
    _, _, w, h = _box(wall)
    out = []
    if w < 2 or h < 2:
        return []
    for _ in range(int(rng.integers(0, 3))):
        u, z = rng.uniform(0.2, w - 0.8), rng.uniform(0.2, h - 1)
        a, b = rng.uniform(0.15, 0.55), rng.uniform(0.15, 0.7)
        look = str(rng.choice(["lamp", "metal", "trim"]))
        out.append(_Part(_strip(wall, u, u + a, z, z + b, 0.004), k, WALL, look))
    if rng.random() < 0.3:
        u = 0.1 if rng.random() < 0.5 else w - 0.2
        out.append(_Part(_strip(wall, u, u + 0.1, 0, h, 0.004), k, WALL, "trim"))
    if rng.random() < 0.07:
        n = max(2, round(w / rng.uniform(0.9, 1.6)))
        for a, b, lo, hi in (
            *((w * c / n - 0.08, w * c / n + 0.08, 0, h) for c in range(n + 1)),
            *((0, w, z - 0.09, z + 0.09) for z in (0.1, h / 2, h - 0.1)),
        ):
            out.append(_Part(_strip(wall, a, b, lo, hi, 0.003), k, WALL, "lamp"))
    return out


def _vent(gable: Face, k: int, rng: np.random.Generator) -> list[_Part]:
    """A louvred air vent high under a gable: it looks like a small window and is none."""
    start, end, top = (np.array(p) for p in dict.fromkeys(gable.points))
    long = float(np.linalg.norm(end - start))
    beside = (end - start) / long
    if max(start[2], end[2]) > top[2] - 0.8 or not 0.25 < (top - start) @ beside / long < 0.75:
        return []  # too low, or the peak is at the wall's end
    rise, out = float(top[2] - start[2]), np.array(gable.normal)
    wide, high = rng.uniform(0.3, 0.7), min(rng.uniform(0.4, 0.9), rise * 0.4)
    low = float(start[2]) + rise * rng.uniform(0.35, 0.5)
    middle = start + beside * float((top - start) @ beside)

    def board(half: float, z0: float, z1: float, off: float, look: str) -> _Part:
        a, b = (middle + beside * half * s + out * off for s in (-1, 1))
        return _Part(_upright(a[:2], b[:2], z0, z1), k, WALL, look)

    parts = [board(wide / 2 + 0.07, low - 0.07, low + high + 0.07, 0.01, "trim")]
    parts.append(board(wide / 2, low, low + high, 0.02, str(rng.choice(["lamp", "metal"]))))
    for z in np.arange(low + 0.05, low + high - 0.03, 0.09):
        parts.append(board(wide / 2, float(z), float(z) + 0.045, 0.03, "trim"))
    return parts


def _upright(a: Array, b: Array, z0: float, z1: float, both: bool = True) -> Face:
    """An upright rectangle over the plan line a-b."""
    d = (b - a) / max(1e-9, float(np.hypot(*(b - a))))
    corners = ((a, z0), (b, z0), (b, z1), (a, z1))
    pts = tuple((float(p[0]), float(p[1]), float(z)) for p, z in corners)
    return Face(pts, (float(d[1]), -float(d[0]), 0.0), (128, 128, 128), 0, two_sided=both)


def _porch_rails(
    elements: list[Element], model: BuildingModel, rng: np.random.Generator
) -> list[_Part]:
    """Balusters between the posts of a porch, and boards under its floor."""
    posts = [k for k, el in enumerate(elements) if el.type == "column"]
    if len(posts) < 2 or rng.random() < 0.35:
        return []
    faces = dict(enumerate(fs for _, fs in views.element_faces(model, {})))
    feet = {k: np.array([p for f in faces[k] for p in f.points]) for k in posts}
    out = []
    order = sorted(posts, key=lambda k: tuple(feet[k].mean(0)[:2].round(2)))
    for a, b in pairwise(order):
        pa, pb, z = feet[a].mean(0)[:2], feet[b].mean(0)[:2], float(feet[a][:, 2].min())
        long = float(np.hypot(*(pb - pa)))
        if long < 0.8 or min(abs(pb - pa)) > 0.05 or rng.random() < 0.25:
            continue
        step = rng.uniform(0.1, 0.16)
        for t in np.arange(step, long, step) / long:
            at, half = pa + (pb - pa) * t, (pb - pa) / long * 0.02
            out.append(_Part(_upright(at - half, at + half, z + 0.1, z + 0.9), a, PORCH, "trim"))
        for lo in (0.08, 0.88):
            out.append(_Part(_upright(pa, pb, z + lo, z + lo + 0.07), a, PORCH, "trim"))
    return out


def _surroundings(lo: Array, hi: Array, back: Array, rng: np.random.Generator) -> list[_Part]:
    """What stands around a house and is not part of it: a fence and the neighbours' houses,
    whose windows are not marked."""
    right = np.array([-back[1], back[0]])
    middle, size = ((lo + hi) / 2)[:2], float(np.hypot(*(hi - lo)[:2]))
    ground, away = float(lo[2]), -back[:2]
    out: list[_Part] = []

    def add(face: Face, look: str) -> None:
        out.append(_Part(face, 0, FENCE if look == "fence" else NEIGHBOUR, look))

    if rng.random() < 0.5:
        line = middle + away * size * rng.uniform(0.2, 0.9)
        height = ground + rng.uniform(1.2, 2.0)
        for side in (-1, 1):
            if rng.random() < 0.8:
                near = line + right * side * size * 0.3
                add(_upright(near, line + right * side * 60, ground, height), "fence")
    for side in (-1, 1):
        if rng.random() < 0.35:
            continue
        w, d, h = rng.uniform(6, 11), rng.uniform(6, 10), rng.uniform(2.8, 5.8)
        c = middle + right * side * (size * 0.6 + w * rng.uniform(0.5, 1.6))
        c = c + away * rng.uniform(-3, 14)
        a, b = c - right * w / 2, c + right * w / 2
        paint = str(rng.choice(["pale", "brick", "cladding_timber"]))
        add(_upright(a, b, ground, ground + h), paint)
        for e in (a, b):
            add(_upright(e, e + away * d, ground, ground + h), paint)
        top, peak = ground + h, ground + h + w * rng.uniform(0.2, 0.45)
        front = _upright(a, b, ground, top)
        ridge = (float(c[0]), float(c[1]), peak)
        gable = (front.points[3], front.points[2], ridge)
        add(Face(gable, front.normal, (0, 0, 0), 0, two_sided=True), paint)
        for e, sign in ((a, -1.0), (b, 1.0)):
            far, crest = e + away * d, c + away * d
            pts = ((e, top), (far, top), (crest, peak), (c, peak))
            slope = np.array([*(right * sign * (peak - top)), w / 2])
            slope /= np.linalg.norm(slope)
            corners = tuple((float(p[0]), float(p[1]), float(z)) for p, z in pts)
            normal = (float(slope[0]), float(slope[1]), float(slope[2]))
            add(Face(corners, normal, (0, 0, 0), 0, two_sided=True), "roof")
        for z in np.arange(0.9, h - 1.4, 2.8):
            for t in (0.25, 0.7):
                q = a + (b - a) * t - away * 0.03
                add(
                    _upright(q - right * 0.6, q + right * 0.6, ground + z, ground + z + 1.4), "trim"
                )
                q = q - away * 0.03
                pane = _upright(
                    q - right * 0.5, q + right * 0.5, ground + z + 0.1, ground + z + 1.3
                )
                add(pane, "glass")
        for e, sign in ((a, -1.0), (b, 1.0)):  # its sides have windows too
            out_ = right * sign
            for z in np.arange(0.9, h - 1.4, 2.8):
                for t in (0.2, 0.5, 0.8):
                    if rng.random() < 0.35:
                        continue
                    q, half = e + away * d * t + out_ * 0.03, away * rng.uniform(0.35, 0.7)
                    lo_, hi_ = ground + z, ground + z + rng.uniform(1.0, 1.5)
                    add(_upright(q - half * 1.15, q + half * 1.15, lo_, hi_), "trim")
                    q = q + out_ * 0.03
                    add(_upright(q - half, q + half, lo_ + 0.1, hi_ - 0.1), "glass")
        if rng.random() < 0.3:  # the neighbour's garage door
            q = a + (b - a) * rng.uniform(0.3, 0.7) - away * 0.08
            half = right * rng.uniform(1.2, 2.0)
            add(_upright(q - half, q + half, ground, ground + 2.2), "pale")
    return out


def _side_porch(lo: Array, hi: Array, back: Array, rng: np.random.Generator) -> list[_Part]:
    """A porch along another side of the house, seen from its end: thick posts and a beam with
    the garden showing between them. These gaps look like windows and are none."""
    right, away = np.array([-back[1], back[0]]), -back[:2]
    corners = np.array([(x, y) for x in (lo[0], hi[0]) for y in (lo[1], hi[1])])
    ground, look = float(lo[2]), str(rng.choice(["trim", "trim", "cladding_timber", "brick"]))
    out: list[_Part] = []

    def block(
        at: Array, wide: float, deep: float, z0: float, z1: float, cls: int, as_: str
    ) -> None:
        a, b = at - right * wide / 2, at + right * wide / 2
        ends = (
            (a, b),
            (b, b + away * deep),
            (b + away * deep, a + away * deep),
            (a + away * deep, a),
        )
        out.extend(_Part(_upright(p, q, z0, z1), 0, cls, as_) for p, q in ends)

    for side in (-1, 1):
        if rng.random() < 0.5:
            continue
        along, near = corners @ right * side, float((corners @ away).min())
        depth, start = rng.uniform(1.4, 3.4), float(along.max()) - rng.uniform(0.5, 0.8)
        long, first = (
            float(np.ptp(corners @ away)) * rng.uniform(0.3, 0.9),
            near + rng.uniform(0.6, 3),
        )
        floor, head = ground + rng.uniform(0.1, 0.9), ground + rng.uniform(2.5, 3.3)
        post = rng.uniform(0.12, 0.4)

        def at(
            u: float, v: float, side: int = side, start: float = start, first: float = first
        ) -> Array:
            return np.asarray(right * side * (start + u) + away * (first + v))

        block(at(depth / 2, 0), depth, long, ground, floor, PORCH, look)
        rows = np.linspace(0, long - post, max(2, round(long / 2.4)))
        for v in rows:
            block(at(depth - post / 2, float(v)), post, post, floor, head, PORCH, look)
        if rng.random() < 0.5:
            block(at(post / 2 + 0.3, 0), post, post, floor, head, PORCH, look)
        block(at(depth / 2, 0), depth, 0.15, head, head + 0.25, PORCH, look)
        if rng.random() < 0.5:  # a railing at its end
            block(at(depth / 2, 0), depth, 0.05, floor + 0.85, floor + 0.95, PORCH, look)
            for u in np.arange(0.1, depth, 0.14):
                block(at(float(u), 0), 0.03, 0.03, floor, floor + 0.85, PORCH, look)
        rise = rng.uniform(0.2, 1.1)
        inner, outer = at(-0.2, -0.3), at(depth + 0.3, -0.3)
        deep = away * (long + 0.6)
        tops = ((inner, rise + 0.3), (outer, 0.2), (outer + deep, 0.2), (inner + deep, rise + 0.3))
        points = tuple((float(q[0]), float(q[1]), head + z) for q, z in tops)
        slope = np.array([*(right * side * (rise + 0.1)), depth + 0.5])
        slope /= np.linalg.norm(slope)
        normal = (float(slope[0]), float(slope[1]), float(slope[2]))
        out.append(_Part(Face(points, normal, (0, 0, 0), 0, two_sided=True), 0, ROOF, "roof"))
        (x0, y0, z0), (x1, y1, z1) = points[:2]
        edge = ((x0, y0, z0), (x1, y1, z1), (x1, y1, head + 0.05), (x0, y0, head + 0.05))
        toward = (float(back[0]), float(back[1]), 0.0)
        out.append(_Part(Face(edge, toward, (0, 0, 0), 0, two_sided=True), 0, ROOF, "trim"))
    return out


# --- colours ----------------------------------------------------------------------------------


def _coat(style: str, base: Array, u: Array, z: Array) -> Array:
    """A painted wall: smooth, boards lying (lap) or standing (batten)."""
    if style == "lap":
        t = (z / 0.17) % 1
        return np.asarray(base * (0.9 + 0.12 * t - 0.32 * (t < 0.1))[..., None])
    if style == "batten":
        t = (u / 0.42) % 1
        return np.asarray(base * (1.0 - 0.3 * (t < 0.05) + 0.05 * (t > 0.88))[..., None])
    return np.broadcast_to(base, (*u.shape, 3)).copy()


def _material(name: str, u: Array, v: Array) -> Array:
    m = _library()[0].get(name)
    if m is None:
        return np.full((*u.shape, 3), 0.6)
    tex = m.get("textures", {})
    if "albedo" not in tex:
        flat = np.broadcast_to(_hex(m["color"]), (*u.shape, 3)).copy()
        if "seam" in name:
            flat *= (1 - 0.35 * ((u / 0.45) % 1 < 0.07))[..., None]
        return flat
    img, (tu, tv) = _texture(tex["albedo"]), tex["tile_size_m"]
    n = img.shape[0]
    a = (u / tu * n).astype(int) % n
    b = n - 1 - (v / tv * n).astype(int) % n
    return np.asarray(img[b, a] * _hex(tex.get("tint", "#ffffff")))


def _sky(rng: np.random.Generator, w: int, h: int) -> Array:
    t = np.linspace(0, 1, h)[:, None, None]
    top = np.array([0.36, 0.56, 0.82]) + rng.uniform(-0.12, 0.12)
    low = np.array([0.8, 0.87, 0.93]) + rng.uniform(-0.06, 0.06)
    clouds = np.clip((_noise(rng, (h, w), w / 2.5) - rng.uniform(0.35, 0.65)) * 4, 0, 1)[..., None]
    if rng.random() < 0.2:  # an overcast day
        top = low = np.array([0.78, 0.8, 0.83])
    return np.asarray((top + (low - top) * t) * (1 - clouds * 0.8) + 0.95 * clouds * 0.8)


def _plants(rng: np.random.Generator, img: Array, at: Array, light: float) -> Array:
    """Paint plants given as rows of (x, y, radius); returns where they are."""
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    leaf, big = _noise(rng, (h, w), 7, 3), _noise(rng, (h, w), 40, 3)
    where = np.zeros((h, w), bool)
    for x, y, r in at:
        d = np.hypot(xx - x, (yy - y) * rng.uniform(0.75, 1.25)) / r
        blob = d + (big - 0.5) * 0.9 + (leaf - 0.5) * 0.5 < 1
        green = np.array([rng.uniform(0.2, 0.42), rng.uniform(0.32, 0.5), rng.uniform(0.12, 0.24)])
        shade = (0.35 + 1.0 * leaf) * (1.15 - 0.45 * np.clip((yy - y) / r, -1, 1)) * light
        img[blob] = (green * shade[..., None])[blob]
        where |= blob
    return where


def _bare_trees(rng: np.random.Generator, img: Array, horizon: float) -> Array:
    """Trees without leaves behind the house: trunks that split into thinner branches."""
    h, w = img.shape[:2]
    mask = Image.new("1", (w, h))
    draw = ImageDraw.Draw(mask)

    def grow(x: float, y: float, angle: float, long: float, thick: float) -> None:
        x1, y1 = x + long * math.cos(angle), y - long * math.sin(angle)
        draw.line((x, y, x1, y1), fill=1, width=max(1, round(thick)))
        if long > h * 0.012 and thick > 0.7:
            for _ in range(int(rng.integers(2, 4))):
                turn = float(rng.normal(0, 0.45))
                grow(x1, y1, angle + turn, long * rng.uniform(0.6, 0.85), thick * 0.62)

    for _ in range(int(rng.integers(1, 5))):
        x = float(rng.uniform(0, w))
        grow(x, horizon + 0.03 * h, math.pi / 2, h * rng.uniform(0.08, 0.16), rng.uniform(5, 12))
    where = np.asarray(mask).copy()
    img[where] = np.array([0.3, 0.26, 0.22]) * rng.uniform(0.7, 1.5)
    return where


# --- the picture ------------------------------------------------------------------------------


def picture(model: BuildingModel, side: Side, seed: int, width: int = 672) -> Picture:
    rng = np.random.default_rng(seed)
    height = round(width * rng.uniform(0.7, 0.86))
    big = 1.5  # drawn larger, then scaled down for smooth edges
    w, h = round(width * big), round(height * big)
    house = _house(model, rng)
    parts, elements = house.parts, house.elements
    faces = [p.face for p in parts]
    cloud = np.array([p for f in faces for p in f.points])
    lo, hi = cloud.min(0), cloud.max(0)
    middle = (lo + hi) / 2

    # The camera: mostly straight on from the street, also at a corner or from above.
    above = rng.random() < 0.18
    turn = rng.normal(0, 3) if rng.random() < (0.15 if above else 0.7) else rng.uniform(-55, 55)
    tilt = math.radians(rng.uniform(12, 42)) if above else 0.0
    evening = rng.random() < 0.12
    plain = not evening and rng.random() < 0.15  # a drawing on white paper
    if abs(turn) < 9 and rng.random() < 0.5:
        b0 = math.radians(TOWARD[side])
        porch = _side_porch(lo, hi, np.array([math.cos(b0), math.sin(b0), 0.0]), rng)
        parts = parts + porch
        cloud = np.vstack([cloud, *(np.array(q.face.points) for q in porch)])
    a = math.radians(TOWARD[side] + turn)
    back = np.array([math.cos(a), math.sin(a), 0.0])
    right, up = np.array([-math.sin(a), math.cos(a), 0.0]), np.array([0.0, 0.0, 1.0])
    span = float(np.ptp(cloud @ right))
    eye_at = middle + back * (float(np.max((cloud - middle) @ back)) + span * rng.uniform(1.0, 2.2))
    eye_at[2] = lo[2] + rng.uniform(1.5, 3.2)
    ahead_, top = -back, up
    if above:
        away = float(np.linalg.norm(hi - lo)) * rng.uniform(1.0, 2.2)
        ahead_ = -back * math.cos(tilt) - up * math.sin(tilt)
        top = up * math.cos(tilt) - back * math.sin(tilt)
        eye_at = middle - ahead_ * away
    eye = _Eye(eye_at, ahead_, right, top, 0, 0, 1.0)
    px, py = eye.project(cloud)
    fill = rng.uniform(0.6, 0.92)
    focal = min(w * fill / float(np.ptp(px)), h * rng.uniform(0.55, 0.72) / float(np.ptp(py)))
    ground = h * rng.uniform(0.76, 0.86)
    foot = float(eye.project(np.array([[middle[0], middle[1], lo[2]]]))[1][0])
    room = max(0.0, w - float(np.ptp(px)) * focal)
    left = room * rng.uniform(0.25, 0.75)
    low = ground - foot * focal
    if above:  # the whole house in the middle of the picture
        low = h * rng.uniform(0.45, 0.55) - float(py.min() + py.max()) / 2 * focal
    eye = _Eye(eye_at, ahead_, right, top, left - float(px.min()) * focal, low, focal)
    parts = parts + _surroundings(lo, hi, back, rng)
    free = float((eye_at - middle) @ back) - float(np.hypot(*(hi - lo)[:2])) / 2
    for t in street(lo, hi, back, max(2.0, free), rng):
        parts.append(_Part(t.face, 0, CLASSES.index(t.kind), t.look))
    faces = [p.face for p in parts]
    depth, index = _draw(eye, faces, w, h)

    yy, xx = np.mgrid[0:h, 0:w] + 0.5
    dz = ahead_[2] + (eye.cy - yy) / focal * top[2]
    land = (index < 0) & (dz < -1e-3)
    with np.errstate(divide="ignore"):
        depth = np.where(land, (lo[2] - eye_at[2]) / dz, depth)
    land &= depth < 400
    seen = (index >= 0) | land
    at = eye.points(np.where(seen, depth, 1.0), xx, yy)

    # The sun: high, from the viewer's side of the house (or from behind it).
    b = a + math.radians(rng.uniform(-75, 75) if rng.random() < 0.8 else rng.uniform(100, 260))
    e = math.radians(rng.uniform(25, 60))
    to_sun = np.array([math.cos(b) * math.cos(e), math.sin(b) * math.cos(e), math.sin(e)])
    s_right = np.array([-math.sin(b), math.cos(b), 0.0])
    scale = 640 / (float(np.ptp(cloud @ s_right)) + 1)
    sun = _Eye(
        middle + to_sun * 100, -to_sun, s_right, np.cross(to_sun, s_right), 350, 450, None, scale
    )
    lit_depth, _ = _draw(sun, faces, 700, 900)
    sx, sy = sun.project(at)
    inside = (sx >= 0) & (sx < 700) & (sy >= 0) & (sy < 900)
    ix, iy = np.clip(sx, 0, 699).astype(int), np.clip(sy, 0, 899).astype(int)
    shadow = inside & ((at - sun.at) @ sun.forward > lit_depth[iy, ix] + 0.09)

    img = _sky(rng, w, h)
    light = float(rng.uniform(0.85, 1.1))
    if plain:
        img[:] = rng.choice((1.0, 0.96))
    elif evening:
        img *= np.linspace(0.35, 0.8, h)[:, None, None] * np.array([1.05, 0.9, 0.95])
    horizon = float(eye.cy) - focal * math.tan(tilt)
    behind = np.zeros((h, w), bool)
    if not above and rng.random() < 0.85:  # trees behind the house
        n = int(rng.integers(3, 16))
        trees = np.column_stack(
            (
                rng.uniform(-0.05, 1.05, n) * w,
                horizon - rng.uniform(0, 0.16, n) * h,
                rng.uniform(0.05, 0.2, n) * h,
            )
        )
        behind = _plants(rng, img, trees, light * 0.85)
    if not above and rng.random() < 0.35:
        behind |= _bare_trees(rng, img, horizon)
    far = (yy > horizon) & ~seen
    img[far] = np.array([0.35, 0.42, 0.25])

    # The garden, the drive to the garage and the path to the door.
    gx, gy = at[..., 0], at[..., 1]
    rough = _noise(rng, (h, w), 60)[..., None]
    cover = str(rng.choice(["grass"] * 6 + ["snow", "paving", "dry"]))
    if cover == "snow":
        lawn = np.array([0.93, 0.95, 1.0]) * (0.85 + 0.2 * rough)
    elif cover == "paving":
        lawn = _material(str(rng.choice(["concrete", "site_paving"])), gx, gy) * (0.7 + 0.5 * rough)
    else:
        lawn = _material("site_grass", gx, gy) * (0.7 + 0.8 * rough)
        if cover == "dry":
            lawn = lawn.mean(-1, keepdims=True) * np.array([1.5, 1.3, 0.85])
    if plain and rng.random() < 0.6:
        lawn = np.ones((h, w, 3)) * rng.uniform(1.2, 1.6)
    img[land] = lawn[land]
    img[far] = lawn[land].mean(0) if land.any() else img[far]
    if rng.random() < 0.4:  # the street, along the front
        ahead = (at - middle) @ back - float(np.hypot(*(hi - lo)[:2])) / 2
        kerb = float(rng.uniform(2, 9))
        road = land & (ahead > kerb)
        img[road] = (np.full(3, rng.uniform(0.25, 0.5)) * (0.85 + 0.3 * rough))[road]
        edge = land & (np.abs(ahead - kerb) < 0.15)
        img[edge] = 0.7
    for p, el in zip(parts, (elements[p.element] for p in parts), strict=True):
        if p.look != "leaf" or p.cls not in (DOOR, GARAGE):
            continue
        pts, n3 = np.array(p.face.points), np.array(p.face.normal)
        along = np.array([-n3[1], n3[0], 0.0])
        out = (at - pts[0]) @ n3
        across, edge = at @ along, 0.3 if isinstance(el, Door) else 0.0
        strip = land & (out > -0.5) & (across > (pts @ along).min() - edge)
        strip &= across < (pts @ along).max() + edge
        if p.cls == DOOR:
            strip &= out < 6
        tone = rng.uniform(0.7, 1.1)
        img[strip] = (_material(str(rng.choice(["concrete", "site_paving"])), gx, gy) * tone)[strip]

    # The house.
    coat = str(rng.choice(["smooth", "lap", "lap", "batten"]))
    trim = _hex("#f1efe9") if rng.random() < 0.7 else _hex("#33363a")
    leaf_color = {DOOR: rng.random(3) * 0.5 + 0.1, GARAGE: np.full(3, rng.uniform(0.2, 0.95))}
    frame = 0.92 if rng.random() < 0.6 else 0.15
    metal, boards = np.full(3, rng.uniform(0.35, 0.75)), np.array([0.5, 0.38, 0.27])
    reflected = _sky(rng, w, h) * rng.uniform(0.25, 0.75)
    dark = _noise(rng, (h, w), 90)[..., None]
    for k in np.unique(index[index >= 0]):
        p, m = parts[k], index == k
        n3 = np.array(p.face.normal)
        q = at[m]
        underside = float(n3 @ (eye.at - np.array(p.face.points[0]))) < 0
        level = math.hypot(n3[0], n3[1])
        along = np.array([-n3[1], n3[0], 0.0]) / level if level > 1e-6 else np.array([1.0, 0, 0])
        u, v = q @ along, q @ np.cross(n3, along)
        if p.look == "glass":
            one = np.random.default_rng((seed, p.element))
            c = 0.07 + reflected[m] * (dark[m] * 1.1) * one.uniform(0.3, 1.1)
            if evening and one.random() < 0.75:  # a lit room: things in it are not windows
                glow = np.array([1.0, 0.8, 0.42]) * one.uniform(0.7, 1.15)
                c = np.broadcast_to(glow, (len(u), 3)) * (0.75 + 0.35 * dark[m])
                for _ in range(int(one.integers(1, 6))):
                    u0, v0 = one.uniform(u.min(), u.max()), one.uniform(v.min(), v.max())
                    thing = (np.abs(u - u0) < one.uniform(0.08, 0.5)) & (
                        np.abs(v - v0) < one.uniform(0.08, 0.45)
                    )
                    c = np.where(thing[:, None], one.random(3) * 0.6, c)
            if one.random() < 0.4:  # curtains or a blind
                low, high = float(v.min()), float(v.max())
                c = np.where((v > high - (high - low) * one.uniform(0.2, 1))[:, None], 0.55, c)
        elif p.look == "leaf":
            c = np.broadcast_to(leaf_color[p.cls if p.cls == GARAGE else DOOR], (len(u), 3)).copy()
            c *= (1 - 0.25 * ((v / 0.55) % 1 < 0.06))[:, None]
        elif p.look == "groove":
            c = np.broadcast_to(leaf_color[GARAGE] * 0.7, (len(u), 3))
        elif p.look == "bar" or (p.cls in (WINDOW, DOOR, GARAGE) and p.look != "paint"):
            c = np.full((len(u), 3), frame)
        elif p.look == "lamp":
            c = np.full((len(u), 3), 0.13)
        elif p.look == "metal":
            c = np.broadcast_to(metal, (len(u), 3))
        elif p.look == "pale":
            c = _coat("lap", np.full(3, 0.8), u, v)
        elif p.look == "fence":
            c = np.broadcast_to(boards, (len(u), 3)) * (1 - 0.45 * ((u / 0.15) % 1 < 0.12))[:, None]
        elif p.look == "trim" or (p.cls == ROOF and underside):
            c = np.broadcast_to(trim, (len(u), 3))
        elif p.look == "flat":
            c = np.broadcast_to(np.array(p.face.color) / 255, (len(u), 3))
        elif p.look == "gloss":  # car paint mirrors some sky
            c = np.array(p.face.color) / 255 * 0.85 + reflected[m] * 0.22
        elif p.look == "paint":
            c = _coat(coat if p.cls == WALL else "smooth", np.array(p.face.color) / 255, u, v)
        else:
            c = _material(p.look, u, v)
        facing = max(0.0, float(n3 @ to_sun) * (-1 if underside else 1))
        sunlit = facing * ~shadow[m]
        shade = np.full(len(u), 0.9) if p.look == "glass" else 0.5 + 0.62 * sunlit
        if evening:
            shade = np.full(len(u), 1.05 if p.look == "glass" else 0.42)
        warm = np.array([1.04, 1.0, 0.93]) * sunlit[:, None] + (1 - sunlit[:, None])
        img[m] = c * shade[:, None] * warm * light
    if evening:
        img[land] *= 0.5
    img[land] *= np.where(shadow, 0.55, 0.62 + 0.45 * math.sin(e))[land][:, None] * light

    classes = np.zeros((h, w), np.uint8)
    classes[behind] = PLANT
    classes[land | far] = GROUND
    classes[index >= 0] = np.array([p.cls for p in parts], np.uint8)[index[index >= 0]]
    # Bushes along the foot of the house and a tree in front of a corner.
    count = int(rng.integers(0, 9))
    bushes = [
        (rng.uniform(0.1, 0.9) * w, ground + 4, rng.uniform(0.012, 0.045) * h) for _ in range(count)
    ]
    if rng.random() < 0.3:
        side_x = float(rng.choice([rng.uniform(-0.02, 0.12), rng.uniform(0.88, 1.02)])) * w
        bushes.append((side_x, ground - 0.2 * h, rng.uniform(0.08, 0.17) * h))
    if bushes:
        before = img.copy()
        green = _plants(rng, img, np.array(bushes), light)
        nearer = np.isin(classes, (FENCE, VEHICLE, PERSON, OBJECT))  # stands in front of them
        img[green & nearer] = before[green & nearer]
        classes[green & ~nearer] = PLANT

    if above and rng.random() < 0.8:  # trees around the house, seen from above
        n = int(rng.integers(4, 16))
        around = np.column_stack(
            (
                rng.uniform(0, 1, n) * w,
                rng.uniform(-0.05, 0.75, n) * h,
                rng.uniform(0.05, 0.16, n) * h,
            )
        )
        before = img.copy()
        green = _plants(rng, img, around, light) & (index < 0)
        img[~green] = before[~green]
        classes[green] = PLANT

    marks = _marks(parts, house.openings, eye, index, classes, big, (width, height))
    image = _camera_look(img, rng, (width, height))
    if rng.random() < 0.5:
        _caption(image, rng)
    return Picture(
        image,
        Image.fromarray(classes).resize((width, height), Image.Resampling.NEAREST),
        marks,
    )


def _marks(
    parts: list[_Part],
    openings: dict[int, Face],
    eye: _Eye,
    index: Array,
    classes: Array,
    big: float,
    size: tuple[int, int],
) -> list[Mark]:
    """The whole opening's box where enough of it can be seen."""
    owner = np.array([p.element if p.cls in (WINDOW, DOOR, GARAGE) else -1 for p in parts] + [-1])
    shown = np.bincount(
        owner[index][(index >= 0) & (classes != PLANT) & (owner[index] >= 0)].ravel(),
        minlength=len(parts),
    )
    kinds = {p.element: p.cls for p in parts if p.cls in (WINDOW, DOOR, GARAGE)}
    out = []
    for k, face in openings.items():
        x, y = eye.project(np.array(face.points))
        area = 0.5 * abs(float(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1))))
        if shown[k] < max(60, MIN_VISIBLE * area):
            continue
        box = [float(v) / big for v in (x.min(), y.min(), x.max(), y.max())]
        box = [min(max(v, 0.0), float(size[i % 2])) for i, v in enumerate(box)]
        out.append(Mark(CLASSES[kinds[k]], (box[0], box[1], box[2], box[3])))
    return out


WORDS = "FRONT REAR LEFT RIGHT SIDE VIEW TOP HOUSE ELEVATION NORTH SOUTH EAST WEST HOME PLAN 1 2 24"


def _caption(image: Image.Image, rng: np.random.Generator) -> None:
    """Words over the picture, as on sheets and adverts: letters are not windows."""
    text = " ".join(rng.choice(WORDS.split(), int(rng.integers(1, 4))))
    if rng.random() < 0.4:
        text = text.title()
    font = views._font(int(image.height * rng.uniform(0.035, 0.08)))
    draw = ImageDraw.Draw(image)
    room = image.width - draw.textlength(text, font=font)
    x = room * rng.uniform(0.1, 0.9)
    y = image.height * float(rng.choice([rng.uniform(0.86, 0.91), rng.uniform(0.02, 0.06)]))
    tone = (255, 255, 255) if rng.random() < 0.75 else (20, 20, 20)
    draw.text((x + 2, y + 2), text, font=font, fill=tuple(255 - c for c in tone))
    draw.text((x, y), text, font=font, fill=tone)


def _camera_look(img: Array, rng: np.random.Generator, size: tuple[int, int]) -> Image.Image:
    """What a camera adds: blur, exposure, colour cast and grain."""
    out = np.clip(img, 0, 1.2) ** rng.uniform(0.85, 1.2) * rng.normal(1, 0.03, 3)
    pic = Image.fromarray((np.clip(out, 0, 1) * 255).astype(np.uint8))
    pic = pic.filter(ImageFilter.GaussianBlur(float(rng.uniform(0.3, 1.1))))
    pic = pic.resize(size, Image.Resampling.LANCZOS)
    grain = np.asarray(pic).astype(float) + rng.normal(0, rng.uniform(0, 5), (size[1], size[0], 1))
    return Image.fromarray(np.clip(grain, 0, 255).astype(np.uint8))
