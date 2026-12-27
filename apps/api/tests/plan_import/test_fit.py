"""The deterministic fitter: an AI plan reading → geometry (roadmap decision 21)."""

import math
import uuid
from pathlib import Path

from shapely.geometry import Polygon

from app.modules.building.enums import RoomType
from app.modules.building.validation import validate_model
from app.modules.plan_import.adapters.image import PlanImage, crop_aspect
from app.modules.plan_import.domain.build import BuildOptions, build_model
from app.modules.plan_import.domain.fit import FitResult, apply_room_types, fit_reading
from app.modules.plan_import.domain.reading import Box, PlanReading
from app.modules.plan_import.domain.recognize import (
    ImportedPlan,
    RecognizeConfig,
    RecognizedOpening,
    recognize,
)
from app.modules.plan_import.domain.sheet import ImportReading, sheet_summary
from app.shared.data_files import material_ids
from tests.plan_import.readings import UPPER_FLOOR_ASPECT, small_house, upper_floor

DATA = Path(__file__).resolve().parents[4] / "data"
NS = uuid.UUID("5f8c8e2a-3b1d-4a77-9e0b-1f2a3b4c5d6e")


def _plan() -> tuple[FitResult, ImportedPlan]:
    fit = fit_reading(upper_floor(), aspect=UPPER_FLOOR_ASPECT)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    return fit, plan


def test_a_real_plan_reading_becomes_a_valid_building() -> None:
    _, plan = _plan()
    model = build_model(plan, BuildOptions(id_namespace=NS))
    errors = [
        i for i in validate_model(model, material_ids=material_ids(DATA)) if i.severity == "error"
    ]
    assert errors == []
    rooms = {r.name: r for r in plan.rooms}
    assert rooms["FAMILY"].room_type == RoomType.LIVING  # the AI's type wins
    assert rooms["MASTER'S BEDROOM"].room_type == RoomType.BEDROOM
    assert rooms["Stair"].room_type == RoomType.STAIRCASE
    assert sum(o.kind == "window" for o in plan.openings) == 7


def test_written_sizes_set_the_scale() -> None:
    _, plan = _plan()
    master = next(r for r in plan.rooms if r.name == "MASTER'S BEDROOM")
    area = Polygon(master.polygon).area
    assert abs(area - 5.7 * 4.5) < 0.12 * 5.7 * 4.5  # written 5.7 x 4.5 m


def test_what_cannot_be_built_is_reported_not_guessed() -> None:
    fit, _ = _plan()
    assert any("BALCONY" in n and "not built" in n for n in fit.notes)


def test_deterministic() -> None:
    a, b = _plan(), _plan()
    assert a[1] == b[1] and a[0].notes == b[0].notes


def test_no_written_sizes_are_estimated_and_said_so() -> None:
    data = upper_floor().model_dump(mode="json")
    for room in data["rooms"]:
        room["width_m"] = room["depth_m"] = room["written_size"] = None
    fit = fit_reading(PlanReading.model_validate(data), aspect=UPPER_FLOOR_ASPECT)
    assert any("estimated" in n for n in fit.notes)
    assert recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False)).rooms


def test_a_recorded_real_ai_reading_imports_without_errors() -> None:
    """Regression: the answer a real vision model gave for a marketing upper-floor plan (its
    boxes are a few percent off and it leaves an enclosed recess unread)."""
    data = (Path(__file__).parent / "fixtures" / "ai-reading-upper-floor.json").read_text("utf-8")
    fit = fit_reading(PlanReading.model_validate_json(data), aspect=UPPER_FLOOR_ASPECT)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    model = build_model(plan, BuildOptions(id_namespace=NS))
    errors = [
        i for i in validate_model(model, material_ids=material_ids(DATA)) if i.severity == "error"
    ]
    assert errors == []
    assert sum(o.kind == "window" for o in plan.openings) == 8
    assert any("Unlabeled space" in n for n in fit.notes)


