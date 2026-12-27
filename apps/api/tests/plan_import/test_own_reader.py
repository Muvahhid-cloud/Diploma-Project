"""Our own plan reader in the import (docs/recognizer.md, R4). The trained models are stood in
for by the names the plan was drawn with, so everything after them is what is tested."""

import base64
import io
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.core.config import get_settings
from app.modules.building.elements import Furniture, Room
from app.modules.plan_import import service
from app.modules.plan_import.adapters import recognizer
from app.modules.plan_import.adapters.image import PlanImage
from app.modules.plan_import.adapters.recognizer import (
    SIDE,
    RecognizerUnavailableError,
    Values,
    load_model,
    names_of,
    numbers_of,
)
from app.modules.plan_import.domain import own_reading
from app.modules.plan_import.domain.own_reading import plan_of
from app.modules.plan_import.domain.plan_grid import on_grid
from app.modules.plan_import.domain.plan_map import (
    PLAN_PARTS,
    THINGS,
    _joined,
    _Opening,
    find_plan,
    metre,
)
from app.modules.plan_import.domain.plan_page import SHEET_PARTS, plans_on
from app.modules.plan_import.domain.plan_texts import (
    PlanText,
    floor_written,
    put_right,
    room_list,
    with_listed,
    written_in,
)
from app.modules.plan_import.domain.reading import Box, ReadDoor
from app.modules.plan_import.domain.sheet import ImportReading, SheetPlan
from app.modules.plan_import.domain.things import Seen, What
from app.modules.plan_import.schemas import ImportOptions
from evals.recognizer import plans

PROJECT: Any = SimpleNamespace(id=uuid.UUID(int=21), rules_profile_id="generic-residential@1")


def _fake(channel: int, kinds: int) -> Any:
    """A model that knows its picture: the names are written in one of its colours."""

    def run(picture: Values) -> Values:
        names = np.rint(picture[0, channel] * 255).astype(int)
        return np.asarray(20 * (np.arange(kinds)[:, None, None] == names), np.float32)[None]

    return run


def _picture(parts: Image.Image, things: Image.Image) -> PlanImage:
    k = SIDE / max(parts.size)
    size = (round(parts.width * k), round(parts.height * k))
    p, t = (np.asarray(i.resize(size, Image.Resampling.NEAREST)) for i in (parts, things))
    p, t = np.where(p < len(PLAN_PARTS), p, 0), np.where(t < len(THINGS), t, 0)
    out = io.BytesIO()
    Image.fromarray(
        np.stack([p, t, np.full_like(p, SHEET_PARTS.index("plan"))], 2).astype(np.uint8)
    ).save(out, "PNG")
    return PlanImage(out.getvalue(), *size)


@pytest.fixture
def plan(monkeypatch: pytest.MonkeyPatch) -> tuple[PlanImage, Any]:
    models = {"plan.onnx": _fake(0, len(PLAN_PARTS)), "things.onnx": _fake(1, len(THINGS))}
    models["sheet.onnx"] = _fake(2, len(SHEET_PARTS))
    monkeypatch.setattr(service, "load_models", lambda folder, name: [models[f"{name}.onnx"]])
    monkeypatch.setattr(service, "read_plan", lambda png: [])
    # The picture holds names instead of lines: everything counts as drawn.
    monkeypatch.setattr(service, "grey_of", lambda png, shape: np.indices(shape).sum(0) % 2 * 1.0)
    house = next(m for seed in range(900000, 900040) if (m := plans.random_plan_house(seed)))
    _, parts, things = plans.plan_picture(house, house.levels[0].id, 1)
    return _picture(parts, things), house


def test_the_names_are_those_the_models_were_taught() -> None:
    assert PLAN_PARTS == plans.PLAN_CLASSES
    assert THINGS == plans.THINGS
    assert set(THINGS[1:]) == set(get_args(What))


