"""PlanReading → Drawing: the deterministic geometry of an AI-read plan (roadmap decision 21).

The AI only said which rooms exist, roughly where (image boxes), the sizes written on the
drawing, and where doors and windows are. This module decides every coordinate:

1. Scale: meters per image width from the written sizes (median over all rooms; square pixels),
   checking each room's written "A x B" against its box so the numbers land on the right axes.
2. Arrangement: box edges that (nearly) coincide on the image are merged onto one shared line
   first, in image space, so rooms tile without gaps; the lines are then scaled to meters and
   rounded to the grid. The written sizes set the scale; the boxes set the arrangement.
4. Walls: every room edge; on the outline exterior (thick), between rooms interior (thin).
5. Openings: doors on the shared wall of the two rooms (or the room's longest exterior wall for
   "outside"), windows centred on the named side's exterior wall; widths from `LayoutConfig`.

The result is a clean CAD-style `Drawing` (face lines, door arcs, glazing, room names), so the
same recognizer and builder as for DXF files make the model. Everything that cannot be placed is
reported in `notes`, never guessed.
"""

import bisect
import itertools
import math
import statistics
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace

from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import Polygon
from shapely.geometry import box as shapely_box
from shapely.ops import unary_union

from app.modules.building.enums import RoomType
from app.modules.layout.config import DEFAULT_CONFIG, LayoutConfig
from app.modules.plan_import.domain.drawing import Arc, Drawing, Segment, Text
from app.modules.plan_import.domain.frame import Compass, from_local, to_local
from app.modules.plan_import.domain.reading import Box, PlanReading, ReadRoom
from app.modules.plan_import.domain.recognize import ImportedPlan, RecognizeConfig, RecognizedRoom

OUTDOOR = frozenset({RoomType.BALCONY, RoomType.TERRACE})
WET = frozenset({RoomType.BATHROOM, RoomType.EN_SUITE, RoomType.WC, RoomType.LAUNDRY})


@dataclass(frozen=True)
class FitConfig:
    #: Box edges closer than this (fraction of the image width/height) are one shared line:
    #: AI boxes are a few percent off (measured on a real plan: up to 0.04).
    snap: float = 0.045
    #: The same in metres, for boxes exact to the pixel (our own reader); replaces `snap`.
    snap_m: float | None = None
    grid: float = 0.05
    #: An upper storey's wall this close to a facade below stands on it (m).
    line_reach: float = 0.4
    min_room: float = 1.0
    #: An enclosed unread space this narrow still becomes a room (closet, duct, recess).
    min_hole: float = 0.3
    #: Empty strips between two rooms up to this wide are a misread box edge, not space: the
    #: room is stretched to its neighbour (narrower than any room; walls stay one wall).
    max_sliver: float = 0.6
    #: A recess in the outline closed by rooms on three sides, at least `min_room` wide and at
    #: most this large, is an unread space too (an AI box ended short), not a facade notch.
    max_recess_area: float = 8.0
    #: Typical room area used only when no size is written anywhere on the drawing (noted).
    fallback_room_area: float = 14.0
    window_ratio: float = 0.4
    window_min: float = 0.9
    window_max: float = 2.4
    #: The widest drawn window: a wider one would not be recognised as an opening.
    window_widest: float = RecognizeConfig.max_opening - 0.1
    #: The narrowest window tried beside a door before a window is given up.
    window_small: float = 0.6
    #: Fill what the drawing leaves unfinished: entrance, doors to unreachable rooms, windows of
    #: habitable rooms (each addition noted).
    complete_openings: bool = True
    #: Distance of an opening from a wall junction: half a crossing exterior wall + clearance.
    margin: float = 0.35
    #: The smallest door margin on a short shared interior wall: half an interior wall + 4 cm
    #: (a wider stub would itself be recognised as a small wall).
    min_door_margin: float = 0.10
    #: Tried before it: half an exterior wall + 9 cm, for a corner at the facade.
    corner_door_margin: float = 0.24


@dataclass(frozen=True)
class GarageHint:
    """A garage the elevations show beside the house but the floor plan does not (§6.4)."""

    front: Compass
    side: str  # "left" | "right", as seen facing the front
    #: Garage width / house width along the front, as drawn on the front elevation.
    width_ratio: float | None = None


#: Openings as drawn: centre x, y and width in image fractions (the width along its wall), by
#: (room, room | "outside") for doors and (room, side) for windows.
Spots = Mapping[tuple[str, str], Sequence[tuple[float, float, float]]]


