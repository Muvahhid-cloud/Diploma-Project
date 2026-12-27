"""What stands in front of a house and is never built: cars, people, bins, poles and front fences.

Simple solids in metres (Z up). They only have to look like the thing from the street, so that the
recognizer learns its name and does not take a car window for a house window."""

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from app.modules.plan_import.domain.views import Face

Array = NDArray[Any]


@dataclass(frozen=True)
class Thing:
    face: Face
    kind: str  # vehicle | person | object | fence
    look: str  # gloss | glass | flat | a material id


@dataclass(frozen=True)
class _Frame:
    """A place on the ground with its own axes: x forward, y to the left, z up."""

    at: Array
    ahead: Array
    side: Array

    def face(self, points: list[tuple[float, float, float]], color: Array) -> Face:
        world = [
            self.at + self.ahead * x + self.side * y + np.array([0, 0, z]) for x, y, z in points
        ]
        # The newell normal stands for any flat outline, also one that is not convex.
        n = np.zeros(3)
        for a, b in zip(world, [*world[1:], world[0]], strict=True):
            n += np.cross(a, b)
        n /= max(1e-9, float(np.linalg.norm(n)))
        rgb = tuple(int(v) for v in np.clip(color * 255, 0, 255))
        return Face(
            tuple((float(p[0]), float(p[1]), float(p[2])) for p in world),
            (float(n[0]), float(n[1]), float(n[2])),
            (rgb[0], rgb[1], rgb[2]),
            0,
            two_sided=True,
        )


def frame(at: Array, heading: float) -> _Frame:
    c, s = math.cos(heading), math.sin(heading)
    return _Frame(at, np.array([c, s, 0.0]), np.array([-s, c, 0.0]))


def _box(
    f: _Frame, x: tuple[float, float], y: tuple[float, float], z: tuple[float, float], color: Array
) -> list[Face]:
    (a, b), (c, d), (e, g) = x, y, z
    return [
        f.face([(a, c, e), (b, c, e), (b, c, g), (a, c, g)], color),
        f.face([(a, d, e), (b, d, e), (b, d, g), (a, d, g)], color),
        f.face([(a, c, e), (a, d, e), (a, d, g), (a, c, g)], color),
        f.face([(b, c, e), (b, d, e), (b, d, g), (b, c, g)], color),
        f.face([(a, c, g), (b, c, g), (b, d, g), (a, d, g)], color),
    ]


def _disc(f: _Frame, x: float, y: float, z: float, r: float, color: Array) -> Face:
    turn = np.linspace(0, 2 * math.pi, 18, endpoint=False)
    return f.face([(x + r * math.cos(t), y, z + r * math.sin(t)) for t in turn], color)


# length, width, height, bonnet end, cabin top front, cabin top rear, cabin foot rear (shares)
CARS = {
    "sedan": (4.6, 1.8, 1.45, 0.29, 0.43, 0.72, 0.88),
    "hatch": (4.0, 1.75, 1.5, 0.25, 0.4, 0.86, 0.98),
    "estate": (4.6, 1.8, 1.5, 0.28, 0.41, 0.9, 0.99),
    "suv": (4.6, 1.9, 1.75, 0.27, 0.38, 0.88, 0.98),
    "van": (5.0, 1.95, 2.05, 0.14, 0.27, 0.97, 1.0),
    "pickup": (5.3, 1.95, 1.85, 0.27, 0.37, 0.58, 0.62),
}
PAINT = (
    *((0.9, 0.9, 0.9), (0.72, 0.74, 0.76), (0.42, 0.44, 0.47), (0.08, 0.08, 0.09)),
    *((0.12, 0.18, 0.34), (0.55, 0.08, 0.08), (0.3, 0.5, 0.65), (0.25, 0.33, 0.25)),
    *((0.75, 0.62, 0.42), (0.85, 0.45, 0.1)),
)


