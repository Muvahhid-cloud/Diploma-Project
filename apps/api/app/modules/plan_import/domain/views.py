"""Six-view sheet of a BuildingModel (S5, docs/plan-import.md §6.13).

The AI compares BuildAI's house with the user's picture, which is a 3 x 2 sheet of FRONT /
REAR / LEFT / RIGHT / TOP (AERIAL) / PERSPECTIVE views. This module draws the same sheet from
the model, server side, so both pictures can be put side by side.

Pure and deterministic: the model's exterior (exterior walls with their finishes, plinths and
openings, slabs and canopies, roofs with their gable / shed end walls, parapets, columns,
chimneys, railings) becomes a list of flat-coloured 3D faces in absolute model coordinates
(Z-up, metres), and every view rasterises them with a depth buffer (orthographic projection),
shading each face by a fixed light and outlining where two parts meet. The four elevations
share one metres-to-pixels scale so their proportions compare. Furniture, rooms, stairs and
interior walls are not drawn (they are inside). Nothing here reads files or the clock.

Model conventions (building/facades.py): the street is on the south (-y). FRONT looks north
(screen x = +x), REAR looks south (-x), LEFT stands west looking east (-y), RIGHT stands east
looking west (+y); TOP looks down with north up; PERSPECTIVE is an axonometric from the
front-left corner, above eye level.
"""

import io
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

from app.modules.building.elements import (
    Chimney,
    Column,
    Door,
    Railing,
    Roof,
    Slab,
    Wall,
    Window,
)
from app.modules.building.enums import (
    DoorKind,
    RailingKind,
    RelationshipKind,
    RoofType,
    WallKind,
)
from app.modules.building.geometry import (
    railing_line,
    signed_area,
    to_absolute,
    wall_frame,
)
from app.modules.building.model import BuildingModel

Vec = tuple[float, float, float]
RGB = tuple[int, int, int]

GREY = "#9a9a9a"  # unknown material ids
GLASS = "#3a4a5a"  # window panes
RAIL_GLASS = "#a9c6d4"
ROOF_TRIM = "roof_trim"  # library material of fascias and verges (web roof builder)
SKY: RGB = (196, 224, 243)
GROUND: RGB = (124, 168, 92)
LAWN: RGB = (128, 164, 98)  # the aerial view's background
LABEL_FILL: RGB = (255, 255, 255)
LABEL_STROKE: RGB = (28, 38, 48)
GUTTER: RGB = (255, 255, 255)

LIGHT: Vec = (-0.45, -0.65, 0.6)  # towards the light: front-left, high
AMBIENT = 0.74
EDGE_DARKEN = 0.72

FRAME_WIDTH = 0.06  # m, window frame visible around the glass
MULLION_WIDTH = 0.05
# Openings are drawn on the facade, a little proud of it so the depth buffer keeps them in front.
PROUD_FRAME, PROUD_GLASS, PROUD_BAR = 0.02, 0.03, 0.04
PLINTH_PROUD = 0.015

GROUND_LINE = 0.80  # fraction of the panel height where z = 0 lies in the elevations
TOP_MARGIN = 0.07
SIDE_MARGIN = 0.06
LABEL_SPACE = 0.17  # bottom fraction kept free for the label in the top / perspective panels
PERSPECTIVE_AZIMUTH = math.radians(35.0)  # from the front toward the left
PERSPECTIVE_ELEVATION = math.radians(25.0)
GROUND_PAD = 3.0  # m of ground drawn around the house in the perspective


@dataclass(frozen=True)
class Face:
    """A planar polygon in absolute model coordinates, its outward normal and flat colour.
    `group` decides the outlines: neighbouring pixels of different groups get an edge."""

    points: tuple[Vec, ...]
    normal: Vec
    color: RGB
    group: int
    two_sided: bool = False
    shaded: bool = True


@dataclass(frozen=True)
class Camera:
    toward: Vec  # unit vector from the house toward the viewer
    right: Vec
    up: Vec


# --- small vector helpers ---------------------------------------------------------------------


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(a: Vec) -> Vec:
    n = math.sqrt(_dot(a, a))
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-12 else (0.0, 0.0, 1.0)


def _rgb(hex_color: str) -> RGB:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        h = GREY.lstrip("#")
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return _rgb(GREY)


def _scaled(c: RGB, f: float) -> RGB:
    return (
        max(0, min(255, round(c[0] * f))),
        max(0, min(255, round(c[1] * f))),
        max(0, min(255, round(c[2] * f))),
    )


def _camera(toward: Vec) -> Camera:
    t = _unit(toward)
    if abs(t[0]) < 1e-9 and abs(t[1]) < 1e-9:  # straight down: north up on the screen
        right: Vec = (1.0, 0.0, 0.0)
    else:
        right = _unit((-t[1], t[0], 0.0))
    return Camera(toward=t, right=right, up=_cross(t, right))