def test_a_drawn_plan_becomes_a_furnished_house_without_an_ai(plan: tuple[PlanImage, Any]) -> None:
    image, house = plan
    reading, reader = service._read_with_own(image)
    assert reader == "buildai-plan-reader"
    # The import sends the reading back as JSON; it must build exactly what was previewed.
    again = ImportReading.model_validate_json(reading.model_dump_json())
    assert again == reading
    built = service._from_reading(again, image, ImportOptions(), PROJECT, "t", reader)
    assert built.can_import, built.issues
    assert built.model is not None
    drawn = [e for e in house.elements if e.level_id == house.levels[0].id]
    rooms = [e for e in built.model.elements if isinstance(e, Room)]
    assert len(rooms) == len(again.plans[0].reading.rooms)  # every room read is built
    # No wall stands between the entrance and the corridor: they are read as one.
    assert len(rooms) == sum(isinstance(e, Room) for e in drawn) - 1
    names = [r.name for r in rooms]  # the living room bends around the WC; each has its own things
    assert "WC" in names and "Living room" in names
    want = sum(isinstance(e, Furniture) for e in drawn)
    got = sum(isinstance(e, Furniture) for e in built.model.elements)
    assert 0.7 * want <= got <= 1.2 * want
    assert built.sheet is not None
    assert any("placed as drawn" in a for a in built.sheet.applied)


def test_a_picture_without_a_plan_is_refused(plan: tuple[PlanImage, Any]) -> None:
    nothing = Image.new("L", (400, 300), 0)
    with pytest.raises(service.ImportNotAPlanError):
        service._read_with_own(_picture(nothing, nothing))


def test_a_missing_model_is_named(tmp_path: Path) -> None:
    with pytest.raises(RecognizerUnavailableError, match=r"plan\.onnx"):
        load_model(tmp_path / "plan.onnx")


def test_the_names_come_back_the_right_way_round() -> None:
    """The second reading is of the mirrored picture and is mirrored back."""
    parts = np.zeros((SIDE, SIDE), np.uint8)
    parts[100:200, 50:300] = 3
    out = io.BytesIO()
    Image.fromarray(np.stack([parts] * 3, 2)).save(out, "PNG")
    model = _fake(0, len(PLAN_PARTS))
    assert (names_of([model], out.getvalue()) == parts).all()


def test_models_and_looks_are_averaged_at_one_size() -> None:
    """The surer model decides, and closer looks come back at the size of the normal one."""

    def says(name: int, sure: float, sizes: list[tuple[int, ...]]) -> Any:
        def run(picture: Values) -> Values:
            sizes.append(picture.shape[2:])
            scores = np.zeros((1, 3, *picture.shape[2:]), np.float32)
            scores[:, name] = sure
            return scores

        return run

    out = io.BytesIO()
    Image.new("RGB", (400, 300)).save(out, "PNG")
    sizes: list[tuple[int, ...]] = []
    names = names_of([says(1, 1, sizes), says(2, 5, sizes)], out.getvalue(), (800, SIDE, 1120))
    assert names.shape == (720, SIDE)
    assert (names == 2).all()
    assert set(sizes) == {(600, 800), (720, 960), (840, 1120)}


def test_every_furniture_model_in_the_folder_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("plan.onnx", "things.onnx", "things-2.onnx"):
        (tmp_path / name).touch()
    monkeypatch.setattr(recognizer, "load_model", lambda path: path.name)
    assert list(map(str, recognizer.load_models(tmp_path, "plan"))) == ["plan.onnx"]
    assert sorted(map(str, recognizer.load_models(tmp_path, "things"))) == [
        "things-2.onnx",
        "things.onnx",
    ]


def _two_rooms(door: int) -> np.ndarray:
    """Two rooms of 4 x 3.5 m at 50 pixels a metre, joined by a door `door` pixels wide."""
    parts = np.zeros((300, 500), int)
    parts[50:240, 40:460] = 2
    for x in (50, 255):
        parts[60:230, x : x + 195] = 1
    parts[100 : 100 + door, 245:255] = 4
    return parts


def test_the_size_comes_from_the_doors_unless_the_rooms_speak_against_them() -> None:
    """Regression (2026-12-26): on a real plan the door swings broke into short pieces, and the
    house came out three times too large."""
    assert metre(_two_rooms(45)) == pytest.approx(50)
    assert metre(_two_rooms(15)) == pytest.approx(50, rel=0.1)
    assert metre(np.zeros((50, 50), int)) is None


def test_an_empty_map_has_no_rooms() -> None:
    assert find_plan(np.zeros((50, 50), int)).rooms == []


def _text(words: str, x: float, y: float, language: str = "ru") -> PlanText:
    return PlanText(words, (x - 0.05, y - 0.02, x + 0.05, y + 0.02), language)


