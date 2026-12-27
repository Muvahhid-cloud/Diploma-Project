"""The names and areas written in the rooms of a floor plan (docs/recognizer.md, "Floor plans").

A text reader gives every line of the drawing with its place, once per language it knows. Here
the lines go to the rooms they stand in: the written name is the room's name, and the written
areas give the true size of the house. Pure and deterministic."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from app.modules.building.enums import RoomType
from app.modules.plan_import.domain.reading import Box
from app.modules.plan_import.domain.recognize import room_type_of

_AREA = re.compile(r"^\s*(\d{1,3})[.,](\d{1,2})(?!\d)\s*\S{0,3}\s*$")
_WORD = re.compile(r"[^\W\d_]{4,}")
#: The Russian short word for a bathroom is easily misread; it counts only beside an area.
_BATHROOM = re.compile(r"^[cс]\s?[/\\|]?\s?[уyоo]$", re.IGNORECASE)  # noqa: RUF001
AREAS = (1.0, 150.0)  # m2: what a written room area can be


@dataclass(frozen=True)
class PlanText:
    """One line of text as read in one language; its box in picture fractions."""

    text: str
    box: tuple[float, float, float, float]
    language: str

    @property
    def centre(self) -> tuple[float, float]:
        return (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2

    @property
    def area_m2(self) -> float | None:
        found = _AREA.match(self.text)
        value = float(f"{found[1]}.{found[2]}") if found else 0.0
        return value if AREAS[0] <= value <= AREAS[1] else None

    @property
    def is_words(self) -> bool:
        """Letters or an area, not a few strokes of furniture read as signs."""
        return sum(c.isalpha() for c in self.text) >= 3 or self.area_m2 is not None


@dataclass(frozen=True)
class Written:
    """What is written in one room."""

    name: str | None
    room_type: RoomType | None
    area_m2: float | None  # all of it: a room can hold a kitchen and a living area


# --- the list of rooms beside a plan ----------------------------------------------------------

#: Room names as lists beside a plan write them; what was read badly is matched with these.
_LISTED = (
    *("Холл", "Коридор", "Тамбур", "Прихожая", "Гостиная", "Кухня", "Кухня-столовая", "Столовая"),
    *("Кухня-гостиная", "Спальня", "Детская", "Гостевая", "Санузел", "Ванная", "Туалет", "Душевая"),
    *("Кабинет", "Гардероб", "Гараж", "Терраса", "Крыльцо", "Балкон", "Лоджия", "Топочная"),  # noqa: RUF001
    *("Котельная", "Кладовая", "Мастерская", "Лестница", "Второй свет", "Хоз. помещение"),
    *("Прачечная", "Постирочная", "Hall", "Corridor", "Entrance", "Living room", "Kitchen"),
    *("Dining room", "Bedroom", "Master bedroom", "Bathroom", "Toilet", "Office", "Study"),
    *("Garage", "Terrace", "Balcony", "Porch", "Storage", "Laundry", "Utility", "Closet"),
    *("Pantry", "Boiler room", "Staircase", "Foyer", "Family room", "Workshop"),
)
_ROW = re.compile(r"^\W*(\d{1,2})\s*[.,):\s]\s*[^\W\d_]{2,}")
_LEAD = re.compile(r"^[\W\d_]*(?:[^\W\d_]\s*[.,)]\s*)?")
LIST_WIDE = 0.3  # names and areas of a list stand within this share of the picture
SAME_WORD = 0.62  # how alike a badly read word and a room name must be


@dataclass(frozen=True)
class Listed:
    """One row of the list: "7. Гостиная 20.67"."""

    name: str | None
    area_m2: float | None


def _listed_name(text: str) -> tuple[float, str] | None:
    word = _LEAD.sub("", text).strip(" .,:;'\"")
    if len(word) < 3:
        return None
    alike, name = max((SequenceMatcher(None, word.lower(), n.lower()).ratio(), n) for n in _LISTED)
    return (alike, name) if alike >= SAME_WORD else None


def list_region(texts: Sequence[PlanText]) -> tuple[float, float, float, float] | None:
    """Where the numbered list stands, with a row of space around: small letters, read again
    from closer."""
    rows = [t.box for t in texts if _ROW.match(t.text)]
    if len(rows) < 3:
        return None
    left = sorted(b[0] for b in rows)[len(rows) // 2]
    rows = [b for b in rows if abs(b[0] - left) < 0.02]
    top, low = min(b[1] for b in rows), max(b[3] for b in rows)
    space = max(0.05, 0.4 * (low - top))
    return max(0.0, left - 0.02), max(0.0, top - space), 1.0, min(1.0, low + space)


def room_list(texts: Sequence[PlanText]) -> tuple[dict[int, Listed], list[PlanText]]:
    """The numbered list of rooms beside a plan, by number, and the texts it is written with. Its
    rows stand at one distance: that gives the number of a row whose own number was not read."""
    rows = [(t, int(m[1])) for t in texts if (m := _ROW.match(t.text))]
    if len({n for _, n in rows}) < 3:
        return {}, []
    left = sorted(t.box[0] for t, _ in rows)[len(rows) // 2]
    rows = [(t, n) for t, n in rows if abs(t.box[0] - left) < 0.02]
    steps = sorted(
        (b.centre[1] - a.centre[1]) / (n - m)
        for a, m in rows
        for b, n in rows
        if n > m and b.centre[1] > a.centre[1]
    )
    if not steps:
        return {}, []
    step = steps[len(steps) // 2]
    firsts = sorted(t.centre[1] - n * step for t, n in rows)
    zero = firsts[len(firsts) // 2]  # where a row 0 would stand
    names: dict[int, tuple[float, str]] = {}
    areas: dict[int, float] = {}
    own: list[PlanText] = []
    for t in texts:
        exact = (t.centre[1] - zero) / step
        n = round(exact)
        if abs(exact - n) >= 0.35 or not 1 <= n <= 40 or not -0.03 < t.box[0] - left < LIST_WIDE:
            continue
        own.append(t)
        if t.area_m2 is not None:
            areas.setdefault(n, t.area_m2)
        elif t.box[0] < left + 0.06 and (found := _listed_name(t.text)) is not None:
            names[n] = max(names.get(n, found), found)
    listed = {
        n: Listed(names[n][1] if n in names else None, areas.get(n))
        for n in sorted({*names, *areas})
    }
    return listed, own


def with_listed(
    texts: Sequence[PlanText],
    numbers: Sequence[tuple[int, tuple[float, float, float, float]]],
    boxes: Mapping[str, Sequence[Box]],
) -> list[PlanText]:
    """The texts of a plan whose rooms carry numbers: each number becomes the name and the area
    its row in the list gives."""
    listed, own = room_list(texts)
    texts = [t for t in texts if t not in own]  # the list itself names no room
    inside = [(n, b) for n, b in numbers if n in listed and _room_of(_mid(b), boxes) is not None]
    if len({n for n, _ in inside}) < 3:
        return list(texts)
    # A line of furniture can look like a digit: where a room shows several numbers, one that
    # also stands in another room is dropped.
    rooms = [(n, _room_of(_mid(b), boxes)) for n, b in inside]
    inside = [
        (n, b)
        for (n, b), (_, room) in zip(inside, rooms, strict=True)
        if not any(r == room and m != n for m, r in rooms)
        or not any(m == n and r != room for m, r in rooms)
    ]
    out = [t for t in texts if t.area_m2 is None or _room_of(t.centre, boxes) is None]
    for n, b in inside:
        high = b[3] - b[1]
        name, area = listed[n].name, listed[n].area_m2
        if name is not None:
            out += [
                PlanText(name, b, language) for language in {t.language for t in (*texts, *own)}
            ]
        if area is not None and sum(m == n for m, _ in inside) == 1:
            below = (b[0], b[1] + 1.2 * high, b[2], b[3] + 1.2 * high)
            out.append(PlanText(f"{area:.2f}", below, own[0].language))
    return out


def _mid(b: tuple[float, float, float, float]) -> tuple[float, float]:
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def names_at(texts: Sequence[PlanText]) -> list[tuple[float, float]]:
    """Where room names and areas are written: every room has its own."""
    language = _language(texts)
    return [
        t.centre
        for t in texts
        if t.area_m2 is not None or (t.language == language and room_type_of(put_right(t.text)))
    ]


#: Words of room names beside those of `_LISTED`: a badly read word is put right with these.
_WORDS = frozenset(
    word
    for name in (
        *_LISTED,
        *("Double garage", "Grand foyer", "Walk-in closet", "Walk-in pantry", "Guest bedroom"),
        *("Primary bedroom", "Luxury suite", "Designer kitchen", "Family lounge", "Home office"),
        *("Shared bathroom", "Full bathroom", "Laundry closet", "Mudroom", "Entry", "Stairs"),
        *("Covered terrace", "Reading nook", "Drawing room", "Lobby", "Dressing", "Living area"),
    )
    for word in re.split(r"[\s-]+", name.lower())
    if len(word) >= 5
)
SAME_LETTERS = 0.75  # how alike a badly read word of a room name must be


def put_right(text: str) -> str:
    """A room name with its badly read words put right ("Bedrcorn 1" -> "Bedroom 1"); words
    that are like no word of a room name stay."""

    def fixed(word: str) -> str:
        bare = word.strip(".,;:|/'\"•()")
        low = bare.lower()
        letters = sum(c.isalpha() for c in low)
        if (
            letters < 5
            or low in _WORDS
            or low.removesuffix("s") in _WORDS
            or any(p in _WORDS for p in low.split("-"))
        ):
            return word
        like = [(SequenceMatcher(None, low, w).ratio(), w) for w in sorted(_WORDS)]
        most, best = max(like, key=lambda v: v[0])
        # Cut off or added letters at an end are common; another length is another word.
        if most < SAME_LETTERS or abs(len(best) - len(low)) > 2:
            return word
        return best.capitalize() if bare[:1].isupper() or not bare[:1].isalpha() else best

    return " ".join(fixed(w) for w in text.split())


def _room_of(at: tuple[float, float], boxes: Mapping[str, Sequence[Box]]) -> str | None:
    """The room a point lies in; the smaller one where two boxes meet."""
    inside = [
        ((b.x1 - b.x0) * (b.y1 - b.y0), ref)
        for ref, bs in boxes.items()
        for b in bs
        if b.x0 <= at[0] <= b.x1 and b.y0 <= at[1] <= b.y1
    ]
    return min(inside)[1] if inside else None


def _language(texts: Sequence[PlanText]) -> str | None:
    """The language that gives the most known room names (the first one read when equal)."""
    known: dict[str, int] = {}
    for t in texts:
        known.setdefault(t.language, 0)
        known[t.language] += room_type_of(t.text) is not None
    best = max(known, key=lambda k: known[k], default=None)
    return best if best is not None and known[best] else None


def _name(lines: Sequence[PlanText]) -> str:
    """Lines close under each other are one name ("Master / bedroom"), others are joined by /."""
    names: list[list[PlanText]] = []
    for t in sorted(lines, key=lambda t: (t.box[1], t.box[0])):
        for name in names:
            last = name[-1].box
            high = max(last[3] - last[1], t.box[3] - t.box[1])
            under = -0.5 * high < t.box[1] - last[3] < 0.9 * high
            beside = min(last[2], t.box[2]) - max(last[0], t.box[0]) > 0
            if under and beside:
                name.append(t)
                break
        else:
            names.append([t])
    known = [n for n in names if room_type_of(put_right(" ".join(t.text for t in n)))]
    out: list[str] = []
    for name in known or names:  # letters read out of furniture go when a real name is there
        words = put_right(" ".join(t.text.strip(" .,;:|/-'\"•") for t in name))
        words = words.capitalize() if words.isupper() and len(words) > 3 else words
        if words and words not in out:
            out.append(words)
    return " / ".join(out)[:70]


def written_in(texts: Sequence[PlanText], boxes: Mapping[str, Sequence[Box]]) -> dict[str, Written]:
    """What is written in each room, by room ref; rooms without a text are left out."""
    language = _language(texts)
    names: dict[str, list[PlanText]] = {}
    areas: dict[str, list[tuple[tuple[float, float], float]]] = {}
    short: dict[str, PlanText] = {}
    for t in texts:
        ref = _room_of(t.centre, boxes)
        if ref is None:
            continue
        if t.area_m2 is not None:  # numbers read alike in every language: each counts once
            near = areas.setdefault(ref, [])
            high = t.box[3] - t.box[1]
            if all(max(abs(c[0] - t.centre[0]), abs(c[1] - t.centre[1])) > high for c, _ in near):
                near.append((t.centre, t.area_m2))
        elif t.language == language and (_WORD.search(t.text) or room_type_of(put_right(t.text))):
            names.setdefault(ref, []).append(t)
        elif t.language == language and _BATHROOM.match(t.text.strip()):
            short[ref] = replace(t, text="С/у")  # noqa: RUF001
    out: dict[str, Written] = {}
    for ref in boxes:
        lines, sizes = names.get(ref, []), [a for _, a in areas.get(ref, [])]
        if not lines and sizes and ref in short:
            lines = [short[ref]]
        name = _name(lines) if lines else None
        kind = room_type_of(name) if name else None
        if kind is None and not sizes:
            name = None  # a few letters read out of furniture or a stair are no name
        if name is not None or sizes:
            out[ref] = Written(name, kind, round(sum(sizes), 2) if sizes else None)
    return out


def size_from_areas(
    written: Mapping[str, Written], floors: Mapping[str, float], guess: float
) -> float | None:
    """Pixels per metre from the written areas and the floor each room has on the picture (in
    pixels); None with fewer than two, or when they are far from the `guess` (misread)."""
    found = sorted(
        (floors[ref] / w.area_m2) ** 0.5
        for ref, w in written.items()
        if w.area_m2 is not None and floors.get(ref, 0) > 0
    )
    if len(found) < 2:
        return None
    middle = float((found[(len(found) - 1) // 2] + found[len(found) // 2]) / 2)
    return middle if 1 / 1.7 <= middle / guess <= 1.7 else None


# --- which floor a plan shows -----------------------------------------------------------------

_FLOOR_WORDS = {
    **{"ground": 0, "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3},
    **{"перв": 1, "втор": 2, "трет": 3, "1": 1, "2": 2, "3": 3},
}
_TITLES = (
    re.compile(r"\b(ground|first|second|third|1st|2nd|3rd)\s+floor\b", re.I),
    re.compile(r"\b(?:floor|level|этаж)\s*([1-3])\b", re.I),
    re.compile(r"\b([1-3])\s*(?:-?\w{1,2})?\s*этаж", re.I),
    re.compile(r"\b(перв|втор|трет)\w*\s+этаж", re.I),
)


def floor_written(texts: Sequence[PlanText]) -> int | None:
    """The floor a title on or beside the plan names ("Ground floor plan" 0, "Floor 1" and
    "План первого этажа" 1); None without one or when titles differ. Countries count
    differently, so only the order of the floors of one house means something."""
    found = {
        _FLOOR_WORDS[m[1].lower()]
        for t in texts
        for title in _TITLES
        if (m := title.search(t.text))
    }
    return found.pop() if len(found) == 1 else None
