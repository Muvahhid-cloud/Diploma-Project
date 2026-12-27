"""What our own recognizer found on a floor plan → the import's reading (docs/recognizer.md, R4).

`plan_map.py` works on pixels and knows no app types (the training programs share it); this module
turns its result into the same `ImportReading` an AI reading gives, so everything after it (fit,
recognise, build, checks, review) is one path. Rooms are called what the drawing calls them
(`plan_texts.py`), else after their furniture; the size comes from the written areas, else from
the doors and rooms (`FoundPlan.metre`)."""

import math
import re
from collections.abc import Mapping, Sequence
from typing import get_args

import numpy as np
from numpy.typing import NDArray

from app.modules.building.enums import RoomType
from app.modules.layout.config import LayoutConfig
from app.modules.plan_import.domain.plan_map import (
    FoundOpening,
    FoundPlan,
    Names,
    find_plan,
    find_things,
    ink_of,
)
from app.modules.plan_import.domain.plan_texts import (
    PlanText,
    Written,
    names_at,
    size_from_areas,
    with_listed,
    written_in,
)
from app.modules.plan_import.domain.reading import (
    Box,
    PlanReading,
    ReadDoor,
    ReadRoom,
    ReadWindow,
    Side,
)
from app.modules.plan_import.domain.sheet import (
    DrawnOpening,
    ImportReading,
    SheetPlan,
    SheetReading,
    SheetView,
)
from app.modules.plan_import.domain.things import (
    KITCHENS,
    ROOM_NAMES,
    Seen,
    What,
    by_room,
    room_type,
    storeys,
    that_fit,
    with_room_types,
    with_wash_stands,
)

WHOLE = Box(x0=0, y0=0, x1=1, y1=1)
SURE_COUNTER = 3.0  # m: a counter this long is a kitchen, whatever the room is called
HALL_DOORS = 3  # a room this many others open into is a hall
SURE_AREAS = 3  # this many written areas give the size of a plan
SMALLEST_BOX = 0.011  # `Box` takes nothing thinner


def _box(b: tuple[float, float, float, float]) -> Box | None:
    if min(b[2] - b[0], b[3] - b[1]) < SMALLEST_BOX:
        return None
    return Box(x0=b[0], y0=b[1], x1=b[2], y1=b[3])


def _boxes(found: FoundPlan) -> dict[str, list[Box]]:
    boxes = {r.ref: [b for v in r.boxes if (b := _box(v)) is not None] for r in found.rooms}
    return {ref: bs for ref, bs in boxes.items() if bs}


def _room(ref: str, box: Box, text: Written | None) -> ReadRoom:
    if text is None or text.name is None:
        return ReadRoom(ref=ref, name=f"Room {ref[1:]}", box=box)
    return ReadRoom(ref=ref, name=text.name, room_type=text.room_type, box=box)


def _numbered(reading: PlanReading) -> PlanReading:
    """Rooms of one name get numbers: furniture finds its room by name."""
    taken: set[str] = set()
    rooms = []
    for r in reading.rooms:
        name, n = r.name, 2
        while name in taken:
            name, n = f"{r.name} {n}", n + 1
        taken.add(name)
        rooms.append(r.model_copy(update={"name": name}))
    return reading.model_copy(update={"rooms": rooms})