def test_a_room_is_called_what_the_drawing_calls_it() -> None:
    """The user, 2026-12-26: rooms must keep the names and places they have on the plan."""
    texts = [
        _text("Кухня", 0.28, 0.4),
        _text("KYXHR", 0.28, 0.4, "en-US"),  # the same word read as English
        _text("пиипии", 0.28, 0.6),  # the steps of a stair read as letters
        _text("14,40", 0.28, 0.5),
        _text("14.40", 0.28, 0.5, "en-US"),
        _text("Гараж", 0.7, 0.4),
        _text("14.40", 0.7, 0.5),
    ]
    plan = plan_of(_two_rooms(45), None, texts)
    assert [(r.name, r.room_type) for r in plan.reading.rooms] == [
        ("Кухня", "kitchen"),
        ("Гараж", "garage"),
    ]
    # 195 x 170 pixels are 14.4 m2: 47.98 pixels a metre, though the door says 50.
    assert plan.width_m == pytest.approx(500 / 47.98, rel=0.02)
    left, right = (r.box for r in plan.reading.rooms)
    assert left.x1 == right.x0  # one wall between them


def test_two_names_part_rooms_that_melted_through_a_gap() -> None:
    parts = _two_rooms(45)
    parts[180:200, 245:255] = 1  # the wall was not read here
    assert len(plan_of(parts, None).reading.rooms) == 1
    texts = [_text("Bedroom", 0.28, 0.4, "en"), _text("Bathroom", 0.7, 0.4, "en")]
    assert [r.name for r in plan_of(parts, None, texts).reading.rooms] == ["Bedroom", "Bathroom"]


def test_a_shaft_in_a_room_and_a_balcony_beside_the_house_are_no_rooms() -> None:
    numbers = np.full((400, 400), -1, int)
    numbers[60:300, 60:340] = 0
    numbers[140:200, 160:220] = 1
    numbers[340:380, 60:200] = 2
    outside = np.ones((400, 400), bool)
    outside[50:310, 50:350] = False
    assert list(on_grid(numbers, outside, 40.0)) == [0]


def test_a_thing_needs_lines_and_a_room_it_can_stand_in() -> None:
    """Regression (2026-12-26): sofas on an empty floor, a bed read out of the word GARAGE."""
    things, grey = np.zeros((300, 500), int), np.ones((300, 500), np.float32)
    bed, sofa = THINGS.index("bed"), THINGS.index("sofa")
    things[80:160, 80:180] = bed  # 1.6 x 2 m, drawn
    grey[80:160:8, 80:180] = 0
    things[180:220, 80:180] = sofa  # nothing is drawn there
    things[80:160, 300:400] = bed  # in the garage
    grey[80:160:8, 300:400] = 0
    texts = [_text("Bedroom", 0.28, 0.7, "en"), _text("GARAGE", 0.7, 0.7, "en")]
    seen = plan_of(_two_rooms(45), things, texts, grey).seen
    assert [(s.what, s.centre[0] < 0.5) for s in seen] == [("bed", True)]


def test_two_areas_part_rooms_and_a_misread_bathroom_keeps_its_name() -> None:
    """Regression (2026-12-26, the user's plan): the bathroom was one with the living room; its
    name was read as two other letters."""
    parts = _two_rooms(45)
    parts[180:200, 245:255] = 1
    texts = [
        _text("Гостиная", 0.28, 0.4),
        _text("14.40", 0.28, 0.5),
        _text("со", 0.7, 0.4),  # noqa: RUF001
        _text("14,40", 0.7, 0.5),
    ]
    rooms = plan_of(parts, None, texts).reading.rooms
    assert [(r.name, r.room_type) for r in rooms] == [("Гостиная", "living"), ("С/у", "bathroom")]  # noqa: RUF001


def _row(n: int, name: str, area: str) -> list[PlanText]:
    y = 0.1 + 0.04 * n
    return [
        PlanText(f"{n}. {name}", (0.80, y - 0.01, 0.88, y + 0.01), "ru"),
        PlanText(area, (0.92, y - 0.01, 0.97, y + 0.01), "ru"),
    ]