def test_a_recorded_real_sheet_reading_imports_without_errors() -> None:
    """Regression: a real vision model's reading of a working-drawing sheet (626 x 390 px:
    elevations, the house plan, a foundation section, a kitchen detail, an unrelated flat and a
    hand note). Its floor plan writes no room sizes; the corridor box ends short of the facade
    (a recess) and short wall stubs stand beside the doors. Before the fix the corridor and the
    stair merged into the living room (walls through it)."""
    data = (Path(__file__).parent / "fixtures" / "ai-reading-composite-sheet.json").read_text(
        "utf-8"
    )
    reading = ImportReading.model_validate_json(data)
    assert sheet_summary(reading.sheet).startswith("2 floor plans, 2 elevations")
    chosen = reading.plan(None)
    assert chosen is not None and chosen.view == "V3"
    c = chosen.crop
    aspect = crop_aspect(PlanImage(b"", 626, 390), (c.x0, c.y0, c.x1, c.y1))
    fit = fit_reading(chosen.reading, aspect=aspect)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    model = build_model(plan, BuildOptions(id_namespace=NS))
    errors = [
        i for i in validate_model(model, material_ids=material_ids(DATA)) if i.severity == "error"
    ]
    assert errors == []
    names = sorted(r.name for r in plan.rooms)
    assert names.count("Bedroom") == 3 and "Corridor" in names and "Stair" in names
    assert len(plan.rooms) == len(chosen.reading.rooms) + 1  # + the recess, named in the review


def test_a_short_box_leaves_a_recess_that_becomes_an_unlabeled_space() -> None:
    data = small_house().model_dump(mode="json")
    data["rooms"][1]["box"]["y1"] = 0.7  # the kitchen box ends short of the facade line
    fit = fit_reading(PlanReading.model_validate(data), aspect=0.5)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    assert "Unlabeled space" in {r.name for r in plan.rooms}
    model = build_model(plan, BuildOptions(id_namespace=NS))
    assert [
        i for i in validate_model(model, material_ids=material_ids(DATA)) if i.severity == "error"
    ] == []


def test_a_second_real_sheet_reading_has_no_false_walls_and_places_every_door() -> None:
    """Regression (same sheet, another real answer): two doors facing each other across a 1.6 m
    corridor; a jamb cap and the wall face opposite were paired into a 0.49 m false wall with
    the entrance in it, and the living-room door did not fit its 1.6 m shared wall."""
    data = (Path(__file__).parent / "fixtures" / "ai-reading-composite-sheet-2.json").read_text(
        "utf-8"
    )
    chosen = ImportReading.model_validate_json(data).plan(None)
    assert chosen is not None
    c = chosen.crop
    fit = fit_reading(
        chosen.reading, aspect=crop_aspect(PlanImage(b"", 626, 390), (c.x0, c.y0, c.x1, c.y1))
    )
    assert not any("Could not place the door" in n for n in fit.notes)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    assert all(w.thickness <= 0.3 for w in plan.walls)
    apply_room_types(plan, fit.room_types)
    model = build_model(plan, BuildOptions(id_namespace=NS))
    errors = [
        i for i in validate_model(model, material_ids=material_ids(DATA)) if i.severity == "error"
    ]
    assert errors == []


def test_a_thin_empty_strip_between_two_rooms_is_closed() -> None:
    """A box edge read 0.5 m off (beyond the snap) leaves no strip and no thick false wall."""
    data = small_house().model_dump(mode="json")
    data["rooms"][1]["box"]["x0"] = 0.6  # the kitchen box starts 0.5 m right of the living room
    fit = fit_reading(PlanReading.model_validate(data), aspect=0.5)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    assert all(w.thickness <= 0.3 for w in plan.walls)
    assert {r.name for r in plan.rooms} == {"LIVING", "KITCHEN", "BEDROOM"}
    assert not any("Could not place the door" in n for n in fit.notes)


def test_a_plan_without_doors_gets_an_entrance_and_a_way_into_every_room() -> None:
    """User request (2026-11-16): unfinished drawings are completed, every addition noted."""
    data = small_house().model_dump(mode="json")
    data["doors"] = []
    fit = fit_reading(PlanReading.model_validate(data), aspect=0.5)
    assert any(n.startswith("Entrance added to LIVING") for n in fit.notes)
    assert sum(n.startswith("Door added between") for n in fit.notes) == 2
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    model = build_model(plan, BuildOptions(id_namespace=NS))
    codes = {i.code for i in validate_model(model, material_ids=material_ids(DATA))}
    assert "ROOM_UNREACHABLE" not in codes and "NO_ENTRANCE" not in codes