def car(f: _Frame, rng: np.random.Generator) -> list[Thing]:
    long, wide, high, *shares = CARS[str(rng.choice(list(CARS)))]
    hood, front, rear, tail = (s * long for s in shares)
    belt, low, half = high * rng.uniform(0.56, 0.62), 0.28, wide / 2
    color = np.array(PAINT[int(rng.integers(len(PAINT)))]) * rng.uniform(0.85, 1.1)
    dark, light = np.full(3, 0.06), np.full(3, 0.85)
    r = 0.33 * high / 1.5
    nose = belt * rng.uniform(0.78, 0.9)
    out: list[Thing] = []

    def add(face: Face, look: str) -> None:
        out.append(Thing(face, "vehicle", look))

    outline = [(0.0, low), (long, low), (long, belt * 0.95), (tail, belt), (hood, belt)]
    outline += [(0.12, nose), (0.0, nose * 0.8)]
    for y in (-half, half):
        add(f.face([(x, y, z) for x, z in outline], color), "gloss")
    for (x0, z0), (x1, z1) in zip(outline[1:], [*outline[2:], outline[0]], strict=True):
        add(
            f.face([(x0, -half, z0), (x0, half, z0), (x1, half, z1), (x1, -half, z1)], color),
            "gloss",
        )
    # The cabin leans in towards the roof; every side is glass between painted pillars.
    top = half * 0.8
    foot = [(hood, belt), (tail, belt)]
    head = [(front, high), (rear, high)]
    for s in (-1, 1):
        a, b = foot
        c, d = head[1], head[0]
        side = [(a, half * 0.97), (b, half * 0.97), (c, top), (d, top)]
        add(f.face([(p[0], s * y, p[1]) for p, y in side], color), "gloss")
        mid = np.array([[p[0], y, p[1]] for p, y in side])
        inner = mid.mean(0) + (mid - mid.mean(0)) * np.array([0.86, 1.0, 0.78])
        inner[:, 1] = np.interp(inner[:, 2], (belt, high), (half * 0.97, top)) + 0.012
        cut = float(rng.uniform(0.45, 0.6))
        low_mid = inner[0] + (inner[1] - inner[0]) * cut
        high_mid = inner[3] + (inner[2] - inner[3]) * cut
        gap = np.array([0.05, 0, 0])
        panes = [
            [inner[0], low_mid - gap, high_mid - gap, inner[3]],
            [low_mid + gap, inner[1], inner[2], high_mid + gap],
        ]
        for pane in panes:
            add(f.face([(float(q[0]), s * float(q[1]), float(q[2])) for q in pane], dark), "glass")
    add(
        f.face(
            [(front, -top, high), (rear, -top, high), (rear, top, high), (front, top, high)], color
        ),
        "gloss",
    )
    for (x0, x1), lift in (((hood, front), -0.012), ((tail, rear), 0.012)):
        add(
            f.face(
                [
                    (x0, -half * 0.97, belt),
                    (x0, half * 0.97, belt),
                    (x1, top, high),
                    (x1, -top, high),
                ],
                color,
            ),
            "gloss",
        )
        xa, xb = x0 + (x1 - x0) * 0.1 + lift, x0 + (x1 - x0) * 0.88 + lift
        za, zb = belt + (high - belt) * 0.1, belt + (high - belt) * 0.88
        add(
            f.face(
                [
                    (xa, -half * 0.86, za),
                    (xa, half * 0.86, za),
                    (xb, top * 0.9, zb),
                    (xb, -top * 0.9, zb),
                ],
                dark,
            ),
            "glass",
        )
    for x in (long * 0.18, long * 0.81):
        for y in (-half - 0.01, half + 0.01):
            out_y = math.copysign(0.01, y)
            add(_disc(f, x, y, r + 0.02, r * 1.18, dark), "flat")
            add(_disc(f, x, y + out_y, r, r, np.full(3, 0.09)), "flat")
            add(_disc(f, x, y + 2 * out_y, r, r * 0.62, np.full(3, rng.uniform(0.35, 0.7))), "flat")
    for x, tint in ((-0.012, light), (long + 0.012, np.array([0.6, 0.05, 0.05]))):
        for y in (-half * 0.72, half * 0.72):
            z = nose * 0.72 if x < 0 else belt * 0.8
            add(
                f.face(
                    [
                        (x, y - 0.18, z),
                        (x, y + 0.18, z),
                        (x, y + 0.18, z + 0.13),
                        (x, y - 0.18, z + 0.13),
                    ],
                    tint,
                ),
                "flat",
            )
        add(
            f.face([(x, -0.26, 0.42), (x, 0.26, 0.42), (x, 0.26, 0.53), (x, -0.26, 0.53)], light),
            "flat",
        )
        add(
            f.face(
                [
                    (x, -half * 0.9, low),
                    (x, half * 0.9, low),
                    (x, half * 0.9, low + 0.1),
                    (x, -half * 0.9, low + 0.1),
                ],
                dark,
            ),
            "flat",
        )
    return out


