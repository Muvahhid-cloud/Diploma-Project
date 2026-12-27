"""Drawing → ImportedPlan: deterministic floor-plan recognition (docs/plan-import.md §3).

Pure: the same drawing always gives the same plan; no I/O, no randomness, no AI. All geometry
comes from these rules — an AI may only ever add meaning (names) elsewhere.

1. Axis lines: drawing segments snapped to x/y within a small angle; others are reported.
2. Wall pieces: two parallel lines at a plausible wall thickness, with no line between them,
   form a wall piece over their common span (centerline + thickness).
3. Wall lines: pieces on one centerline joined; gaps of door/window width become openings.
   Thin pieces inside a gap (a window drawn as three lines) or lines hinted "window" mark a
   window; an arc centred at a gap end with a radius of about the gap width marks a door.
4. Junctions: wall ends are extended or trimmed onto the centerline of the wall they meet.
5. Rooms: the closed regions of the wall centerlines; a text inside names the room.
6. Exterior walls: those on the outer boundary of all rooms.
Everything that cannot be matched becomes a warning with its position — never a silent guess.
"""

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as ShapelyPoint
from shapely.ops import polygonize, unary_union

from app.modules.building.enums import RoomType
from app.modules.plan_import.domain.drawing import Arc, Drawing, Hint

Point = tuple[float, float]
Orient = Literal["h", "v"]


@dataclass(frozen=True)
class RecognizeConfig:
    """Recognition tolerances (not dimensional rules: those stay in the rules profile)."""

    axis_tolerance_deg: float = 2.0
    min_thickness: float = 0.05
    max_thickness: float = 0.6
    same_line: float = 0.02  # two lines closer than this are one line
    min_piece: float = 0.08
    min_opening: float = 0.4
    max_opening: float = 3.2
    thin_ratio: float = 0.75  # thinner than this x the wall: window glazing, not a wall
    door_radius_tolerance: float = 0.25  # relative to the opening width
    arc_reach: float = 0.2  # an arc centre this close to a gap end belongs to it
    junction_reach: float = 0.35  # how far a wall end may move to meet another wall
    min_room_area: float = 1.0
    garage_door_width: float = 2.2
    #: An empty gap (no door arc, no glazing) is a doorway — the CAD convention. Plans drawn
    #: from an AI reading set this off: there an empty stretch is open space, the wall ends.
    empty_gaps_are_doors: bool = True


@dataclass(frozen=True)
class RecognizedWall:
    key: str
    start: Point
    end: Point
    thickness: float
    exterior: bool


@dataclass(frozen=True)
class RecognizedOpening:
    key: str
    wall_key: str
    #: Distance from the wall start to the opening's near jamb, along the wall axis.
    offset: float
    width: float
    kind: Literal["door", "window"]
    #: Door hinge at the jamb nearer the wall start ("start") or the far one ("end").
    hinge: Literal["start", "end"] | None = None
    double: bool = False


@dataclass(frozen=True)
class RecognizedRoom:
    key: str
    polygon: list[Point]
    name: str
    room_type: RoomType
    labeled: bool


@dataclass(frozen=True)
class PlanWarning:
    code: str
    message: str
    at: Point | None = None


@dataclass
class ImportedPlan:
    walls: list[RecognizedWall] = field(default_factory=list)
    openings: list[RecognizedOpening] = field(default_factory=list)
    rooms: list[RecognizedRoom] = field(default_factory=list)
    warnings: list[PlanWarning] = field(default_factory=list)


# --- 1. axis lines ------------------------------------------------------------------------


@dataclass
class _Line:
    orient: Orient
    c: float  # the fixed coordinate (y for horizontal, x for vertical)
    a: float  # span start along the axis
    b: float  # span end
    hint: Hint | None