ELEVATIONS: tuple[tuple[str, Camera], ...] = (
    ("FRONT VIEW", _camera((0.0, -1.0, 0.0))),
    ("REAR VIEW", _camera((0.0, 1.0, 0.0))),
    ("LEFT VIEW", _camera((-1.0, 0.0, 0.0))),
    ("RIGHT VIEW", _camera((1.0, 0.0, 0.0))),
)
TOP = ("TOP VIEW (AERIAL)", _camera((0.0, 0.0, 1.0)))
PERSPECTIVE = (
    "PERSPECTIVE VIEW",
    _camera(
        (
            -math.sin(PERSPECTIVE_AZIMUTH) * math.cos(PERSPECTIVE_ELEVATION),
            -math.cos(PERSPECTIVE_AZIMUTH) * math.cos(PERSPECTIVE_ELEVATION),
            math.sin(PERSPECTIVE_ELEVATION),
        )
    ),
)


# --- the model's exterior as faces ------------------------------------------------------------


class _Builder:
    def __init__(self, model: BuildingModel, colors: Mapping[str, str]) -> None:
        self.model = model
        self.colors = colors
        self.faces: list[Face] = []
        self.group = 0
        self.elevation = {lv.id: lv.elevation for lv in model.levels}
        self.walls = {el.id: el for el in model.elements if isinstance(el, Wall)}

    def color(self, material_id: str | None, override: str | None = None) -> RGB:
        if override:
            return _rgb(override)
        if material_id is None:
            return _rgb(GREY)
        return _rgb(self.colors.get(material_id, GREY))

    def next_group(self) -> int:
        self.group += 1
        return self.group

    def add(
        self,
        points: Sequence[Vec],
        hint: Vec,
        color: RGB,
        group: int | None = None,
        *,
        two_sided: bool = False,
        shaded: bool = True,
    ) -> None:
        """A face; its normal is the polygon's (Newell), turned to agree with `hint`."""
        if len(points) < 3:
            return
        nx = ny = nz = 0.0
        n = len(points)
        for i in range(n):
            a, b = points[i], points[(i + 1) % n]
            nx += (a[1] - b[1]) * (a[2] + b[2])
            ny += (a[2] - b[2]) * (a[0] + b[0])
            nz += (a[0] - b[0]) * (a[1] + b[1])
        if nx * nx + ny * ny + nz * nz < 1e-12:
            return  # degenerate
        normal = _unit((nx, ny, nz))
        if _dot(normal, hint) < 0:
            normal = (-normal[0], -normal[1], -normal[2])
        self.faces.append(
            Face(
                points=tuple(points),
                normal=normal,
                color=color,
                group=self.next_group() if group is None else group,
                two_sided=two_sided,
                shaded=shaded,
            )
        )

    def level_z(self, level_id: uuid.UUID | None) -> float:
        return self.elevation.get(level_id, 0.0) if level_id is not None else 0.0

    # -- walls and openings --

    def wall_outer(self, w: Wall) -> RGB:
        p = w.properties
        return self.color(p.finish_right_id or w.material_id, p.finish_right_color)

    def wall(self, w: Wall) -> None:
        f = wall_frame(w)
        z0 = self.level_z(w.level_id) + w.position.z
        z1 = z0 + w.dimensions.height
        p = w.properties
        outer = self.wall_outer(w)
        inner = self.color(p.finish_left_id or w.material_id, p.finish_left_color)
        a, b = f.at(0, f.v0), f.at(f.length, f.v0)
        c, d = f.at(f.length, f.v1), f.at(0, f.v1)
        out: Vec = (f.uy, -f.ux, 0.0)
        along: Vec = (f.ux, f.uy, 0.0)

        def quad(
            p0: tuple[float, float], p1: tuple[float, float], lo: float, hi: float
        ) -> list[Vec]:
            return [(p0[0], p0[1], lo), (p1[0], p1[1], lo), (p1[0], p1[1], hi), (p0[0], p0[1], hi)]

        self.add(quad(a, b, z0, z1), out, outer)
        self.add(quad(c, d, z0, z1), (-out[0], -out[1], 0.0), inner)
        self.add(quad(d, a, z0, z1), (-along[0], -along[1], 0.0), outer)
        self.add(quad(b, c, z0, z1), along, outer)
        self.add([(*a, z1), (*b, z1), (*c, z1), (*d, z1)], (0.0, 0.0, 1.0), outer)
        if p.plinth_height is not None:
            pa, pb = f.at(0, f.v0 - PLINTH_PROUD), f.at(f.length, f.v0 - PLINTH_PROUD)
            self.add(quad(pa, pb, z0, z0 + p.plinth_height), out, self.color(p.plinth_material_id))

    def _on_facade(
        self, w: Wall, u0: float, u1: float, zlo: float, zhi: float, proud: float
    ) -> list[Vec]:
        f = wall_frame(w)
        a, b = f.at(u0, f.v0 - proud), f.at(u1, f.v0 - proud)
        return [(a[0], a[1], zlo), (b[0], b[1], zlo), (b[0], b[1], zhi), (a[0], a[1], zhi)]

    def host(self, el: Door | Window) -> Wall | None:
        for r in el.relationships:
            if r.kind == RelationshipKind.HOSTED_BY:
                w = self.walls.get(r.target_id)
                if w is not None and w.properties.wall_kind == WallKind.EXTERIOR:
                    return w
        return None

    def window(self, win: Window) -> None:
        w = self.host(win)
        if w is None:
            return
        f = wall_frame(w)
        out: Vec = (f.uy, -f.ux, 0.0)
        base = self.level_z(w.level_id) + w.position.z + win.position.z
        u0, width, height = win.position.x, win.dimensions.width, win.dimensions.height
        g = self.next_group()
        frame = self.color(win.properties.frame_material_id or "window_frame")
        self.add(
            self._on_facade(w, u0, u0 + width, base, base + height, PROUD_FRAME), out, frame, g
        )
        fw = min(FRAME_WIDTH, width / 4, height / 4)
        glass = self._on_facade(
            w, u0 + fw, u0 + width - fw, base + fw, base + height - fw, PROUD_GLASS
        )
        self.add(glass, out, _rgb(GLASS), g)
        panes = win.properties.mullions + 1
        for i in range(1, panes):
            u = u0 + width * i / panes
            bar = self._on_facade(
                w, u - MULLION_WIDTH / 2, u + MULLION_WIDTH / 2, base, base + height, PROUD_BAR
            )
            self.add(bar, out, frame, g)

    def door(self, door: Door) -> None:
        w = self.host(door)
        if w is None:
            return
        f = wall_frame(w)
        out: Vec = (f.uy, -f.ux, 0.0)
        base = self.level_z(w.level_id) + w.position.z + door.position.z
        u0, width, height = door.position.x, door.dimensions.width, door.dimensions.height
        g = self.next_group()
        leaf = self.color(door.material_id)
        frame = self.color(door.properties.frame_material_id or "window_frame")
        self.add(
            self._on_facade(w, u0, u0 + width, base, base + height, PROUD_FRAME), out, frame, g
        )
        fw = min(FRAME_WIDTH, width / 4, height / 4)
        self.add(
            self._on_facade(w, u0 + fw, u0 + width - fw, base, base + height - fw, PROUD_GLASS),
            out,
            leaf,
            g,
        )
        if door.properties.door_kind == DoorKind.GARAGE:  # sectional panels
            groove = _scaled(leaf, 0.7)
            for i in range(1, 5):
                z = base + (height - fw) * i / 5
                self.add(
                    self._on_facade(w, u0 + fw, u0 + width - fw, z - 0.02, z + 0.02, PROUD_BAR),
                    out,
                    groove,
                    g,
                )

    # -- slabs --

    def prism(
        self,
        outline: Sequence[tuple[float, float]],
        top: float,
        bottom: float,
        top_color: RGB,
        side_color: RGB,
    ) -> None:
        pts = list(outline)
        if signed_area(pts) < 0:
            pts.reverse()
        self.add([(x, y, top) for x, y in pts], (0.0, 0.0, 1.0), top_color)
        n = len(pts)
        for i in range(n):
            (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % n]
            if math.hypot(x1 - x0, y1 - y0) < 1e-6:
                continue
            self.add(
                [(x0, y0, bottom), (x1, y1, bottom), (x1, y1, top), (x0, y0, top)],
                (y1 - y0, -(x1 - x0), 0.0),
                side_color,
            )

    def slab(self, s: Slab) -> None:
        pts = to_absolute(s.properties.outline, s.position, s.rotation)
        top = self.level_z(s.level_id) + s.position.z
        c = self.color(s.material_id)
        self.prism(pts, top, top - s.dimensions.thickness, c, c)

    # -- roofs --

    def enclosure(self, roof: Roof) -> tuple[RGB, float] | None:
        """Colour and thickness of the end walls a roof implies (gable triangles, shed ends,
        parapets): the first supporting exterior wall by id, or the gable cladding."""
        walls = sorted(
            (
                w
                for w in self.walls.values()
                if w.properties.wall_kind == WallKind.EXTERIOR
                and any(
                    r.kind == RelationshipKind.SUPPORTS and r.target_id == roof.id
                    for r in w.relationships
                )
            ),
            key=lambda w: str(w.id),
        )
        gable = roof.properties.gable_material_id
        if walls:
            color = self.color(gable) if gable else self.wall_outer(walls[0])
            return color, walls[0].dimensions.thickness
        if gable:
            return self.color(gable), 0.06
        return None

    def roof(self, roof: Roof) -> None:
        p = roof.properties
        pts = to_absolute(p.outline, roof.position, roof.rotation)
        z_eaves = self.level_z(roof.level_id) + roof.position.z
        t = roof.dimensions.thickness
        cover = self.color(roof.material_id)
        trim = self.color(ROOF_TRIM)
        enclosure = self.enclosure(roof)
        if p.roof_type == RoofType.FLAT:
            fascia = self.color(p.fascia_material_id or ROOF_TRIM)
            self.prism(pts, z_eaves, z_eaves - t, cover, fascia)
            if p.parapet_height > 0:
                self.parapet(pts, z_eaves, p.parapet_height, enclosure, trim)
            return
        x0, x1 = min(q[0] for q in pts), max(q[0] for q in pts)
        y0, y1 = min(q[1] for q in pts), max(q[1] for q in pts)
        slope = math.tan(math.radians(p.pitch_deg))
        if p.roof_type == RoofType.SHED:
            self.shed(roof, (x0, y0, x1, y1), z_eaves, t, slope, cover, trim, enclosure)
        else:
            self.pitched(roof, (x0, y0, x1, y1), z_eaves, t, slope, cover, trim, enclosure)

    def parapet(
        self,
        pts: list[tuple[float, float]],
        z: float,
        height: float,
        enclosure: tuple[RGB, float] | None,
        trim: RGB,
    ) -> None:
        if signed_area(pts) < 0:
            pts = list(reversed(pts))
        color, thick = enclosure if enclosure else (trim, 0.2)
        n = len(pts)
        for i in range(n):
            (ax, ay), (bx, by) = pts[i], pts[(i + 1) % n]
            length = math.hypot(bx - ax, by - ay)
            if length < 1e-6:
                continue
            ix, iy = -(by - ay) / length * thick, (bx - ax) / length * thick  # inward (CCW)
            ring = [(ax, ay), (bx, by), (bx + ix, by + iy), (ax + ix, ay + iy)]
            self.prism(ring, z + height, z, color, color)

    def pitched(
        self,
        roof: Roof,
        box: tuple[float, float, float, float],
        z_eaves: float,
        t: float,
        slope: float,
        cover: RGB,
        trim: RGB,
        enclosure: tuple[RGB, float] | None,
    ) -> None:
        """Gable or hip (web `pitchedRoof`): built with the ridge along local x over L x D."""
        p = roof.properties
        x0, y0, x1, y1 = box
        along_x = p.ridge_axis == "x"
        if along_x:
            length, depth = x1 - x0, y1 - y0
            place = _frame((x0, y0), (1.0, 0.0), (0.0, 1.0), z_eaves)
        else:  # local x = +y (the south end at 0), local y = -x
            length, depth = y1 - y0, x1 - x0
            place = _frame((x1, y0), (0.0, 1.0), (-1.0, 0.0), z_eaves)
        pt, dr = place
        h = depth / 2 * slope
        hip = p.roof_type == RoofType.HIP
        end = p.gable_end if hip else None
        cut: str | None = None
        if end is not None:
            cut = "start" if end in ("W", "S") else "end"
        inset = min(depth / 2, length / 2 if cut is None else length) if hip else 0.0
        r0 = (0.0 if cut == "start" else inset, depth / 2, h)
        r1 = (length if cut == "end" else length - inset, depth / 2, h)
        c = [(0.0, 0.0, 0.0), (length, 0.0, 0.0), (length, depth, 0.0), (0.0, depth, 0.0)]
        faces: list[tuple[list[Vec], Vec]] = [
            ([c[0], c[1], r1, r0], (0.0, -1.0, 1.0)),
            ([c[2], c[3], r0, r1], (0.0, 1.0, 1.0)),
        ]
        if hip and cut != "end":
            faces.append(([c[1], c[2], r1], (1.0, 0.0, 1.0)))
        if hip and cut != "start":
            faces.append(([c[3], c[0], r0], (-1.0, 0.0, 1.0)))
        for poly, hint in faces:
            self.add([pt(v) for v in poly], dr(hint), cover)
        if cut == "end":
            self.add([pt(v) for v in (c[1], c[2], r1)], dr((1.0, 0.0, 0.0)), trim)
        if cut == "start":
            self.add([pt(v) for v in (c[3], c[0], r0)], dr((-1.0, 0.0, 0.0)), trim)
        # Fascia (eaves) and verge bands along the free boundary of the top surface.
        edges: list[tuple[Vec, Vec, Vec]] = [
            (c[0], c[1], (0.0, -1.0, 0.0)),
            (c[2], c[3], (0.0, 1.0, 0.0)),
        ]
        if not hip or cut == "end":
            edges += [(c[1], r1, (1.0, 0.0, 0.0)), (r1, c[2], (1.0, 0.0, 0.0))]
        else:
            edges.append((c[1], c[2], (1.0, 0.0, 0.0)))
        if not hip or cut == "start":
            edges += [(c[3], r0, (-1.0, 0.0, 0.0)), (r0, c[0], (-1.0, 0.0, 0.0))]
        else:
            edges.append((c[3], c[0], (-1.0, 0.0, 0.0)))
        for a, b, hint in edges:
            band = [a, b, (b[0], b[1], b[2] - t), (a[0], a[1], a[2] - t)]
            self.add([pt(v) for v in band], dr(hint), trim)
        if not hip and enclosure is not None:  # gable-end infill (web `gableEnds`)
            o = min(roof.dimensions.overhang, depth / 2 - 0.01, length / 2 - 0.01)
            z_base, apex = o * slope - t, h - t
            if apex - z_base >= 0.05:
                for x, sign in ((o, -1.0), (length - o, 1.0)):
                    tri = [(x, o, z_base), (x, depth - o, z_base), (x, depth / 2, apex)]
                    self.add([pt(v) for v in tri], dr((sign, 0.0, 0.0)), enclosure[0])

    def shed(
        self,
        roof: Roof,
        box: tuple[float, float, float, float],
        z_eaves: float,
        t: float,
        slope: float,
        cover: RGB,
        trim: RGB,
        enclosure: tuple[RGB, float] | None,
    ) -> None:
        """One plane rising from the low eaves (local y = 0) to the high side (web `shedFrame`,
        `shedRoof`, `shedEnds`)."""
        x0, y0, x1, y1 = box
        high = roof.properties.high_side or "N"
        if high == "N":
            place, length, depth = (
                _frame((x0, y0), (1.0, 0.0), (0.0, 1.0), z_eaves),
                x1 - x0,
                y1 - y0,
            )
        elif high == "S":
            place, length, depth = (
                _frame((x1, y1), (-1.0, 0.0), (0.0, -1.0), z_eaves),
                x1 - x0,
                y1 - y0,
            )
        elif high == "W":
            place, length, depth = (
                _frame((x1, y0), (0.0, 1.0), (-1.0, 0.0), z_eaves),
                y1 - y0,
                x1 - x0,
            )
        else:  # E
            place, length, depth = (
                _frame((x0, y1), (0.0, -1.0), (1.0, 0.0), z_eaves),
                y1 - y0,
                x1 - x0,
            )
        pt, dr = place
        top = depth * slope
        c = [(0.0, 0.0, 0.0), (length, 0.0, 0.0), (length, depth, top), (0.0, depth, top)]
        self.add([pt(v) for v in c], dr((0.0, -slope, 1.0)), cover)
        for a, b, hint in (
            (c[0], c[1], (0.0, -1.0, 0.0)),
            (c[2], c[3], (0.0, 1.0, 0.0)),
            (c[1], c[2], (1.0, 0.0, 0.0)),
            (c[3], c[0], (-1.0, 0.0, 0.0)),
        ):
            band = [a, b, (b[0], b[1], b[2] - t), (a[0], a[1], a[2] - t)]
            self.add([pt(v) for v in band], dr(hint), trim)
        if enclosure is None:
            return
        o = min(roof.dimensions.overhang, depth / 2 - 0.01, length / 2 - 0.01)
        z_base, z_high = o * slope - t, (depth - o) * slope - t
        if z_high - z_base < 0.05:
            return
        color = enclosure[0]
        for x, sign in ((o, -1.0), (length - o, 1.0)):
            tri = [(x, o, z_base), (x, depth - o, z_base), (x, depth - o, z_high)]
            self.add([pt(v) for v in tri], dr((sign, 0.0, 0.0)), color)
        y = depth - o
        band = [(o, y, z_base), (length - o, y, z_base), (length - o, y, z_high), (o, y, z_high)]
        self.add([pt(v) for v in band], dr((0.0, 1.0, 0.0)), color)

    # -- posts, chimneys, railings --

    def box(
        self,
        centre: tuple[float, float],
        angle: float,
        width: float,
        depth: float,
        z0: float,
        z1: float,
        color: RGB,
    ) -> None:
        c, s = math.cos(angle), math.sin(angle)
        corners = [
            (centre[0] + dx * c - dy * s, centre[1] + dx * s + dy * c)
            for dx, dy in (
                (-width / 2, -depth / 2),
                (width / 2, -depth / 2),
                (width / 2, depth / 2),
                (-width / 2, depth / 2),
            )
        ]
        self.prism(corners, z1, z0, color, color)

    def column(self, col: Column) -> None:
        z0 = self.level_z(col.level_id) + col.position.z
        self.box(
            (col.position.x, col.position.y),
            col.rotation.z,
            col.dimensions.width,
            col.dimensions.depth,
            z0,
            z0 + col.dimensions.height,
            self.color(col.material_id),
        )

    def chimney(self, ch: Chimney) -> None:
        z0 = self.level_z(ch.level_id) + ch.position.z
        self.box(
            (ch.position.x, ch.position.y),
            ch.rotation.z,
            ch.dimensions.width,
            ch.dimensions.depth,
            z0,
            z0 + ch.dimensions.height,
            self.color(ch.material_id, ch.properties.finish_color),
        )

    def railing(self, r: Railing) -> None:
        (ax, ay), (bx, by) = railing_line(r)
        z0 = self.level_z(r.level_id) + r.position.z
        rise, h = r.properties.rise, r.dimensions.height
        length = math.hypot(bx - ax, by - ay)
        if length < 1e-6:
            return
        normal: Vec = ((by - ay) / length, -(bx - ax) / length, 0.0)
        g = self.next_group()

        def strip(t0: float, t1: float, lo: float, hi: float) -> list[Vec]:
            p0 = (ax + (bx - ax) * t0, ay + (by - ay) * t0, z0 + rise * t0)
            p1 = (ax + (bx - ax) * t1, ay + (by - ay) * t1, z0 + rise * t1)
            return [
                (p0[0], p0[1], p0[2] + lo),
                (p1[0], p1[1], p1[2] + lo),
                (p1[0], p1[1], p1[2] + hi),
                (p0[0], p0[1], p0[2] + hi),
            ]

        if r.properties.railing_kind == RailingKind.GLASS:
            self.add(strip(0.0, 1.0, 0.0, h), normal, _rgb(RAIL_GLASS), g, two_sided=True)
            return
        color = self.color(r.material_id or "metal_black")
        self.add(strip(0.0, 1.0, h - 0.05, h), normal, color, g, two_sided=True)
        posts = max(1, math.ceil(length / r.properties.post_spacing))
        half = 0.02 / length
        for i in range(posts + 1):
            tt = i / posts
            self.add(
                strip(max(0.0, tt - half), min(1.0, tt + half), 0.0, h),
                normal,
                color,
                g,
                two_sided=True,
            )

    def build(self) -> list[Face]:
        for el in self.model.elements:
            if isinstance(el, Wall):
                if el.properties.wall_kind == WallKind.EXTERIOR:
                    self.wall(el)
            elif isinstance(el, Window):
                self.window(el)
            elif isinstance(el, Door):
                self.door(el)
            elif isinstance(el, Slab):
                self.slab(el)
            elif isinstance(el, Roof):
                self.roof(el)
            elif isinstance(el, Column):
                self.column(el)
            elif isinstance(el, Chimney):
                self.chimney(el)
            elif isinstance(el, Railing):
                self.railing(el)
        return self.faces