def plan_of(
    parts: Names,
    things: Names | None,
    texts: Sequence[PlanText] = (),
    grey: NDArray[np.float32] | None = None,
    numbers: Sequence[tuple[int, tuple[float, float, float, float]]] = (),
    *,
    view: str = "V1",
    crop: Box = WHOLE,
) -> SheetPlan:
    """One floor plan from the names of its pixels (PLAN_PARTS, and THINGS when they were read)
    and the texts written on it. `grey`: how bright its pixels are (0..1), to leave out things
    that are not drawn. `numbers`: the room numbers on it and where they stand."""
    marks = names_at(texts)
    found = find_plan(parts, marks=marks)
    boxes = _boxes(found)
    if numbers:  # rooms named by a list beside the plan
        texts = with_listed(texts, numbers, boxes)
        marks = names_at(texts)
        found = find_plan(parts, marks=marks)
        boxes = _boxes(found)
    written = written_in(texts, boxes)
    if found.metre is not None:
        floors = {r.ref: r.floor for r in found.rooms}
        exact = size_from_areas(written, floors, found.metre)
        if exact is not None:  # the walls are joined by distances in metres: once more
            found = find_plan(parts, exact, marks)
            boxes = _boxes(found)
            written = written_in(texts, boxes)
    scale = found.metre
    rooms = [_room(ref, bs[0], written.get(ref)) for ref, bs in boxes.items()]
    sides = get_args(Side)

    def kept(openings: list[FoundOpening]) -> list[FoundOpening]:
        known = {*boxes, "outside", *sides}
        return [o for o in openings if o.room in boxes and o.other in known]

    doors, windows = kept(found.doors), kept(found.windows)
    reading = PlanReading(
        is_floor_plan=bool(rooms),
        rooms=rooms,
        doors=[ReadDoor(a=a, b=b) for a, b in sorted({(d.room, d.other) for d in doors})][:80],
        windows=[
            ReadWindow(room=room, side=side)
            for room, side in sorted(
                {(w.room, s) for w in windows for s in sides if s == w.other},
            )
        ][:80],
    )
    more = {ref: bs[1:] for ref, bs in boxes.items() if len(bs) > 1}
    kinds = get_args(What)
    ink = None if grey is None else ink_of(grey, [t.box for t in texts if t.is_words])
    seen = (
        [
            Seen(what, t.box)
            for t in find_things(things, scale, ink)
            for what in kinds
            if what == t.what
        ]
        if things is not None
        else []
    )
    across = parts.shape[1] / scale if scale else 0.0
    seen = that_fit(seen, reading, more)
    typed = with_room_types(reading, seen, more)
    guessed = [
        r.ref
        for r, t in zip(reading.rooms, typed.rooms, strict=True)
        if r.room_type is None and t.room_type is not None
    ]
    seen = with_wash_stands(seen, typed, more)
    return SheetPlan(
        view=view,
        crop=crop,
        reading=_numbered(typed),
        guessed=guessed,
        more_boxes=more,
        openings=[
            DrawnOpening(room=o.room, other=o.other, x=o.x, y=o.y, width=o.width)
            for o in (*doors, *windows)[:200]
        ],
        seen=seen[:400],
        width_m=across if 1 < across <= 200 else None,
        outer_wall=min(0.2, found.outer_wall / parts.shape[1]) if found.outer_wall else None,
        stairs=[b for s in found.stairs if (b := _box(s)) is not None],
    )


def one_scale(plans: Sequence[SheetPlan], areas: Mapping[str, int]) -> list[SheetPlan]:
    """The plans of one house on one page are drawn at one scale: that of the plans with written
    room areas (`areas`: how many, by view), else the middle of what each plan says."""
    each = {
        p.view: p.width_m / (p.crop.x1 - p.crop.x0) for p in plans if p.width_m and p.reading.rooms
    }
    sure = [page for view, page in each.items() if areas.get(view, 0) >= SURE_AREAS]
    said = sure or list(each.values())
    if len(each) < 2:
        return list(plans)
    page = math.exp(sum(math.log(v) for v in said) / len(said))
    return [
        p.model_copy(update={"width_m": page * (p.crop.x1 - p.crop.x0)}) if p.view in each else p
        for p in plans
    ]


def _floors(plans: Sequence[SheetPlan], written: Sequence[int | None]) -> list[int]:
    """The storey of each plan: as their titles say when all have one, else as they look."""
    if len(set(written)) == len(plans) and None not in written:
        order = sorted(w for w in written if w is not None)
        return [order.index(w) for w in written if w is not None]
    return storeys([(p.reading, p.seen) for p in plans])


def wall_config(
    plans: Sequence[SheetPlan], lowest: float, highest: float, config: LayoutConfig
) -> LayoutConfig:
    """The layout numbers with the outer walls as thick as the plans of a house draw them (the
    first plan that shows it). Outside `lowest`..`highest` (the rules profile's range) the
    reading is taken for a mistake and the usual thickness stays."""
    for p in plans:
        thick = round(p.outer_wall * p.width_m, 2) if p.outer_wall and p.width_m else 0.0
        if lowest <= thick <= highest:
            return config.model_copy(update={"exterior_wall_thickness": thick})
    return config