def _axis_lines(drawing: Drawing, cfg: RecognizeConfig, warnings: list[PlanWarning]) -> list[_Line]:
    tol = math.tan(math.radians(cfg.axis_tolerance_deg))
    out: list[_Line] = []
    for s in drawing.segments:
        if s.hint in ("door", "other"):
            continue
        dx, dy = s.x1 - s.x0, s.y1 - s.y0
        length = math.hypot(dx, dy)
        if length < 1e-3:
            continue
        if abs(dy) <= tol * abs(dx):
            out.append(_Line("h", (s.y0 + s.y1) / 2, min(s.x0, s.x1), max(s.x0, s.x1), s.hint))
        elif abs(dx) <= tol * abs(dy):
            out.append(_Line("v", (s.x0 + s.x1) / 2, min(s.y0, s.y1), max(s.y0, s.y1), s.hint))
        elif s.hint == "wall" or length >= 0.5:
            mid = ((s.x0 + s.x1) / 2, (s.y0 + s.y1) / 2)
            warnings.append(
                PlanWarning(
                    "LINE_NOT_ORTHOGONAL",
                    "A line is not horizontal or vertical; only rectilinear walls are imported.",
                    _round_pt(mid),
                )
            )
    return _merge_collinear(out, cfg)


def _merge_collinear(lines: list[_Line], cfg: RecognizeConfig) -> list[_Line]:
    """One line per drawn line: overlapping or touching pieces on the same coordinate joined."""
    out: list[_Line] = []
    for orient in ("h", "v"):
        same = sorted((ln for ln in lines if ln.orient == orient), key=lambda ln: (ln.c, ln.a))
        clusters: list[list[_Line]] = []
        for ln in same:
            if clusters and ln.c - clusters[-1][-1].c <= cfg.same_line:
                clusters[-1].append(ln)
            else:
                clusters.append([ln])
        for cluster in clusters:
            c = sum(ln.c for ln in cluster) / len(cluster)
            for hint in sorted({ln.hint or "" for ln in cluster}):
                spans = sorted((ln.a, ln.b) for ln in cluster if (ln.hint or "") == hint)
                a, b = spans[0]
                for na, nb in spans[1:]:
                    if na <= b + cfg.same_line:
                        b = max(b, nb)
                    else:
                        out.append(_Line(orient, c, a, b, hint or None))
                        a, b = na, nb
                out.append(_Line(orient, c, a, b, hint or None))
    return out


# --- 2. wall pieces -----------------------------------------------------------------------


@dataclass
class _Piece:
    orient: Orient
    c: float  # centerline
    t: float  # thickness
    a: float
    b: float
    window: bool  # drawn with "window" lines


def _subtract(
    span: tuple[float, float], cuts: Iterable[tuple[float, float]]
) -> list[tuple[float, float]]:
    parts = [span]
    for ca, cb in sorted(cuts):
        nxt: list[tuple[float, float]] = []
        for a, b in parts:
            if cb <= a or ca >= b:
                nxt.append((a, b))
                continue
            if ca > a:
                nxt.append((a, ca))
            if cb < b:
                nxt.append((cb, b))
        parts = nxt
    return parts


def _pieces(lines: list[_Line], cfg: RecognizeConfig) -> list[_Piece]:
    out: list[_Piece] = []
    for orient in ("h", "v"):
        same = sorted((ln for ln in lines if ln.orient == orient), key=lambda ln: (ln.c, ln.a))
        for i, lo in enumerate(same):
            for hi in same[i + 1 :]:
                gap = hi.c - lo.c
                if gap > cfg.max_thickness:
                    break
                if gap < cfg.min_thickness:
                    continue
                a, b = max(lo.a, hi.a), min(lo.b, hi.b)
                if b - a < cfg.min_piece:
                    continue
                # A wall is longer than it is thick. Lines that overlap by less than they lie
                # apart are jamb caps (two across a narrow opening, or one cap facing a wall
                # face across a corridor), not a wall. A short wall stub beside a door (face
                # lines longer than the wall is thick) is a wall.
                cap = cfg.max_thickness + cfg.same_line
                if b - a <= cap and gap >= (b - a) - cfg.same_line:
                    continue
                window = lo.hint == "window" or hi.hint == "window"
                between = [
                    (k.a, k.b)
                    for k in same
                    if lo.c + cfg.same_line < k.c < hi.c - cfg.same_line
                    and (k.hint == "window") == window
                ]
                for pa, pb in _subtract((a, b), between):
                    if pb - pa >= cfg.min_piece:
                        out.append(_Piece(orient, (lo.c + hi.c) / 2, gap, pa, pb, window))
    return out


# --- 3. wall lines and openings -----------------------------------------------------------