def _frame(
    origin: tuple[float, float], ex: tuple[float, float], ey: tuple[float, float], z: float
) -> tuple[Callable[[Vec], Vec], Callable[[Vec], Vec]]:
    """Local (u, v, w) -> absolute point, and local direction -> absolute direction."""

    def point(v: Vec) -> Vec:
        return (
            origin[0] + v[0] * ex[0] + v[1] * ey[0],
            origin[1] + v[0] * ex[1] + v[1] * ey[1],
            z + v[2],
        )

    def direction(v: Vec) -> Vec:
        return (v[0] * ex[0] + v[1] * ey[0], v[0] * ex[1] + v[1] * ey[1], v[2])

    return point, direction


def model_faces(model: BuildingModel, colors: Mapping[str, str]) -> list[Face]:
    """The model's exterior as flat-coloured faces in absolute model coordinates."""
    return _Builder(model, colors).build()


# --- rasterising ------------------------------------------------------------------------------


@dataclass
class _Panel:
    width: int
    height: int
    scale: float  # pixels per metre
    cx: float  # pixel position of screen origin
    cy: float
    background: list[RGB]  # per row

    def __post_init__(self) -> None:
        n = self.width * self.height
        self.depth = [math.inf] * n
        self.face = [-1] * n


def _shade(face: Face, cam: Camera) -> RGB:
    if not face.shaded:
        return face.color
    n = face.normal
    if face.two_sided and _dot(n, cam.toward) < 0:
        n = (-n[0], -n[1], -n[2])
    lit = max(0.0, _dot(n, _unit(LIGHT)))
    return _scaled(face.color, AMBIENT + (1 - AMBIENT) * lit)