def person(f: _Frame, rng: np.random.Generator) -> list[Thing]:
    """A flat figure facing the viewer: legs, body, arms and head."""
    tall = rng.uniform(1.1, 1.9)
    skin = np.array([0.85, 0.65, 0.52]) * rng.uniform(0.35, 1.1)
    shirt, legs, hair = rng.random(3), rng.random(3) * 0.5, rng.random(3) * 0.3
    k = tall / 1.75
    step, arm = rng.uniform(0.02, 0.2), rng.uniform(0.02, 0.25)

    def flat(points: list[tuple[float, float]], color: Array, near: float = 0.0) -> Thing:
        return Thing(f.face([(near, y * k, z * k) for y, z in points], color), "person", "flat")

    out = []
    for s in (-1, 1):
        a = s * step
        out.append(flat([(s * 0.02, 0.85), (s * 0.17, 0.85), (a + s * 0.12, 0.0), (a, 0.0)], legs))
        hand = s * (0.27 + arm)
        out.append(
            flat(
                [
                    (s * 0.18, 1.42),
                    (s * 0.26, 1.36),
                    (hand + s * 0.05, 0.85),
                    (hand - s * 0.04, 0.85),
                ],
                shirt * 0.85,
            )
        )
    out.append(
        flat(
            [(-0.17, 0.8), (0.17, 0.8), (0.23, 1.42), (0.07, 1.5), (-0.07, 1.5), (-0.23, 1.42)],
            shirt,
            0.01,
        )
    )
    turn = np.linspace(0, 2 * math.pi, 16, endpoint=False)
    for r, z, color, near in ((0.125, 1.64, hair, 0.015), (0.1, 1.6, skin, 0.02)):
        out.append(flat([(r * 0.85 * math.cos(t), z + r * math.sin(t)) for t in turn], color, near))
    return out


def thing(f: _Frame, rng: np.random.Generator) -> list[Thing]:
    """A bin, a post box, a street lamp, a bench or a sign."""
    kind = str(rng.choice(["bin", "bin", "lamp", "bench", "sign", "box"]))
    color = rng.random(3) * rng.uniform(0.2, 0.9)
    grey = np.full(3, rng.uniform(0.1, 0.6))
    faces: list[Face] = []
    if kind == "bin":
        for n in range(int(rng.integers(1, 4))):
            faces += _box(f, (0, 0.65), (n * 0.7, n * 0.7 + 0.58), (0.05, 1.05), color * 0.8)
            faces += _box(
                f, (-0.04, 0.7), (n * 0.7 - 0.02, n * 0.7 + 0.6), (1.05, 1.12), color * 0.5
            )
    elif kind == "lamp":
        high = rng.uniform(3, 7)
        faces += _box(f, (-0.05, 0.05), (-0.05, 0.05), (0, high), grey)
        faces += _box(f, (-0.2, 0.2), (-0.2, 0.2), (high, high + 0.3), np.full(3, 0.75))
    elif kind == "bench":
        faces += _box(f, (0, 0.45), (0, 1.6), (0.38, 0.45), color)
        faces += _box(f, (0.42, 0.48), (0, 1.6), (0.55, 0.9), color)
        for y in (0.1, 1.45):
            faces += _box(f, (0, 0.45), (y, y + 0.06), (0, 0.38), grey)
    elif kind == "sign":
        faces += _box(f, (-0.03, 0.03), (-0.03, 0.03), (0, 2.2), grey)
        faces.append(
            f.face(
                [(-0.05, -0.35, 1.7), (-0.05, 0.35, 1.7), (-0.05, 0.35, 2.4), (-0.05, -0.35, 2.4)],
                color,
            )
        )
    else:
        faces += _box(f, (0, 0.3), (0, 0.45), (0.9, 1.3), color)
        faces += _box(f, (0.1, 0.2), (0.18, 0.28), (0, 0.9), grey)
    return [Thing(face, "object", "flat") for face in faces]