@dataclass
class _WallLine:
    orient: Orient
    c: float
    t: float
    a: float
    b: float
    gaps: list[tuple[float, float]] = field(default_factory=list)
    pieces: list[_Piece] = field(default_factory=list)


@dataclass
class _Gap:
    wall: _WallLine
    a: float
    b: float
    window: bool = False


def _occupied(thick: list[_Piece], p: _Piece, a: float, b: float, cfg: RecognizeConfig) -> bool:
    """Another wall (of another thickness) on this centerline stands in the gap: the wall ends
    there and the other one continues — the gap is no opening."""
    covered = 0.0
    for q in thick:
        if q.orient != p.orient or abs(q.t - p.t) <= 0.03:
            continue
        if abs(q.c - p.c) > cfg.same_line:  # same centerline (glazing halves sit off-centre)
            continue
        covered += max(0.0, min(b, q.b) - max(a, q.a))
    return covered >= cfg.min_piece


def _symbol(
    pieces: list[_Piece], arcs: list[Arc], w: "_WallLine", b: float, cfg: RecognizeConfig
) -> bool:
    """A door arc at a jamb or glazing inside the gap (w.b .. b) of wall line `w`."""
    a = w.b
    for p in pieces:
        if (
            p.orient == w.orient
            and abs(p.c - w.c) <= w.t / 2 + cfg.same_line
            and p.a >= a - cfg.same_line
            and p.b <= b + cfg.same_line
            and (p.window or p.t < cfg.thin_ratio * w.t)
        ):
            return True

    # One leaf as wide as the gap at either jamb, or two of half its width, one at each: the arc
    # of another door near this wall's end does not make the open space a door.
    def leaf(along: float, width: float) -> bool:
        cx, cy = _at(w, along)
        return any(
            abs(arc.r - width) <= cfg.door_radius_tolerance * width
            and math.hypot(arc.cx - cx, arc.cy - cy) <= cfg.arc_reach + w.t / 2
            for arc in arcs
        )

    gap = b - a
    return leaf(a, gap) or leaf(b, gap) or (leaf(a, gap / 2) and leaf(b, gap / 2))


def _wall_lines(
    pieces: list[_Piece],
    cfg: RecognizeConfig,
    warnings: list[PlanWarning],
    arcs: list[Arc] | None = None,
) -> tuple[list[_WallLine], list[_Gap]]:
    arcs = arcs or []
    thick = [p for p in pieces if not p.window]
    walls: list[_WallLine] = []
    for orient in ("h", "v"):
        same = sorted((p for p in thick if p.orient == orient), key=lambda p: (round(p.c, 3), p.a))
        groups: list[list[_Piece]] = []
        for p in same:
            for g in groups:
                ref = g[0]
                if abs(ref.c - p.c) <= cfg.same_line and abs(ref.t - p.t) <= 0.03:
                    g.append(p)
                    break
            else:
                groups.append([p])
        for g in groups:
            g.sort(key=lambda p: p.a)
            cur = _WallLine(orient, g[0].c, g[0].t, g[0].a, g[0].b, pieces=[g[0]])
            for p in g[1:]:
                cur.pieces.append(p)
                gap = p.a - cur.b
                if gap <= cfg.same_line:
                    cur.b = max(cur.b, p.b)
                elif gap < cfg.min_opening:
                    warnings.append(
                        PlanWarning(
                            "GAP_TOO_SMALL",
                            f"A {gap:.2f} m break in a wall is too narrow for an opening; "
                            "the wall is joined.",
                            _round_pt(_at(cur, (cur.b + p.a) / 2)),
                        )
                    )
                    cur.b = max(cur.b, p.b)
                elif (
                    gap <= cfg.max_opening
                    and not _occupied(thick, p, cur.b, p.a, cfg)
                    and (cfg.empty_gaps_are_doors or _symbol(pieces, arcs, cur, p.a, cfg))
                ):
                    cur.gaps.append((cur.b, p.a))
                    cur.b = max(cur.b, p.b)
                else:
                    cur.pieces.pop()
                    walls.append(cur)
                    cur = _WallLine(orient, p.c, p.t, p.a, p.b, pieces=[p])
            walls.append(cur)

    # Thin pieces (glazing lines) inside a wall's gap mark that gap as a window; others are
    # thin walls of their own (a light partition).
    gaps = [_Gap(w, a, b) for w in walls for a, b in w.gaps]
    glazing: set[int] = set()
    for p in pieces:
        host = next(
            (
                gp
                for gp in gaps
                if gp.wall.orient == p.orient
                and abs(p.c - gp.wall.c) <= gp.wall.t / 2 + cfg.same_line
                and p.a >= gp.a - cfg.same_line
                and p.b <= gp.b + cfg.same_line
                and (p.window or p.t < cfg.thin_ratio * gp.wall.t)
            ),
            None,
        )
        if host is not None:
            host.window = True
            glazing.add(id(p))
        elif p.window:
            warnings.append(
                PlanWarning(
                    "WINDOW_OUTSIDE_WALL",
                    "Window lines were found that do not sit in a wall opening.",
                    _round_pt(_at(_WallLine(p.orient, p.c, p.t, p.a, p.b), (p.a + p.b) / 2)),
                )
            )
    # Wall lines made only of glazing pieces are part of a window, not walls.
    walls = [w for w in walls if any(id(p) not in glazing for p in w.pieces)]
    kept = {id(w) for w in walls}
    gaps = [gp for gp in gaps if id(gp.wall) in kept]
    return walls, gaps