@dataclass
class FitResult:
    drawing: Drawing
    #: Room type per room centre (plan meters), to restore the AI's types after recognition.
    room_types: list[tuple[tuple[float, float], RoomType]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class _Rect:
    room: ReadRoom
    x0: float
    y0: float
    x1: float
    y1: float
    main: bool = True  # False: a further part of an angled room


@dataclass
class _Piece:
    orient: str  # "h" (along x at y=c) or "v" (along y at x=c)
    c: float
    a: float
    b: float
    lo: str | None  # room below (h) / left (v)
    hi: str | None  # room above (h) / right (v)
    openings: list[tuple[float, float, str, bool]] = field(
        default_factory=list
    )  # a, b, kind, hinge-at-a

    @property
    def exterior(self) -> bool:
        return (self.lo is None) != (self.hi is None)

    @property
    def length(self) -> float:
        return self.b - self.a


def _g(v: float, grid: float) -> float:
    return round(round(v / grid) * grid, 3) + 0.0


def _scale(
    reading: PlanReading,
    aspect: float,
    cfg: FitConfig,
    notes: list[str],
    config: LayoutConfig = DEFAULT_CONFIG,
    measured: float | None = None,
) -> float:
    """Meters per unit of image width. Written overall dimensions win (they span the house);
    then written room sizes and areas (median); then `measured` (from the doors); else an
    estimate, noted."""
    indoor = [r for r in reading.rooms if r.room_type not in OUTDOOR] or list(reading.rooms)
    if indoor and (reading.overall_width_m or reading.overall_depth_m):
        bw = max(r.box.x1 for r in indoor) - min(r.box.x0 for r in indoor)
        bh = (max(r.box.y1 for r in indoor) - min(r.box.y0 for r in indoor)) * aspect
        t = config.exterior_wall_thickness  # outer faces -> wall centres
        overall = []
        if reading.overall_width_m:
            overall.append((reading.overall_width_m - t) / bw)
        if reading.overall_depth_m:
            overall.append((reading.overall_depth_m - t) / bh)
        return statistics.median(overall)
    return _size_scale(reading, aspect, cfg, notes, measured)


def _scales(
    reading: PlanReading,
    aspect: float,
    cfg: FitConfig,
    notes: list[str],
    config: LayoutConfig,
    measured: float | None = None,
) -> tuple[float, float]:
    """Meters per unit of image width (x) and height (y). Both overall dimensions written: each
    axis is scaled to its own (AI boxes' proportions are a few percent off; the written sizes
    are true). Otherwise one scale (square pixels)."""
    sx = _scale(reading, aspect, cfg, notes, config, measured)
    indoor = [r for r in reading.rooms if r.room_type not in OUTDOOR] or list(reading.rooms)
    if indoor and reading.overall_width_m and reading.overall_depth_m:
        t = config.exterior_wall_thickness
        bw = max(r.box.x1 for r in indoor) - min(r.box.x0 for r in indoor)
        bh = max(r.box.y1 for r in indoor) - min(r.box.y0 for r in indoor)
        return (reading.overall_width_m - t) / bw, (reading.overall_depth_m - t) / bh
    return sx, sx * aspect


def _size_scale(
    reading: PlanReading,
    aspect: float,
    cfg: FitConfig,
    notes: list[str],
    measured: float | None = None,
) -> float:
    candidates: list[float] = []
    for r in reading.rooms:
        bw, bh = r.box.x1 - r.box.x0, r.box.y1 - r.box.y0
        w, d = _oriented_size(r, aspect)
        if w is not None:
            candidates.append(w / bw)
        if d is not None:
            candidates.append(d / (bh * aspect))
        if w is None and d is None and r.area_m2:
            # A written net area is a little smaller than the box to the wall centres.
            candidates.append(math.sqrt(r.area_m2 / (bw * bh * aspect)) * 1.03)
    if candidates:
        return statistics.median(candidates)
    if measured is not None:
        notes.append(
            "The size of the house is worked out from the room areas written on the drawing or, "
            "where there are none, from its doors. Check it in the review."
        )
        return measured
    areas = [(r.box.x1 - r.box.x0) * (r.box.y1 - r.box.y0) * aspect for r in reading.rooms]
    notes.append(
        "No room sizes are written on the drawing: sizes are estimated "
        f"(a typical room of about {cfg.fallback_room_area:.0f} m²). Check them in the review."
    )
    return math.sqrt(cfg.fallback_room_area / statistics.median(areas)) if areas else 1.0


def _oriented_size(r: ReadRoom, aspect: float) -> tuple[float | None, float | None]:
    """The written size on (horizontal, vertical), swapped when the box says so."""
    w, d = r.width_m, r.depth_m
    if w is None or d is None:
        return w, d
    bw, bh = r.box.x1 - r.box.x0, (r.box.y1 - r.box.y0) * aspect
    box_ratio = math.log(bw / bh)
    if abs(math.log(d / w) - box_ratio) < abs(math.log(w / d) - box_ratio):
        return d, w
    return w, d


def _cluster(values: list[float], snap: float) -> dict[float, float]:
    """Each value → the shared line of its cluster (chains of values closer than `snap`)."""
    out: dict[float, float] = {}
    group: list[float] = []
    for v in sorted(set(values)):
        if group and (v - group[-1] > snap or v - group[0] > 2 * snap):
            rep = statistics.fmean(group)
            out.update(dict.fromkeys(group, rep))
            group = []
        group.append(v)
    if group:
        rep = statistics.fmean(group)
        out.update(dict.fromkeys(group, rep))
    return out


def _on_lines(at: dict[float, float], lines: Sequence[float], cfg: FitConfig) -> dict[float, float]:
    """Wall lines moved onto the nearest given line within `line_reach`, one line each, the
    closest first; never so that two of them change places or meet."""
    out = dict(at)
    pairs = sorted(
        (abs(p - line), v, line) for v, p in at.items() for line in lines
        if abs(p - line) <= cfg.line_reach
    )  # fmt: skip
    moved: set[float] = set()
    for _, v, line in pairs:
        if v in moved or line in [out[m] for m in moved]:
            continue
        rest = [(at[o], out[o]) for o in at if o != v and at[o] != at[v]]
        if all((p < at[v]) == (q < line) and abs(q - line) >= cfg.min_hole for p, q in rest):
            out |= {o: line for o in at if at[o] == at[v]}
            moved.add(v)
    return out


def fit_reading(
    reading: PlanReading,
    *,
    aspect: float,
    config: LayoutConfig = DEFAULT_CONFIG,
    cfg: FitConfig | None = None,
    garage: GarageHint | None = None,
    parts: Mapping[str, Sequence[Box]] | None = None,
    spots: Spots | None = None,
    picture_width_m: float | None = None,
    facades: tuple[Sequence[float], Sequence[float]] | None = None,
    entered: Collection[str] | None = None,
) -> FitResult:
    """`aspect` = image height / width (pixels). `garage`: a garage volume from the elevations,
    added beside the house when the plan has none. `parts`: further boxes of an angled room, by
    its ref; no wall stands between boxes of one room. `spots`: where doors and windows are drawn;
    without it an opening stands in the middle of its wall. `picture_width_m`: how wide the picture
    is as measured from its doors, used only when no size is written. `facades`: the x and y of
    the facades of the storey below: outer walls close to one stand on it. `entered`: the rooms an
    upper floor is entered through (by its stair): it gets no front door."""
    cfg = cfg or FitConfig()
    notes: list[str] = []
    indoor = [r for r in reading.rooms if r.room_type not in OUTDOOR]
    skipped = [r.name for r in reading.rooms if r.room_type in OUTDOOR]
    if skipped:
        notes.append(
            f"{', '.join(skipped)}: balconies and terraces are not built from drawings yet."
        )
    if not indoor:
        return FitResult(Drawing(), notes=notes)
    sx, sy = _scales(reading, aspect, cfg, notes, config, picture_width_m)

    placed = [(r, r.box) for r in indoor]
    placed += [(r, box) for r in indoor for box in (parts or {}).get(r.ref, ())]
    near_x, near_y = (cfg.snap,) * 2 if cfg.snap_m is None else (cfg.snap_m / sx, cfg.snap_m / sy)
    fx = _cluster([v for _, box in placed for v in (box.x0, box.x1)], near_x)
    fy = _cluster([v for _, box in placed for v in (box.y0, box.y1)], near_y)
    on_x = {v: _g(v * sx, cfg.grid) for v in set(fx.values())}
    on_y = {v: _g((1 - v) * sy, cfg.grid) for v in set(fy.values())}
    if facades is not None:
        on_x, on_y = _on_lines(on_x, facades[0], cfg), _on_lines(on_y, facades[1], cfg)
    rects: list[_Rect] = []
    for r, box in placed:
        x0, x1 = on_x[fx[box.x0]], on_x[fx[box.x1]]
        # Image y runs down, plan y runs north.
        y0, y1 = on_y[fy[box.y1]], on_y[fy[box.y0]]
        rects.append(_Rect(r, x0, y0, x1, y1, main=box is r.box))
    small = [q for q in rects if q.x1 - q.x0 < cfg.min_room or q.y1 - q.y0 < cfg.min_room]
    lost = [q.room.name for q in small if q.main]
    if lost:
        notes.append(f"{', '.join(lost)}: too small to build, left out.")
    rects = [q for q in rects if q not in small]
    _close_slivers(rects, cfg)
    for i, p in enumerate(rects):
        for q in rects[i + 1 :]:
            if p.room.ref == q.room.ref:
                continue
            overlap = shapely_box(p.x0, p.y0, p.x1, p.y1).intersection(
                shapely_box(q.x0, q.y0, q.x1, q.y1)
            )
            if overlap.area > 0.5:
                notes.append(
                    f"{p.room.name} and {q.room.name} overlap by {overlap.area:.1f} m² "
                    "as read from the drawing; check them in the review."
                )

    # Rooms entered from a porch: an entrance, hall or corridor with a door to the outside.
    porch_rooms = (RoomType.ENTRANCE, RoomType.HALL, RoomType.CORRIDOR)
    entries = {
        d.a
        for d in reading.doors
        if d.b == "outside"
        and next((r.room_type for r in reading.rooms if r.ref == d.a), None) in porch_rooms
    }
    outdoor_rects = [
        shapely_box(
            _g(fx.get(r.box.x0, r.box.x0) * sx, cfg.grid),
            _g((1 - fy.get(r.box.y1, r.box.y1)) * sy, cfg.grid),
            _g(fx.get(r.box.x1, r.box.x1) * sx, cfg.grid),
            _g((1 - fy.get(r.box.y0, r.box.y0)) * sy, cfg.grid),
        )
        for r in reading.rooms
        if r.room_type in OUTDOOR
    ]
    outdoors = [shapely_box(q.x0, q.y0, q.x1, q.y1) for q in rects if q.room.ref in entries]
    rects += _holes(rects, cfg, notes, outdoors, outdoor_rects)
    garage_rect = None
    if garage is not None and not any(q.room.room_type == RoomType.GARAGE for q in rects):
        garage_rect = _garage(rects, garage, config, cfg, notes)
        if garage_rect is not None:
            rects.append(garage_rect)
    pieces = _pieces(rects)
    by_ref = {q.room.ref: q for q in reversed(rects)}  # a room's first box stands for it
    # From the image to the fitted plan, through the room edges that were moved.
    edges_x = sorted({(v, on_x[fx[v]]) for _, box in placed for v in (box.x0, box.x1)})
    edges_y = sorted({(v, on_y[fy[v]]) for _, box in placed for v in (box.y0, box.y1)})
    drawn = {
        key: [(_between(edges_x, x), _between(edges_y, y), w * sx, w * sy) for x, y, w in at]
        for key, at in (spots or {}).items()
    }
    _doors(reading, pieces, by_ref, config, cfg, notes, drawn)
    _windows(reading, pieces, by_ref, cfg, notes, drawn)
    if garage_rect is not None and garage is not None:
        _garage_door(garage_rect, garage.front, pieces, config, cfg, notes)
    if cfg.complete_openings:
        _complete_openings(pieces, by_ref, config, cfg, notes, entered)
    drawing = _draw(pieces, rects, config)
    types = [
        (((q.x0 + q.x1) / 2, (q.y0 + q.y1) / 2), q.room.room_type)
        for q in rects
        if q.room.room_type is not None
    ]
    if not unary_union([shapely_box(q.x0, q.y0, q.x1, q.y1) for q in rects]).is_valid:
        notes.append("The rooms read from the drawing do not form one clean outline.")
    return FitResult(drawing, types, notes)


def _recesses(union: Polygon, cfg: FitConfig) -> list[Polygon]:
    """Small rectangular recesses of the outline that rooms close on three sides."""
    out: list[Polygon] = []
    rest = Polygon(union.exterior).envelope.difference(Polygon(union.exterior))
    for piece in [rest] if isinstance(rest, Polygon) else list(getattr(rest, "geoms", [])):
        x0, y0, x1, y1 = piece.bounds
        w, h = x1 - x0, y1 - y0
        # A sliver between two misread boxes is no space (min_room); a large notch is facade.
        if piece.area < 0.98 * w * h or min(w, h) < cfg.min_room or w * h > cfg.max_recess_area:
            continue
        shared = piece.boundary.intersection(union.boundary).length
        if shared >= piece.length - max(w, h) - 1e-6:  # open on one side only
            out.append(piece)
    return out


GARAGE_REF = "R80"


def _garage(
    rects: list[_Rect], hint: GarageHint, config: LayoutConfig, cfg: FitConfig, notes: list[str]
) -> _Rect | None:
    """The garage beside the house: against the rooms on the hinted side, flush with the front;
    as wide as the elevation shows (relative to the house), as deep as a garage needs
    (`LayoutConfig.garage_min_depth`) or as the house side allows."""
    local = []
    for q in rects:
        (u0, v0), (u1, v1) = (
            to_local(hint.front, q.x0, q.y0),
            to_local(hint.front, q.x1, q.y1),
        )
        local.append((min(u0, u1), min(v0, v1), max(u0, u1), max(v0, v1)))
    lo_u, hi_u = min(r[0] for r in local), max(r[2] for r in local)
    edge = lo_u if hint.side == "left" else hi_u
    touching = sorted(
        (r[1], r[3]) for r in local if abs((r[0] if hint.side == "left" else r[2]) - edge) < 1e-6
    )
    if not touching:
        return None
    v0, reach = touching[0][0], touching[0][1]
    for a, b in touching[1:]:  # the contiguous stretch of house wall from the front inwards
        if a > reach + 1e-6:
            break
        reach = max(reach, b)
    depth = _g(min(config.garage_min_depth, reach - v0), cfg.grid)
    one_car = config.garage_width_per_car + config.garage_extra_width
    width = one_car if hint.width_ratio is None else hint.width_ratio * (hi_u - lo_u)
    width = _g(
        min(max(width, one_car), 2 * config.garage_width_per_car + config.garage_extra_width),
        cfg.grid,
    )
    if depth < config.garage_width_per_car:
        notes.append("The garage the elevations show does not fit beside the plan; left out.")
        return None
    u0, u1 = (edge - width, edge) if hint.side == "left" else (edge, edge + width)
    (ax, ay), (bx, by) = from_local(hint.front, u0, v0), from_local(hint.front, u1, v0 + depth)
    room = ReadRoom(
        ref=GARAGE_REF, name="Garage", room_type=RoomType.GARAGE, box=Box(x0=0, y0=0, x1=1, y1=1)
    )
    notes.append(
        f"Garage {width:g} x {depth:g} m added on the {hint.side} of the front, as the elevations "
        "show (its width from the front elevation, its depth a standard garage depth)."
    )
    return _Rect(
        room,
        _g(min(ax, bx), cfg.grid),
        _g(min(ay, by), cfg.grid),
        _g(max(ax, bx), cfg.grid),
        _g(max(ay, by), cfg.grid),
    )


def _garage_door(
    garage: _Rect,
    front: Compass,
    pieces: list[_Piece],
    config: LayoutConfig,
    cfg: FitConfig,
    notes: list[str],
) -> None:
    """The garage door on the garage's front wall."""
    orient, c = {
        "south": ("h", garage.y0),
        "north": ("h", garage.y1),
        "west": ("v", garage.x0),
        "east": ("v", garage.x1),
    }[front]
    width = config.garage_door_width_per_car
    for p in pieces:
        on_front = p.orient == orient and abs(p.c - c) < 1e-6 and GARAGE_REF in (p.lo, p.hi)
        if on_front and _place(p, width, cfg, "door"):
            return
    notes.append("Could not place the garage door on the garage front.")


def _close_slivers(rects: list[_Rect], cfg: FitConfig) -> None:
    """Stretch a room across an empty strip (narrower than `max_sliver`) to the room facing it.

    AI boxes of neighbouring rooms often stop a few decimetres apart, and the edge snapping
    misses it when the two edges fall into different clusters; the strip would become a thick
    false wall. Only empty strips are closed, and each room edge moves at most once, in reading
    order (deterministic)."""
    for q in sorted(rects, key=lambda r: r.room.ref):
        for side in ("x0", "x1", "y0", "y1"):
            here = getattr(q, side)
            horizontal = side.startswith("x")  # the edge is vertical; the gap runs along x
            lo, hi = (q.y0, q.y1) if horizontal else (q.x0, q.x1)
            best: float | None = None
            for o in rects:
                if o is q:
                    continue
                olo, ohi = (o.y0, o.y1) if horizontal else (o.x0, o.x1)
                if min(hi, ohi) - max(lo, olo) < cfg.min_room / 2:
                    continue  # they do not face each other along a real stretch
                there = getattr(o, {"x0": "x1", "x1": "x0", "y0": "y1", "y1": "y0"}[side])
                gap = (here - there) if side.endswith("0") else (there - here)
                if 1e-6 < gap <= cfg.max_sliver and (best is None or gap < abs(best - here)):
                    best = there
            if best is None:
                continue
            a, b = sorted((here, best))
            strip = shapely_box(a, lo, b, hi) if horizontal else shapely_box(lo, a, hi, b)
            if any(
                strip.intersection(shapely_box(o.x0, o.y0, o.x1, o.y1)).area > 1e-6
                for o in rects
                if o is not q
            ):
                continue
            setattr(q, side, best)


def _holes(
    rects: list[_Rect],
    cfg: FitConfig,
    notes: list[str],
    entries: list[Polygon] | None = None,
    outdoor: list[Polygon] | None = None,
) -> list[_Rect]:
    """Rectangular spaces enclosed by rooms that the reading left out — holes, and small recesses
    closed on three sides — become rooms of their own ("Unlabeled space"), so the walls around
    them stay interior walls; named in the review."""
    union = unary_union([shapely_box(q.x0, q.y0, q.x1, q.y1) for q in rects])
    polygons = [union] if isinstance(union, Polygon) else list(getattr(union, "geoms", []))
    out: list[_Rect] = []
    for poly in polygons:
        # A recess in front of a room with an outside door is its porch, and one the reading
        # marks as a terrace/balcony is outdoors: neither is an unread room.
        recesses = [
            r
            for r in _recesses(poly, cfg)
            if not any(r.boundary.intersection(e.boundary).length > 0.5 for e in entries or [])
            and not any(r.intersection(o).area > 0.5 for o in outdoor or [])
        ]
        spaces = [Polygon(ring) for ring in poly.interiors] + recesses
        for hole in spaces:
            x0, y0, x1, y1 = hole.bounds
            rectangular = hole.area >= 0.98 * (x1 - x0) * (y1 - y0)
            if not rectangular or min(x1 - x0, y1 - y0) < cfg.min_hole:
                continue
            n = 90 + len(out)
            if n > 99:
                break
            room = ReadRoom(
                ref=f"R{n}",
                name="Unlabeled space",
                box=Box(x0=0, y0=0, x1=1, y1=1),  # not used: the rectangle is already placed
            )
            out.append(
                _Rect(room, _g(x0, cfg.grid), _g(y0, cfg.grid), _g(x1, cfg.grid), _g(y1, cfg.grid))
            )
    if out:
        notes.append(
            f"{len(out)} space(s) enclosed by rooms were not read from the drawing and were "
            "added as 'Unlabeled space'; name them in the review."
        )
    return out


def _pieces(rects: list[_Rect]) -> list[_Piece]:
    """Wall pieces along every room edge, split where rooms change, with the room on each side."""
    out: list[_Piece] = []
    for orient in ("h", "v"):
        lines: dict[float, list[float]] = {}
        for q in rects:
            if orient == "h":
                for c in (q.y0, q.y1):
                    lines.setdefault(c, []).extend((q.x0, q.x1))
            else:
                for c in (q.x0, q.x1):
                    lines.setdefault(c, []).extend((q.y0, q.y1))
        for c, stops in sorted(lines.items()):
            cuts = sorted(set(stops))
            run: _Piece | None = None
            for a, b in itertools.pairwise(cuts):
                mid = (a + b) / 2
                lo = hi = None
                for q in rects:
                    if orient == "h" and q.x0 < mid < q.x1:
                        if abs(q.y1 - c) < 1e-6:
                            lo = q.room.ref
                        if abs(q.y0 - c) < 1e-6:
                            hi = q.room.ref
                    if orient == "v" and q.y0 < mid < q.y1:
                        if abs(q.x1 - c) < 1e-6:
                            lo = q.room.ref
                        if abs(q.x0 - c) < 1e-6:
                            hi = q.room.ref
                if lo == hi:  # nothing here, or the middle of one room
                    if run:
                        out.append(run)
                        run = None
                    continue
                if run and run.lo == lo and run.hi == hi and abs(run.b - a) < 1e-6:
                    run.b = b
                else:
                    if run:
                        out.append(run)
                    run = _Piece(orient, c, a, b, lo, hi)
            if run:
                out.append(run)
    return out


#: A drawn opening on the plan: centre x, y, and its width if it lies along x / along y.
_Drawn = tuple[float, float, float, float]


def _between(edges: list[tuple[float, float]], v: float) -> float:
    """A place between room edges: `edges` are (where read, where it stands on the plan)."""
    if len(edges) < 2:
        return edges[0][1] if edges else v
    i = min(max(bisect.bisect_left(edges, (v, -math.inf)), 1), len(edges) - 1)
    (a, pa), (b, pb) = edges[i - 1], edges[i]
    return pa + (pb - pa) * (v - a) / (b - a) if b > a else pa


def _apart(p: _Piece, at: _Drawn) -> float:
    """How far a drawn opening is from a piece of wall."""
    along, across = (at[0], at[1]) if p.orient == "h" else (at[1], at[0])
    return abs(across - p.c) + max(p.a - along, along - p.b, 0.0)


def _nearest(pieces: list[_Piece], at: _Drawn | None) -> list[_Piece]:
    """The pieces an opening could go on: nearest to where it is drawn first, then the longest."""
    return sorted(pieces, key=lambda p: (_apart(p, at) if at else 0.0, -p.length))


def _place(
    piece: _Piece,
    width: float,
    cfg: FitConfig,
    kind: str,
    hinge_a: bool = True,
    at: _Drawn | None = None,
) -> bool:
    """An opening on the piece, where it is drawn or else in the middle, avoiding the openings
    already there."""
    free_len = piece.length - 2 * cfg.margin
    if width > free_len:
        return False
    centre = (piece.a + piece.b) / 2
    starts = [centre - width / 2 + shift * (free_len - width) / 2 for shift in (0.0, -1.0, 1.0)]
    if at is not None:
        starts.insert(0, (at[0] if piece.orient == "h" else at[1]) - width / 2)
    for a in starts:
        a = min(max(a, piece.a + cfg.margin), piece.b - cfg.margin - width)
        b = a + width
        if all(b <= oa - cfg.margin or a >= ob + cfg.margin for oa, ob, _, _ in piece.openings):
            piece.openings.append((round(a, 3), round(b, 3), kind, hinge_a))
            return True
    return False


def _doors(
    reading: PlanReading,
    pieces: list[_Piece],
    rooms: dict[str, _Rect],
    config: LayoutConfig,
    cfg: FitConfig,
    notes: list[str],
    drawn: Mapping[tuple[str, str], Sequence[_Drawn]],
) -> None:
    both = [(d, at) for d in reading.doors for at in drawn.get((d.a, d.b), (None,))]
    for d, at in both:
        if d.a not in rooms or (d.b != "outside" and d.b not in rooms):
            continue
        name_a = rooms[d.a].room.name
        if d.b == "outside":
            options = [p for p in pieces if p.exterior and d.a in (p.lo, p.hi)]
            garage = rooms[d.a].room.room_type == RoomType.GARAGE
            width = config.garage_door_width_per_car if garage else config.entrance_door[0]
            label = f"the door from {name_a} to the outside"
        else:
            options = [p for p in pieces if {p.lo, p.hi} == {d.a, d.b}]
            wet = {rooms[d.a].room.room_type, rooms[d.b].room.room_type} & WET
            width = config.wet_room_door[0] if wet else config.interior_door[0]
            label = f"the door between {name_a} and {rooms[d.b].room.name}"
        options = _nearest(options, at)
        # Short shared walls: the door may come closer to the corners (still clear of the
        # crossing walls) rather than be dropped and leave rooms unreachable.
        margins = (cfg.margin, cfg.corner_door_margin, cfg.min_door_margin)
        if not any(
            _place(p, width, replace(cfg, margin=m), "door", at=at)
            for m in margins
            for p in options
        ):
            notes.append(f"Could not place {label}: the rooms share no wall long enough.")


def _windows(
    reading: PlanReading,
    pieces: list[_Piece],
    rooms: dict[str, _Rect],
    cfg: FitConfig,
    notes: list[str],
    drawn: Mapping[tuple[str, str], Sequence[_Drawn]],
) -> None:
    both = [(w, at) for w in reading.windows for at in drawn.get((w.room, w.side), (None,))]
    for w, at in both:
        q = rooms.get(w.room)
        if q is None:
            continue
        ref = w.room
        if w.side == "top":
            options = [p for p in pieces if p.orient == "h" and p.lo == ref and p.hi is None]
        elif w.side == "bottom":
            options = [p for p in pieces if p.orient == "h" and p.hi == ref and p.lo is None]
        elif w.side == "left":
            options = [p for p in pieces if p.orient == "v" and p.hi == ref and p.lo is None]
        else:
            options = [p for p in pieces if p.orient == "v" and p.lo == ref and p.hi is None]
        options = _nearest(options, at)
        placed = False
        for p in options:
            if _place_window(p, cfg, at):
                placed = True
                break
        if not placed:
            notes.append(
                f"Could not place the window on the {w.side} side of {q.room.name}: "
                "that side has no free exterior wall."
            )


def _place_window(p: _Piece, cfg: FitConfig, at: _Drawn | None = None) -> bool:
    """A window as wide as drawn or as the room side suggests, narrower when a door takes room."""
    width = min(cfg.window_max, max(cfg.window_min, cfg.window_ratio * p.length))
    if at is not None:
        width = max(cfg.window_small, at[2] if p.orient == "h" else at[3])
        width = _g(min(width, p.length - 2 * cfg.margin, cfg.window_widest), cfg.grid)
    while width >= cfg.window_small - 1e-9:
        if _place(p, width, cfg, "window", at=at):
            return True
        width = round(width - 0.3, 3)
    return False


CIRCULATION = (
    RoomType.HALL,
    RoomType.CORRIDOR,
    RoomType.ENTRANCE,
    RoomType.LIVING,
    RoomType.OPEN_KITCHEN_LIVING,
    RoomType.DINING,
    RoomType.KITCHEN,
)
HABITABLE = frozenset(
    {
        RoomType.BEDROOM,
        RoomType.LIVING,
        RoomType.KITCHEN,
        RoomType.DINING,
        RoomType.STUDY,
        RoomType.OPEN_KITCHEN_LIVING,
    }
)


def _other(p: _Piece, ref: str) -> str:
    """The room on the other side of an interior piece."""
    return p.hi if p.lo == ref and p.hi is not None else (p.lo or "")


def _entrance_for_window(
    pieces: list[_Piece],
    rooms: dict[str, _Rect],
    config: LayoutConfig,
    cfg: FitConfig,
    notes: list[str],
) -> None:
    """The entrance in the place of the narrowest window of a hall: with windows in the middle of
    all its walls there is no gap for a door, and a door beside a small window is easily misread.
    """
    halls = [r for r in sorted(rooms) if rooms[r].room.room_type in CIRCULATION[:3]]
    windows = sorted(
        (
            (o[1] - o[0], h, n, k)
            for n, p in enumerate(pieces)
            for h, ref in enumerate(halls)
            if p.exterior and ref in (p.lo, p.hi)
            for k, o in enumerate(p.openings)
            if o[2] == "window"
        ),
    )
    for _, h, n, k in windows:
        piece = pieces[n]
        window = piece.openings.pop(k)
        middle = (window[0] + window[1]) / 2
        margins = (cfg.margin, cfg.corner_door_margin, cfg.min_door_margin)
        if any(
            _place(
                piece,
                config.entrance_door[0],
                replace(cfg, margin=m),
                "door",
                at=(middle, middle, 0.0, 0.0),
            )
            for m in margins
        ):
            name = rooms[halls[h]].room.name
            notes.append(f"Entrance added to {name} in the place of a window: none was drawn.")
            return
        piece.openings.insert(k, window)


def _complete_openings(
    pieces: list[_Piece],
    rooms: dict[str, _Rect],
    config: LayoutConfig,
    cfg: FitConfig,
    notes: list[str],
    entered: Collection[str] | None = None,
) -> None:
    """Fill what the drawing leaves unfinished (user request 2026-11-16), every addition noted:
    an entrance when no door leads outside; a door from each room that cannot be reached to a
    reachable neighbour (circulation rooms first); a window in each habitable room without one."""
    tight = FitConfig(**{**cfg.__dict__, "margin": cfg.min_door_margin})

    def doors() -> list[tuple[str, str]]:
        return [
            (p.lo or "outside", p.hi or "outside")
            for p in pieces
            for _, _, kind, _ in p.openings
            if kind == "door"
        ]

    def rank(ref: str) -> int:
        t = rooms[ref].room.room_type
        return CIRCULATION.index(t) if t in CIRCULATION else len(CIRCULATION)

    def outside_door(ref: str) -> bool:
        return any(
            ref in (p.lo, p.hi) and p.exterior and k == "door"
            for p in pieces
            for *_, k, _ in p.openings
        )

    house = [r for r in rooms if rooms[r].room.room_type != RoomType.GARAGE]
    stairs = {r for r in rooms if rooms[r].room.room_type == RoomType.STAIRCASE}
    if entered is not None:
        stairs |= {r for r in entered if r in rooms} or set(
            sorted(house, key=lambda r: (rank(r), r))[:1]
        )
    # A plan with a stair may be an upper floor: it is entered by the stair, not a front door.
    if house and not stairs and not any(outside_door(r) for r in house):
        for ref in sorted(
            (r for r in house if rank(r) < len(CIRCULATION)), key=lambda r: (rank(r), r)
        ):
            ext = sorted(
                (p for p in pieces if p.exterior and ref in (p.lo, p.hi)), key=lambda p: -p.length
            )
            if any(_place(p, config.entrance_door[0], cfg, "door") for p in ext):
                notes.append(f"Entrance added to {rooms[ref].room.name}: none was drawn.")
                break
        else:
            _entrance_for_window(pieces, rooms, config, cfg, notes)

    while True:
        reach = {"outside", *stairs}
        changed = True
        while changed:
            changed = False
            for a, b in doors():
                if (a in reach) != (b in reach):
                    reach |= {a, b}
                    changed = True
        missing = sorted(r for r in rooms if r not in reach)
        if not missing:
            break
        progress = False
        for ref in missing:
            shared = [
                p
                for p in pieces
                if not p.exterior and ref in (p.lo, p.hi) and ({p.lo, p.hi} - {ref}) & reach
            ]
            shared.sort(key=lambda p: (rank(_other(p, ref)), -p.length))
            wet = rooms[ref].room.room_type in WET
            width = config.wet_room_door[0] if wet else config.interior_door[0]
            for p in shared:
                if _place(p, width, cfg, "door") or _place(p, width, tight, "door"):
                    other = rooms[_other(p, ref)].room.name
                    notes.append(
                        f"Door added between {rooms[ref].room.name} and {other}: the drawing "
                        "shows none, and every room needs a way in."
                    )
                    progress = True
                    break
            if progress:
                break
        if not progress:
            break

    for ref in sorted(rooms):
        q = rooms[ref]
        if q.room.room_type not in HABITABLE:
            continue
        ext = sorted(
            (p for p in pieces if p.exterior and ref in (p.lo, p.hi)), key=lambda p: -p.length
        )
        if any(k == "window" for p in ext for *_, k, _ in p.openings):
            continue
        if any(_place_window(p, cfg) for p in ext):
            notes.append(f"Window added to {q.room.name}: a habitable room needs daylight.")


def _draw(pieces: list[_Piece], rects: list[_Rect], config: LayoutConfig) -> Drawing:
    d = Drawing()
    ext_t, int_t = config.exterior_wall_thickness, config.interior_wall_thickness
    for p in pieces:
        t = ext_t if p.exterior else int_t
        gaps = sorted((a, b) for a, b, _, _ in p.openings)

        def line(u0: float, u1: float, off: float, p: _Piece = p) -> Segment:
            c = p.c + off
            return Segment(u0, c, u1, c) if p.orient == "h" else Segment(c, u0, c, u1)

        for off in (-t / 2, t / 2):
            u = p.a
            for a, b in gaps:
                if a > u:
                    d.segments.append(line(u, a, off))
                u = b
            if p.b > u:
                d.segments.append(line(u, p.b, off))
        for a, b, kind, hinge_a in p.openings:
            for u in (a, b):  # jamb caps across the wall
                d.segments.append(
                    Segment(u, p.c - t / 2, u, p.c + t / 2)
                    if p.orient == "h"
                    else Segment(p.c - t / 2, u, p.c + t / 2, u)
                )
            if kind == "window":
                for off in (-t / 2, 0.0, t / 2):
                    d.segments.append(line(a, b, off))
            else:
                hu = a if hinge_a else b
                cx, cy = (hu, p.c) if p.orient == "h" else (p.c, hu)
                d.arcs.append(Arc(cx, cy, b - a, 0.0, math.pi / 2))
    for q in (q for q in rects if q.main):
        d.texts.append(Text((q.x0 + q.x1) / 2, (q.y0 + q.y1) / 2, q.room.name))
    return d


def apply_room_types(plan: ImportedPlan, types: list[tuple[tuple[float, float], RoomType]]) -> None:
    """The AI's room types win over keyword guesses for the rooms it read (in place)."""
    fixed: set[str] = set()
    for i, room in enumerate(plan.rooms):
        poly = Polygon(room.polygon)
        for (cx, cy), room_type in types:
            if poly.contains(ShapelyPoint(cx, cy)):
                plan.rooms[i] = RecognizedRoom(room.key, room.polygon, room.name, room_type, True)
                fixed.add(room.name)
                break
    plan.warnings = [
        w
        for w in plan.warnings
        if not (w.code == "ROOM_TYPE_UNKNOWN" and any(w.message.startswith(f"{n}:") for n in fixed))
    ]