def test_a_numbered_list_names_the_rooms() -> None:
    """2026-12-26, the user's plans: rooms carry numbers, their names stand in a list beside."""
    boxes = {f"R{i}": [Box(x0=0.2 * i, y0=0.1, x1=0.2 * i + 0.18, y1=0.6)] for i in range(4)}
    rows = _row(1, "Холл", "14.12") + _row(2, "Санузел", "5.05") + _row(3, "Гараж", "34.65")
    # The number of the fourth row was not read, and its name badly.
    y = 0.1 + 0.04 * 4
    rows.append(PlanText("е. Клхдовая", (0.80, y - 0.01, 0.88, y + 0.01), "ru"))  # noqa: RUF001
    listed, own = room_list(rows)
    assert own == rows
    assert {n: (v.name, v.area_m2) for n, v in listed.items()} == {
        1: ("Холл", 14.12),
        2: ("Санузел", 5.05),
        3: ("Гараж", 34.65),
        4: ("Кладовая", None),
    }

    def at(n: int, room: int, y: float = 0.3) -> tuple[int, tuple[float, float, float, float]]:
        return n, (0.2 * room + 0.08, y, 0.2 * room + 0.1, y + 0.03)

    # A "2" seen in the drawing of a car does not make the garage a bathroom.
    numbers = [at(1, 0), at(2, 1), at(3, 2), at(2, 2, 0.5), at(4, 3)]
    written = written_in(with_listed(rows, numbers, boxes), boxes)
    assert [written[f"R{i}"].name for i in range(4)] == ["Холл", "Санузел", "Гараж", "Кладовая"]
    assert written["R0"].area_m2 == 14.12
    assert written["R2"].area_m2 == 34.65


def test_a_plan_without_a_list_keeps_its_texts() -> None:
    boxes = {"R1": [Box(x0=0, y0=0, x1=0.5, y1=1)]}
    texts = [PlanText("Холл", (0.1, 0.1, 0.2, 0.12), "ru")]
    assert with_listed(texts, [(1, (0.2, 0.2, 0.22, 0.24))], boxes) == texts


def test_lone_room_numbers_are_read() -> None:
    page = Image.new("L", (1600, 1000), 255)
    pen, font = ImageDraw.Draw(page), ImageFont.load_default(34)
    for i, n in enumerate((1, 4, 7, 10, 13)):
        pen.text((150 + 300 * i, 300), str(n), 0, font)
    pen.rectangle((100, 600, 900, 604), fill=0)
    png = io.BytesIO()
    page.save(png, "PNG")
    found = numbers_of(png.getvalue(), get_settings().data_dir)
    assert [n for n, _ in found] == [1, 4, 7, 10, 13]
    assert found[0][1][0] == pytest.approx(150 / 1600, abs=0.01)


# --- whole pages --------------------------------------------------------------------------------