def _at(w: _WallLine, along: float) -> Point:
    return (along, w.c) if w.orient == "h" else (w.c, along)


# --- 4. junctions -------------------------------------------------------------------------


def _join(walls: list[_WallLine], cfg: RecognizeConfig) -> None:
    """Move each wall end onto the centerline of a perpendicular wall it meets (L, T)."""
    for w in walls:
        for end in ("a", "b"):
            e = getattr(w, end)
            best: tuple[float, float] | None = None  # (distance, new coordinate)
            for v in walls:
                if v.orient == w.orient:
                    continue
                reach = v.t / 2 + cfg.junction_reach
                if not (v.a - reach <= w.c <= v.b + reach):
                    continue
                d = abs(e - v.c)
                if d <= reach and (best is None or d < best[0]):
                    best = (d, v.c)
            if best is not None:
                setattr(w, end, best[1])
    # A wall end that now lies beyond a perpendicular wall's span stretches that wall (corner).
    for w in walls:
        for v in walls:
            if v.orient == w.orient:
                continue
            for tip in (w.a, w.b):
                if abs(tip - v.c) > 1e-6:
                    continue
                reach = v.t / 2 + cfg.junction_reach
                if v.a - reach <= w.c < v.a:
                    v.a = w.c
                elif v.b < w.c <= v.b + reach:
                    v.b = w.c


def _trim_collinear(walls: list[_WallLine], cfg: RecognizeConfig) -> None:
    """Walls on one centerline (e.g. an exterior wall continued by an interior one) may have been
    stretched into each other at a junction: the thinner one ends where the thicker one starts."""
    for w in walls:
        for v in walls:
            if v is w or v.orient != w.orient or abs(v.c - w.c) > cfg.same_line:
                continue
            if (v.t, -v.a, -v.b) > (w.t, -w.a, -w.b):  # thicker wins; ties by position
                if w.a < v.a < w.b <= v.b:
                    w.b = v.a
                elif v.a <= w.a < v.b < w.b:
                    w.a = v.b


# --- 5. rooms -----------------------------------------------------------------------------