def _project(cam: Camera, p: Vec) -> tuple[float, float, float]:
    """Screen x, screen y (up), depth (larger = farther) in metres."""
    return _dot(p, cam.right), _dot(p, cam.up), -_dot(p, cam.toward)


def _raster(panel: _Panel, cam: Camera, faces: Sequence[Face], first_index: int = 0) -> None:
    w, hgt, s = panel.width, panel.height, panel.scale
    depth_buf, face_buf = panel.depth, panel.face
    for k, face in enumerate(faces):
        facing = _dot(face.normal, cam.toward)
        if face.two_sided:
            facing = abs(facing)
        if facing < 1e-6:
            continue  # turned away or edge-on
        proj = [_project(cam, p) for p in face.points]
        px = [panel.cx + q[0] * s for q in proj]
        py = [panel.cy - q[1] * s for q in proj]
        # Depth is linear over the (planar) face in screen space.
        nc = (
            _dot(face.normal, cam.right),
            _dot(face.normal, cam.up),
            -_dot(face.normal, cam.toward),
        )
        d0, x0, y0 = proj[0][2], proj[0][0], proj[0][1]
        # depth = d0 - (ncx (sx - x0) + ncy (sy - y0)) / ncz; sx = (px - cx)/s, sy = (cy - py)/s
        ddx = -nc[0] / nc[2] / s
        ddy = nc[1] / nc[2] / s
        dc = d0 - (nc[0] * (-panel.cx / s - x0) + nc[1] * (panel.cy / s - y0)) / nc[2]
        ymin = max(0, math.ceil(min(py) - 0.5))
        ymax = min(hgt - 1, math.floor(max(py) - 0.5))
        n = len(px)
        idx_face = first_index + k
        for j in range(ymin, ymax + 1):
            yc = j + 0.5
            xs: list[float] = []
            for i in range(n):
                ya, yb = py[i], py[(i + 1) % n]
                if (ya <= yc < yb) or (yb <= yc < ya):
                    xa, xb = px[i], px[(i + 1) % n]
                    xs.append(xa + (yc - ya) * (xb - xa) / (yb - ya))
            if len(xs) < 2:
                continue
            xs.sort()
            row = j * w
            drow = dc + ddy * yc
            for a in range(0, len(xs) - 1, 2):
                i0 = max(0, math.ceil(xs[a] - 0.5))
                i1 = min(w - 1, math.ceil(xs[a + 1] - 0.5) - 1)
                for i in range(i0, i1 + 1):
                    d = drow + ddx * (i + 0.5)
                    if d < depth_buf[row + i]:
                        depth_buf[row + i] = d
                        face_buf[row + i] = idx_face