def test_the_entrance_takes_the_place_of_a_hall_window_when_there_is_no_gap() -> None:
    """A small hall with a window in the middle of both its outer walls (2026-12-27)."""

    def room(ref: str, kind: str, x0: float, y0: float, x1: float, y1: float) -> dict[str, object]:
        box = {"x0": x0, "y0": y0, "x1": x1, "y1": y1}
        return {"ref": ref, "name": ref, "room_type": kind, "box": box}

    reading = PlanReading.model_validate(
        {
            "is_floor_plan": True,
            "overall_width_m": 8.0,
            "rooms": [
                room("R1", "bedroom", 0, 0, 1, 0.65),
                room("R2", "hall", 0, 0.65, 0.27, 1),
                room("R3", "bedroom", 0.27, 0.65, 1, 1),
            ],
            "doors": [{"a": "R2", "b": "R1"}, {"a": "R2", "b": "R3"}],
            "windows": [{"room": "R2", "side": "left"}, {"room": "R2", "side": "bottom"}],
        }
    )
    fit = fit_reading(reading, aspect=0.75)
    assert "Entrance added to R2 in the place of a window: none was drawn." in fit.notes
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    model = build_model(plan, BuildOptions(id_namespace=NS))
    issues = validate_model(model, material_ids=material_ids(DATA))
    assert not [i for i in issues if i.severity == "error" or i.code == "NO_ENTRANCE"]


def test_an_upper_floor_plan_with_a_stair_gets_no_front_door() -> None:
    fit, _ = _plan()  # the upper floor: reached by its stair
    assert not any(n.startswith("Entrance added") for n in fit.notes)


def test_an_angled_room_is_one_room_without_a_wall_in_its_middle() -> None:
    data = {
        "is_floor_plan": True,
        "overall_width_m": 10.0,
        "rooms": [
            {"ref": "R1", "name": "Living", "box": {"x0": 0, "y0": 0, "x1": 1, "y1": 0.5}},
            {"ref": "R2", "name": "Bedroom", "box": {"x0": 0.5, "y0": 0.5, "x1": 1, "y1": 1}},
        ],
        "doors": [{"a": "R1", "b": "R2"}, {"a": "R1", "b": "outside"}],
        "windows": [{"room": "R1", "side": "left"}, {"room": "R2", "side": "right"}],
    }
    corner = {"R1": [Box(x0=0, y0=0.5, x1=0.5, y1=1)]}
    fit = fit_reading(PlanReading.model_validate(data), aspect=1.0, parts=corner)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    assert {r.name for r in plan.rooms} == {"Living", "Bedroom"}
    living = next(Polygon(r.polygon) for r in plan.rooms if r.name == "Living")
    bedroom = next(Polygon(r.polygon) for r in plan.rooms if r.name == "Bedroom")
    assert abs(living.area / bedroom.area - 3) < 0.4
    model = build_model(plan, BuildOptions(id_namespace=NS))
    assert not [
        i for i in validate_model(model, material_ids=material_ids(DATA)) if i.severity == "error"
    ]


def test_openings_stand_where_they_are_drawn() -> None:
    data = {
        "is_floor_plan": True,
        "overall_width_m": 10.3,
        "rooms": [
            {"ref": "R1", "name": "Left", "box": {"x0": 0, "y0": 0, "x1": 0.5, "y1": 1}},
            {"ref": "R2", "name": "Right", "box": {"x0": 0.5, "y0": 0, "x1": 1, "y1": 1}},
        ],
        "doors": [{"a": "R1", "b": "R2"}, {"a": "R2", "b": "outside"}],
        "windows": [{"room": "R1", "side": "top"}],
    }
    spots = {
        ("R1", "R2"): [(0.5, 0.8, 0.18)],
        ("R1", "top"): [(0.1, 0.0, 0.08), (0.35, 0.0, 0.2)],  # two windows on one side
    }
    fit = fit_reading(PlanReading.model_validate(data), aspect=0.5, spots=spots)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    walls = {w.key: w for w in plan.walls}

    def centre(o: RecognizedOpening) -> tuple[float, float]:
        w = walls[o.wall_key]
        length = math.dist(w.start, w.end)
        t = (o.offset + o.width / 2) / length
        return (
            w.start[0] + (w.end[0] - w.start[0]) * t,
            w.start[1] + (w.end[1] - w.start[1]) * t,
        )

    top = [o for o in plan.openings if o.kind == "window" and abs(centre(o)[1] - 5) < 0.2]
    assert sorted((round(centre(o)[0], 1), round(o.width, 1)) for o in top) == [
        (1.0, 0.8),
        (3.5, 2.0),
    ]
    inner = [centre(o) for o in plan.openings if o.kind == "door" and abs(centre(o)[0] - 5) < 0.1]
    assert len(inner) == 1 and abs(inner[0][1] - 1.0) < 0.15