def _page() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A page of 600 x 800: a picture on top, two plans side by side below it."""
    areas, parts = np.zeros((800, 600), int), np.zeros((800, 600), int)
    areas[:300], areas[320:780] = SHEET_PARTS.index("picture"), SHEET_PARTS.index("plan")
    parts[20:280, 20:580] = 2  # a facade looks like walls too
    for x in (30, 330):
        parts[400:700, x : x + 240] = 2
        parts[410:690, x + 10 : x + 230] = 1
    grey = np.where(parts == 2, 0.2, 1.0).astype(np.float32)
    return areas, parts, grey


def _near(box: tuple[float, ...], want: tuple[float, ...], by: float = 0.07) -> bool:
    return all(abs(a - b) <= by for a, b in zip(box, want, strict=True))


def test_two_plans_side_by_side_are_two_plans() -> None:
    found = plans_on(*_page())
    assert found is not None and len(found) == 2
    assert _near(found[0], (30 / 600, 0.5, 270 / 600, 700 / 800))
    assert _near(found[1], (330 / 600, 0.5, 570 / 600, 700 / 800))
    assert found[0][2] <= found[1][0]  # neither shows a piece of the other


def test_a_wall_imagined_on_empty_paper_joins_nothing() -> None:
    areas, parts, grey = _page()
    parts[500:506, 270:330] = 2  # the reader saw a wall here; the paper is white
    found = plans_on(areas, parts, grey)
    assert found is not None and len(found) == 2


def test_a_small_piece_beside_one_plan_belongs_to_it() -> None:
    areas, parts, grey = _page()
    parts[340:392, 330:400], grey[340:392, 330:400] = 2, 0.2
    found = plans_on(areas, parts, grey)
    assert found is not None and len(found) == 2
    left, right = sorted(found)
    assert right[1] <= 340 / 800 < left[1]


def test_a_picture_of_one_plan_is_read_as_it_is() -> None:
    areas, parts, grey = _page()
    parts[:320], areas[:320], grey[:320] = 0, SHEET_PARTS.index("plan"), 1
    parts[:, 300:], grey[:, 300:] = 0, 1
    assert plans_on(areas, parts, grey) is None


def test_a_photo_has_no_plan() -> None:
    areas, parts, grey = _page()
    assert plans_on(np.full_like(areas, SHEET_PARTS.index("picture")), parts, grey) == []


@pytest.mark.parametrize(
    ("title", "floor"),
    [
        ("GROUND FLOOR PLAN", 0),
        ("First floor plan", 1),
        ("FLOOR 2", 2),
        ("План первого этажа", 1),
        ("2-й этаж", 2),
        ("FLOOR 1325 SQ FT", None),
        ("Bedroom 2", None),
    ],
)
def test_titles_name_the_floor(title: str, floor: int | None) -> None:
    assert floor_written([PlanText(title, (0.1, 0.9, 0.5, 0.95), "en")]) == floor


def test_the_titles_decide_the_order_of_the_floors() -> None:
    texts = [
        PlanText("Bedroom", (0.15, 0.4, 0.3, 0.45), "en"),
        PlanText("Bathroom", (0.6, 0.4, 0.75, 0.45), "en"),
    ]
    two = [plan_of(_two_rooms(45), None, texts, view=v) for v in ("V1", "V2")]
    by_title = own_reading.reading_of(two, {"V1": 2, "V2": 1})  # countries count differently
    assert [v.storey_index for v in by_title.sheet.views] == [1, 0]
    half = own_reading.reading_of(two, {"V1": 2, "V2": None})
    assert [v.storey_index for v in half.sheet.views] == [0, 1]  # as they look


@pytest.mark.parametrize(
    ("read", "right"),
    [
        ("Bathroonh", "Bathroom"),
        ("STAlRS", "Stairs"),
        ("0ffice / Bedroom 3", "Office / Bedroom 3"),
        ("Family Bedrooms", "Family Bedrooms"),  # a plural is no mistake
        ("Walk-in Closet", "Walk-in Closet"),
        ("Кухня", "Кухня"),
        ("Zimmer", "Zimmer"),  # like no word we know
        ("WC", "WC"),
    ],
)
def test_badly_read_words_of_room_names_are_put_right(read: str, right: str) -> None:
    assert put_right(read) == right


def _floor(
    view: str, rooms: Sequence[tuple[str, str | None, list[Seen]]], guessed: list[str]
) -> Any:
    """A 10 m wide plan with rooms side by side; things are placed inside their room."""
    each = 1 / len(rooms)
    return SheetPlan.model_validate(
        {
            "view": view,
            "crop": {"x0": 0, "y0": 0, "x1": 1, "y1": 1},
            "reading": {
                "is_floor_plan": True,
                "rooms": [
                    {
                        "ref": f"R{n + 1}",
                        "name": name,
                        "room_type": kind,
                        "box": {"x0": n * each, "y0": 0, "x1": (n + 1) * each, "y1": 1},
                    }
                    for n, (name, kind, _) in enumerate(rooms)
                ],
            },
            "seen": [
                Seen(s.what, (n * each + s.box[0], s.box[1], n * each + s.box[2], s.box[3]))
                for n, (_, _, things) in enumerate(rooms)
                for s in things
            ],
            "width_m": 10,
            "guessed": guessed,
        }
    )


COUNTER = Seen("kitchen", (0.05, 0.1, 0.2, 0.16))
SOFA = Seen("sofa", (0.05, 0.5, 0.25, 0.6))


def test_a_house_has_one_kitchen() -> None:
    below = _floor("V1", [("Kitchen", "kitchen", [COUNTER]), ("Room 2", None, [])], ["R1"])
    above = _floor(
        "V2",
        [
            ("Kitchen", "kitchen", [COUNTER, COUNTER]),
            ("Kitchen and living room", "open_kitchen_living", [COUNTER, SOFA]),
        ],
        ["R1", "R2"],
    )
    reading = own_reading.reading_of([below, above], {"V1": 0, "V2": 1})
    names = [[(r.name, r.room_type) for r in p.reading.rooms] for p in reading.plans]
    assert names[0][0] == ("Kitchen", "kitchen")
    assert names[1] == [("Room 1", None), ("Living room", "living")]
    assert [s.what for s in reading.plans[1].seen] == ["sofa"]  # no counter is built upstairs


def test_the_kitchen_is_where_people_eat() -> None:
    """A row of cupboards in a bedroom can look like a longer counter."""
    long = Seen("kitchen", (0.02, 0.1, 0.4, 0.16))
    rooms = [
        ("Kitchen and living room", "open_kitchen_living", [COUNTER, SOFA]),
        ("Kitchen", "kitchen", [long]),
    ]
    reading = own_reading.reading_of([_floor("V1", rooms, ["R1", "R2"])])
    names = [r.name for r in reading.plans[0].reading.rooms]
    assert names == ["Kitchen and living room", "Room 2"]


def test_written_kitchens_stay() -> None:
    rooms = [("Kitchen", "kitchen", [COUNTER]), ("Pantry kitchen", "kitchen", [COUNTER])]
    reading = own_reading.reading_of([_floor("V1", rooms, [])])
    assert [r.name for r in reading.plans[0].reading.rooms] == ["Kitchen", "Pantry kitchen"]
    guessed = [rooms[0], ("Kitchen 2", "kitchen", [COUNTER])]
    reading = own_reading.reading_of([_floor("V1", guessed, ["R2"])])
    assert [r.name for r in reading.plans[0].reading.rooms] == ["Kitchen", "Room 2"]


#: A real model file that gives every value back with the other sign.
TINY_MODEL = (
    "CAgSADpbChYKB3BpY3R1cmUSBnNjb3JlcyIDTmVnEgR0aW55Wh0KB3BpY3R1cmUSEgoQCAESDAoCCAEKAggDCgAK"
    "AGIcCgZzY29yZXMSEgoQCAESDAoCCAEKAggDCgAKAEIECgAQEQ=="
)


def test_a_model_file_runs_on_pictures_of_any_size(tmp_path: Path) -> None:
    (tmp_path / "plan.onnx").write_bytes(base64.b64decode(TINY_MODEL))
    [model] = recognizer.load_models(tmp_path, "plan")
    for high, wide in ((4, 6), (9, 5)):
        picture = np.random.default_rng(1).random((1, 3, high, wide), np.float32)
        assert np.array_equal(model(picture), -picture)


def test_the_room_the_others_open_into_is_the_hall() -> None:
    rooms: list[Any] = [(f"Room {n}", None, []) for n in range(1, 5)]
    plan = _floor("V1", rooms, [])

    def read(plan: SheetPlan, doors: list[tuple[str, str]]) -> list[tuple[str, str | None]]:
        with_doors = plan.reading.model_copy(
            update={"doors": [ReadDoor(a=a, b=b) for a, b in doors]}
        )
        reading = own_reading.reading_of([plan.model_copy(update={"reading": with_doors})])
        return [(r.name, r.room_type) for r in reading.plans[0].reading.rooms]

    star = [("R1", "R2"), ("R3", "R2"), ("R2", "R4")]
    assert read(plan, star)[1] == ("Hall", "hall")
    assert read(plan, star[:2])[1] == ("Room 2", None)  # two doors: any room
    named = _floor("V1", [rooms[0], ("Holl", None, []), *rooms[2:]], [])
    assert read(named, star)[1] == ("Holl", "hall")  # a written name stays


def _pieces(*parts: tuple[str, int, float, float]) -> list[tuple[str, float, float]]:
    """Pieces (kind, room behind or -1, from, to) on one wall, joined; a usual door is 40."""
    usual = [_Opening("door", 5, 6, False, 0.0, 100.0 * k, 100.0 * k + 40, 200) for k in range(5)]
    wall = [_Opening(k, 1, b, True, 50.0, lo, hi, round(5 * (hi - lo))) for k, b, lo, hi in parts]
    found = [o for o in _joined([*wall, *usual]) if o.flat]
    return [(o.kind, o.lo, o.hi) for o in found]


def test_a_glass_wall_read_in_pieces_is_one_window() -> None:
    assert _pieces(("window", -1, 0, 90), ("door", -1, 110, 145)) == [("window", 0, 145)]
    # Inside the house a wall between two doors is a wall.
    inside = _pieces(("door", 2, 0, 40), ("door", 2, 60, 100))
    assert inside == [("door", 0, 40), ("door", 60, 100)]


def test_the_two_leaves_of_a_front_door_are_one_door() -> None:
    assert _pieces(("door", -1, 0, 24), ("door", -1, 60, 84)) == [("door", 0, 84)]


def test_a_thin_piece_alone_is_no_door_to_the_outside() -> None:
    assert _pieces(("door", -1, 0, 24)) == [("window", 0, 24)]
    assert _pieces(("door", 2, 0, 24)) == [("door", 0, 24)]
    assert _pieces(("door", -1, 0, 40)) == [("door", 0, 40)]