def _compose(
    panel: _Panel, faces: Sequence[Face], cam: Camera, clip_row: int | None
) -> Image.Image:
    """Colour the buffers: background, shaded faces, darker outlines where groups meet."""
    w, hgt = panel.width, panel.height
    fb = panel.face
    if clip_row is not None:  # the ground hides everything below z = 0 in an elevation
        for j in range(max(0, clip_row), hgt):
            fb[j * w : (j + 1) * w] = [-1] * w
    colors = [_shade(f, cam) for f in faces]
    edges = [_scaled(c, EDGE_DARKEN) for c in colors]
    groups = [f.group for f in faces]
    db = panel.depth
    out = bytearray(w * hgt * 3)
    for j in range(hgt):
        bg = panel.background[j]
        row = j * w
        for i in range(w):
            k = fb[row + i]
            if k < 0:
                c = bg
            else:
                c = colors[k]
                g = groups[k]
                d = db[row + i]
                for ni, nj in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                    if 0 <= ni < w and 0 <= nj < hgt:
                        q = fb[nj * w + ni]
                        # the nearer side of a boundary is outlined (and the silhouette)
                        if q < 0 or (groups[q] != g and db[nj * w + ni] >= d):
                            c = edges[k]
                            break
            o = (row + i) * 3
            out[o], out[o + 1], out[o + 2] = c
    return Image.frombytes("RGB", (w, hgt), bytes(out))