# Room words (English and Russian: the primary region is Kazakhstan). First match wins; the
# combined kitchen-living is checked before its parts.
_ROOM_WORDS: list[tuple[str, RoomType]] = [
    (r"kitchen.*living|living.*kitchen|кухня.*гостин|гостин.*кухн", RoomType.OPEN_KITCHEN_LIVING),
    (r"en.?suite", RoomType.EN_SUITE),
    (r"\bw\.?c\b|toilet|туалет|уборн", RoomType.WC),
    (r"bath|shower|ванн|санузел|с/у|душ", RoomType.BATHROOM),  # noqa: RUF001
    (r"bed|master|спальн|детск|гостев", RoomType.BEDROOM),
    (r"kitchen|\bkit\b|кухн", RoomType.KITCHEN),
    (r"living|lounge|sitting|family|гостин|зал", RoomType.LIVING),
    (r"dining|столов", RoomType.DINING),
    (r"stair|лестниц", RoomType.STAIRCASE),
    (r"corridor|passage|коридор", RoomType.CORRIDOR),
    (r"entr|foyer|lobby|vestibule|прихож|тамбур", RoomType.ENTRANCE),
    (r"hall|холл", RoomType.HALL),
    (r"garage|гараж", RoomType.GARAGE),
    (r"study|office|кабинет", RoomType.STUDY),
    (r"laundry|прачечн|постироч", RoomType.LAUNDRY),
    (r"utility|подсоб|хозяйствен|хоз\.|мастерск|workshop", RoomType.UTILITY),
    (r"closet|wardrobe|dressing|гардероб", RoomType.WALK_IN_CLOSET),
    (r"stor|pantry|кладов", RoomType.STORAGE),
    (r"plant|boiler|котельн|техническ|топочн", RoomType.PLANT_ROOM),
    (r"balcon|балкон|лоджи", RoomType.BALCONY),
    (r"terrace|patio|террас|веранд|крыльц|porch", RoomType.TERRACE),
]
_NUMBER_ONLY = re.compile(r"^[\s\d.,]+(m2|m²|м2|м²|sq\.?\s*m)?\s*$", re.IGNORECASE)


def room_type_of(text: str) -> RoomType | None:
    low = text.lower()
    for pattern, room_type in _ROOM_WORDS:
        if re.search(pattern, low):
            return room_type
    return None


def _rooms(
    walls: list[_WallLine],
    drawing: Drawing,
    cfg: RecognizeConfig,
    warnings: list[PlanWarning],
) -> tuple[list[RecognizedRoom], Polygon | None]:
    if not walls:
        return [], None
    lines = [LineString([_at(w, w.a), _at(w, w.b)]) for w in walls if w.b - w.a > 1e-6]
    faces = [p for p in polygonize(unary_union(lines)) if p.area >= cfg.min_room_area]
    if not faces:
        warnings.append(PlanWarning("NO_ROOMS", "No closed rooms were found in the drawing."))
        return [], None
    faces.sort(
        key=lambda p: (round(p.representative_point().y, 3), round(p.representative_point().x, 3))
    )
    rooms: list[RecognizedRoom] = []
    for i, face in enumerate(faces, start=1):
        labels = [t.text.strip() for t in drawing.texts if face.contains(ShapelyPoint(t.x, t.y))]
        names = [t for t in labels if t and not _NUMBER_ONLY.match(t)]
        typed = [(t, room_type_of(t)) for t in names]
        match = next(((t, rt) for t, rt in typed if rt is not None), None)
        ring = [(round(x, 3), round(y, 3)) for x, y in list(face.exterior.coords)[:-1]]
        if match is not None:
            rooms.append(RecognizedRoom(f"r{i}", _ccw(ring), match[0], match[1], True))
            continue
        name = names[0] if names else f"Room {i}"
        pt = face.representative_point()
        warnings.append(
            PlanWarning(
                "ROOM_UNLABELED" if not names else "ROOM_TYPE_UNKNOWN",
                f"{name}: no known room name was found; set the room type in the review.",
                (round(pt.x, 3), round(pt.y, 3)),
            )
        )
        rooms.append(RecognizedRoom(f"r{i}", _ccw(ring), name, RoomType.HALL, False))
    outline = unary_union(faces)
    return rooms, outline if isinstance(outline, Polygon) else None


def _ccw(ring: list[Point]) -> list[Point]:
    area2 = sum(
        ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
        for i in range(len(ring))
    )
    return ring if area2 > 0 else list(reversed(ring))


# --- 6. openings, exterior and assembly ---------------------------------------------------