def _one_kitchen(
    plans: Sequence[SheetPlan], levels: Sequence[int | None], tall: float
) -> list[SheetPlan]:
    """A house has one kitchen: a bed or a wash-stand can look like another. A written kitchen is
    one; else, on the lowest floor that has any, the room where people eat or sit, then the one
    with the longest counter. Other rooms
    *guessed* to be a kitchen lose the counters and are what their other things say."""
    things = [by_room(p.reading, p.seen, p.more_boxes) for p in plans]

    def counter(n: int, ref: str) -> float:
        wide, c = plans[n].width_m or 1.0, plans[n].crop
        high = wide * tall * (c.y1 - c.y0) / (c.x1 - c.x0)
        boxes = [s.box for s in things[n][ref] if s.what == "kitchen"]
        return sum(max((b[2] - b[0]) * wide, (b[3] - b[1]) * high) for b in boxes)

    rooms = [(n, r) for n, p in enumerate(plans) for r in p.reading.rooms]
    maybe = [(n, r) for n, r in rooms if r.ref in plans[n].guessed and r.room_type in KITCHENS]
    if not maybe:
        return list(plans)
    written = any(r.room_type in KITCHENS and r.ref not in plans[n].guessed for n, r in rooms)
    # A room called something else can hold the kitchen too ("Dining room" with a long counter).
    low = min(levels[n] or 0 for n, _ in maybe)
    below = [
        (n, r) for n, r in rooms if (levels[n] or 0) < low and counter(n, r.ref) >= SURE_COUNTER
    ]

    def lives(n: int, ref: str) -> bool:
        """People eat or sit there: such a room is the kitchen before one with a longer counter,
        which may be a row of cupboards."""
        kinds = [s.what for s in things[n][ref]]
        return "sofa" in kinds or ("table" in kinds and kinds.count("chair") >= 2)

    first = min(
        below or maybe,
        key=lambda c: (
            levels[c[0]] or 0,
            not lives(c[0], c[1].ref),
            -counter(c[0], c[1].ref),
            c[0],
            c[1].ref,
        ),
    )
    out = list(plans)
    for n, r in maybe:
        if not written and (n, r.ref) == (first[0], first[1].ref):
            continue
        gone = [s for s in things[n][r.ref] if s.what == "kitchen"]
        kind = room_type([s for s in things[n][r.ref] if s.what != "kitchen"])
        guess = {ROOM_NAMES[k] for k in KITCHENS}
        mine = re.sub(r" \d+$", "", r.name) not in guess  # a written name that says no use
        name = r.name if mine else ROOM_NAMES[kind] if kind else f"Room {r.ref[1:]}"
        changed = r.model_copy(update={"room_type": kind, "name": name})
        now = out[n]
        listed = [changed if q.ref == r.ref else q for q in now.reading.rooms]
        out[n] = now.model_copy(
            update={
                "reading": _numbered(now.reading.model_copy(update={"rooms": listed})),
                "seen": [s for s in now.seen if s not in gone],
            }
        )
    return out


def _with_halls(plan: SheetPlan) -> SheetPlan:
    """A room of no known use that several other rooms open into is the hall of its floor (what
    is written on it stays its name)."""
    beside: dict[str, set[str]] = {}
    for d in plan.reading.doors:
        for a, b in ((d.a, d.b), (d.b, d.a)):
            if b != "outside":
                beside.setdefault(a, set()).add(b)
    rooms, halls = [], []
    for r in plan.reading.rooms:
        if r.room_type is None and len(beside.get(r.ref, ())) >= HALL_DOORS:
            unnamed = re.fullmatch(r"Room \d+", r.name) is not None
            name = "Hall" if unnamed else r.name
            r = r.model_copy(update={"room_type": RoomType.HALL, "name": name})
            halls.append(r.ref)
        rooms.append(r)
    if not halls:
        return plan
    reading = _numbered(plan.reading.model_copy(update={"rooms": rooms}))
    return plan.model_copy(update={"reading": reading, "guessed": [*plan.guessed, *halls]})


def reading_of(
    plans: Sequence[SheetPlan],
    written: Mapping[str, int | None] | None = None,
    tall: float = 1.0,
) -> ImportReading:
    """The import's reading of a page with these floor plans of one house. `written`: the floor
    that the title of a view names, by view ref (`plan_texts.floor_written`). `tall`: height /
    width of the page's picture."""
    plans = [p for p in plans if p.reading.rooms]
    if not plans:
        return ImportReading(sheet=SheetReading(is_architectural=False))
    titles = [(written or {}).get(p.view) for p in plans]
    levels = _floors(plans, titles) if len(plans) > 1 else [None]
    plans = [_with_halls(p) for p in _one_kitchen(plans, levels, tall)]
    views = [
        SheetView(
            ref=p.view, kind="floor_plan", box=p.crop, summary="A floor plan.", storey_index=level
        )
        for p, level in zip(plans, levels, strict=True)
    ]
    rooms = [r for p in plans for r in p.reading.rooms]
    unnamed = sum(r.room_type is None for r in rooms)
    named = sum(r.name != f"Room {r.ref[1:]}" for r in rooms)
    notes = [
        "Read by BuildAI's own plan reader, without an AI service. Room names come from the texts "
        f"on the drawing or from the furniture ({named} of {len(rooms)} rooms). Check "
        "the measurements."
    ]
    if unnamed:
        notes.append(f"{unnamed} room(s) have no known use yet; name them after the import.")
    if len(plans) > 1:
        notes.append(
            f"{len(plans)} floor plans were found. Which floor each one shows comes from the "
            "titles, or from the furniture and doors."
        )
    return ImportReading(
        sheet=SheetReading(is_architectural=True, views=views), plans=plans, notes=notes
    )


def has_furniture(plan: SheetPlan) -> bool:
    return any(s.what != "car" for s in plan.seen)