# --- the sheet --------------------------------------------------------------------------------


def _extent(cam: Camera, faces: Sequence[Face]) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for f in faces:
        for p in f.points:
            q = _project(cam, p)
            xs.append(q[0])
            ys.append(q[1])
    if not xs:
        return (-1.0, -1.0, 1.0, 1.0)
    return min(xs), min(ys), max(xs), max(ys)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except (TypeError, OSError):  # Pillow without FreeType: the small bitmap font
        return ImageFont.load_default()


def _label(img: Image.Image, text: str) -> None:
    draw = ImageDraw.Draw(img)
    size = max(10, round(img.height * 0.062))
    font = _font(size)
    x, y = img.width / 2, img.height - img.height * 0.045
    stroke = max(2, size // 8)
    draw.text(
        (x, y),
        text,
        fill=LABEL_FILL,
        font=font,
        anchor="ms",
        stroke_width=stroke,
        stroke_fill=LABEL_STROKE,
    )
    draw.text((x + 1, y), text, fill=LABEL_FILL, font=font, anchor="ms")


def _fit_panel(
    pw: int,
    ph: int,
    cam: Camera,
    faces: Sequence[Face],
    background: list[RGB],
) -> _Panel:
    x0, y0, x1, y1 = _extent(cam, faces)
    usable_w = pw * (1 - 2 * SIDE_MARGIN)
    usable_h = ph * (1 - TOP_MARGIN - LABEL_SPACE)
    scale = min(usable_w / max(x1 - x0, 1e-3), usable_h / max(y1 - y0, 1e-3))
    cx = pw / 2 - (x0 + x1) / 2 * scale
    cy = ph * TOP_MARGIN + usable_h / 2 + (y0 + y1) / 2 * scale
    return _Panel(pw, ph, scale, cx, cy, background)


def _ground_plane(faces: Sequence[Face]) -> Face:
    xs = [p[0] for f in faces for p in f.points] or [0.0]
    ys = [p[1] for f in faces for p in f.points] or [0.0]
    x0, x1 = min(xs) - GROUND_PAD, max(xs) + GROUND_PAD
    y0, y1 = min(ys) - GROUND_PAD, max(ys) + GROUND_PAD
    z = -0.005
    return Face(
        points=((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)),
        normal=(0.0, 0.0, 1.0),
        color=GROUND,
        group=0,
        shaded=False,
    )


def render_sheet(
    model: BuildingModel, colors: Mapping[str, str], *, width: int = 1344, height: int = 756
) -> bytes:
    """A PNG of six views of the model, 3 columns x 2 rows of equal panels: FRONT, REAR, LEFT /
    RIGHT, TOP (AERIAL), PERSPECTIVE. `colors` maps material id -> "#rrggbb" (library.json);
    unknown ids are drawn grey. Same model and colours -> the same bytes."""
    pw, ph = max(1, width // 3), max(1, height // 2)
    faces = model_faces(model, colors)
    sheet = Image.new("RGB", (width, height), GUTTER)
    images: list[Image.Image] = []

    # Elevations: one scale for all four so proportions compare; z = 0 on the ground line.
    ground_y = ph * GROUND_LINE
    extents = [_extent(cam, faces) for _, cam in ELEVATIONS]
    usable_w = pw * (1 - 2 * SIDE_MARGIN)
    usable_h = ground_y - ph * TOP_MARGIN
    scale = min(min(usable_w / max(e[2] - e[0], 1e-3), usable_h / max(e[3], 1e-3)) for e in extents)
    ground_row = math.ceil(ground_y - 0.5)
    sky_ground = [SKY if j < ground_row else GROUND for j in range(ph)]
    for (label, cam), ext in zip(ELEVATIONS, extents, strict=True):
        panel = _Panel(pw, ph, scale, pw / 2 - (ext[0] + ext[2]) / 2 * scale, ground_y, sky_ground)
        _raster(panel, cam, faces)
        img = _compose(panel, faces, cam, ground_row)
        _label(img, label)
        images.append(img)

    label, cam = TOP
    panel = _fit_panel(pw, ph, cam, faces, [LAWN] * ph)
    _raster(panel, cam, faces)
    img = _compose(panel, faces, cam, None)
    _label(img, label)
    images.append(img)

    label, cam = PERSPECTIVE
    ground = _ground_plane(faces)
    scene = [*faces, ground]
    panel = _fit_panel(pw, ph, cam, faces, [SKY] * ph)
    _raster(panel, cam, scene)
    img = _compose(panel, scene, cam, None)
    _label(img, label)
    images.append(img)

    for n, img in enumerate(images):
        sheet.paste(img, ((n % 3) * pw, (n // 3) * ph))
    draw = ImageDraw.Draw(sheet)
    for col in (1, 2):
        draw.line([(col * pw, 0), (col * pw, height)], fill=GUTTER, width=2)
    draw.line([(0, ph), (width, ph)], fill=GUTTER, width=2)
    buf = io.BytesIO()
    sheet.save(buf, format="PNG", optimize=False)
    return buf.getvalue()