def _door_arcs(gap: _Gap, arcs: list[Arc], cfg: RecognizeConfig) -> tuple[str | None, bool]:
    """Hinge side ("start"/"end") of a door drawn at this gap, and whether it is a double door."""
    width = gap.b - gap.a
    w = gap.wall
    hits: list[str] = []
    for arc in arcs:
        if arc.hint == "window":
            continue
        for side, along in (("start", gap.a), ("end", gap.b)):
            cx, cy = _at(w, along)
            if math.hypot(arc.cx - cx, arc.cy - cy) > cfg.arc_reach + w.t / 2:
                continue
            for target in (width, width / 2):
                if abs(arc.r - target) <= cfg.door_radius_tolerance * target:
                    hits.append(f"{side}:{'single' if target == width else 'half'}")
                    break
    if any(h.endswith(":half") for h in hits) and {h.split(":")[0] for h in hits} == {
        "start",
        "end",
    }:
        return "start", True
    for h in hits:
        if h.endswith(":single"):
            return h.split(":")[0], False
    return None, False


def recognize(drawing: Drawing, cfg: RecognizeConfig | None = None) -> ImportedPlan:
    cfg = cfg or RecognizeConfig()
    warnings: list[PlanWarning] = []
    lines = _axis_lines(drawing, cfg, warnings)
    pieces = _pieces(lines, cfg)
    walls, gaps = _wall_lines(pieces, cfg, warnings, drawing.arcs)
    if not walls:
        warnings.append(PlanWarning("NO_WALLS", "No walls (pairs of parallel lines) were found."))
        return ImportedPlan(warnings=warnings)
    # Opening positions are kept relative to their wall's start before junctions move ends.
    for w in walls:
        w.gaps = [(a - w.a, b - w.a) for a, b in w.gaps]
    starts = {id(w): w.a for w in walls}
    _join(walls, cfg)
    _trim_collinear(walls, cfg)
    # Junctions can collapse a stub to nothing: drop it with its openings.
    gone = {id(w) for w in walls if w.b - w.a < cfg.min_piece}
    walls = [w for w in walls if id(w) not in gone]
    gaps = [gp for gp in gaps if id(gp.wall) not in gone]
    rooms, outline = _rooms(walls, drawing, cfg, warnings)

    walls.sort(key=lambda w: (w.orient, round(w.c, 3), round(w.a, 3)))
    out_walls: list[RecognizedWall] = []
    keys: dict[int, str] = {}
    for i, w in enumerate(walls, start=1):
        key = f"w{i}"
        keys[id(w)] = key
        start, end = _at(w, w.a), _at(w, w.b)
        exterior = False
        if outline is not None:
            mid = ShapelyPoint(*_at(w, (w.a + w.b) / 2))
            exterior = outline.exterior.distance(mid) <= cfg.same_line * 2
        out_walls.append(
            RecognizedWall(key, _round_pt(start), _round_pt(end), _even(w.t), exterior)
        )

    exterior_of = {r.key: r.exterior for r in out_walls}
    out_openings: list[RecognizedOpening] = []
    n = 0
    for gp in sorted(gaps, key=lambda g: (keys[id(g.wall)], g.a)):
        w = gp.wall
        shift = starts[id(w)] - w.a  # the wall start moved by the junction
        a, b = gp.a - starts[id(w)], gp.b - starts[id(w)]
        offset = round(a + shift, 3)
        width = round(b - a, 3)
        n += 1
        key = f"o{n}"
        if gp.window:
            out_openings.append(RecognizedOpening(key, keys[id(w)], offset, width, "window"))
            continue
        hinge, double = _door_arcs(gp, drawing.arcs, cfg)
        if hinge is None:
            warnings.append(
                PlanWarning(
                    "OPENING_WITHOUT_SYMBOL",
                    "An opening without a door or window symbol is imported as a door.",
                    _round_pt(_at(w, (gp.a + gp.b) / 2)),
                )
            )
        out_openings.append(
            RecognizedOpening(
                key,
                keys[id(w)],
                offset,
                width,
                "door",
                hinge="start" if hinge is None else hinge,  # type: ignore[arg-type]
                double=double,
            )
        )
    if not any(o.kind == "door" and exterior_of[o.wall_key] for o in out_openings) and rooms:
        warnings.append(
            PlanWarning("NO_ENTRANCE", "No door was found in an exterior wall (no entrance).")
        )
    return ImportedPlan(out_walls, out_openings, rooms, warnings)


def _even(thickness: float) -> float:
    """An even number of millimetres: both faces of the wall then lie on whole ones."""
    return round(2 * round(thickness / 2, 3), 3)


def _round_pt(p: Point) -> Point:
    return (round(p[0], 3), round(p[1], 3))