def front_fence(f: _Frame, rng: np.random.Generator) -> list[Thing]:
    """Along the street, y to both sides, with a gap for the drive: pickets, bars or a low wall."""
    kind = str(rng.choice(["pickets", "bars", "wall"]))
    high, gap = float(rng.uniform(0.7, 1.4)), float(rng.uniform(1.5, 5))
    shift = float(rng.uniform(-5, 5))
    color = np.full(3, 0.88) if rng.random() < 0.5 else np.array([0.45, 0.32, 0.22])
    if kind == "bars":
        color = np.full(3, 0.08)
    stone = str(rng.choice(["brick", "stone", "white_plaster"]))
    out: list[Thing] = []

    def add(faces: list[Face], look: str = "flat") -> None:
        out.extend(Thing(face, "fence", look) for face in faces)

    for s in (-1, 1):
        start, end = shift + s * gap / 2, shift + s * 22
        lo, hi = sorted((start, end))
        if kind == "wall":
            add(_box(f, (0, 0.25), (lo, hi), (0, high * 0.7), np.ones(3)), stone)
            continue
        for z in (0.2, high - 0.15):
            add(
                [
                    f.face(
                        [(0.02, lo, z), (0.02, hi, z), (0.02, hi, z + 0.07), (0.02, lo, z + 0.07)],
                        color * 0.9,
                    )
                ]
            )
        slat, step = (0.08, 0.15) if kind == "pickets" else (0.02, 0.13)
        for y in np.arange(lo, hi, step):
            y = float(y)
            add(
                [
                    f.face(
                        [(0, y, 0.05), (0, y + slat, 0.05), (0, y + slat, high), (0, y, high)],
                        color,
                    )
                ]
            )
        for y in np.arange(lo, hi + 0.1, 2.5):
            add(_box(f, (-0.03, 0.08), (float(y), float(y) + 0.11), (0, high + 0.08), color * 0.8))
    return out


def street(lo: Array, hi: Array, back: Array, room: float, rng: np.random.Generator) -> list[Thing]:
    """Things between the house and the camera; `room` is that distance in metres."""
    across = np.array([-back[1], back[0], 0.0])
    middle = (lo + hi) / 2
    size = float(np.hypot(*(hi - lo)[:2]))
    near = middle + back * size * 0.5
    near[2] = lo[2]
    view = math.atan2(-back[1], -back[0])
    out: list[Thing] = []
    if rng.random() < 0.3:
        out += front_fence(frame(near + back * room * rng.uniform(0.05, 0.35), view), rng)
    if rng.random() < 0.55:
        for _ in range(int(rng.integers(1, 4))):
            heading = view + float(rng.choice([0, 1, 2, 3])) * math.pi / 2 + rng.normal(0, 0.2)
            spot = near + back * room * rng.uniform(0, 0.5) + across * rng.uniform(-0.8, 0.8) * size
            out += car(frame(spot, heading), rng)
    if rng.random() < 0.3:
        for _ in range(int(rng.integers(1, 4))):
            spot = near + back * room * rng.uniform(0, 0.5) + across * rng.uniform(-0.6, 0.6) * size
            out += person(frame(spot, view), rng)
    if rng.random() < 0.5:
        for _ in range(int(rng.integers(1, 4))):
            spot = near + back * room * rng.uniform(0, 0.4) + across * rng.uniform(-0.8, 0.8) * size
            out += thing(frame(spot, view + float(rng.integers(4)) * math.pi / 2), rng)
    return out
