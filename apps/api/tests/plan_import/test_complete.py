"""Completing an imported plan into the building its sheet shows (docs/plan-import.md §6.4):
storeys, garage, elevation windows, roofs, stair, furniture."""

import uuid
from pathlib import Path

from shapely.geometry import Polygon

from app.modules.building.elements import Door, Furniture, Roof, Room, Slab, Stair, Window
from app.modules.building.enums import DoorKind, RoofType, RoomType
from app.modules.building.model import BuildingModel
from app.modules.building.validation import validate_model
from app.modules.plan_import.adapters.image import PlanImage, crop_aspect
from app.modules.plan_import.domain.build import BuildOptions, build_model
from app.modules.plan_import.domain.complete import (
    CompleteOptions,
    complete_building,
    rectangles,
)
from app.modules.plan_import.domain.elevations import build_hints
from app.modules.plan_import.domain.fit import apply_room_types, fit_reading
from app.modules.plan_import.domain.frame import COMPASS, facade_compass, from_local, to_local
from app.modules.plan_import.domain.reading import PlanReading
from app.modules.plan_import.domain.recognize import RecognizeConfig, recognize
from app.modules.plan_import.domain.sheet import ImportReading
from app.shared.data_files import material_ids, rules_profile
from tests.plan_import.readings import UPPER_FLOOR_ASPECT, small_house, upper_floor

DATA = Path(__file__).resolve().parents[4] / "data"
NS = uuid.UUID("5f8c8e2a-3b1d-4a77-9e0b-1f2a3b4c5d6e")
PROFILE = rules_profile(DATA, "generic-residential@1")
FIXTURES = Path(__file__).parent / "fixtures"


def _errors(model: BuildingModel) -> list[str]:
    return [
        i.message
        for i in validate_model(model, material_ids=material_ids(DATA))
        if i.severity == "error"
    ]


def _base(reading: PlanReading, aspect: float, **fit_kwargs: object) -> BuildingModel:
    fit = fit_reading(reading, aspect=aspect, **fit_kwargs)  # type: ignore[arg-type]
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    return build_model(plan, BuildOptions(id_namespace=NS, with_roof=False))


def test_a_rectilinear_outline_splits_into_its_largest_rectangles() -> None:
    ell = Polygon([(0, 0), (10, 0), (10, 4), (4, 4), (4, 8), (0, 8)])
    assert rectangles(ell) == [(0.0, 0.0, 10.0, 4.0), (0.0, 4.0, 4.0, 8.0)]
    assert rectangles(Polygon([(0, 0), (5, 0), (5, 3), (0, 3)])) == [(0.0, 0.0, 5.0, 3.0)]


def test_facades_are_mapped_from_the_front() -> None:
    assert facade_compass("south", "right") == "east"
    assert facade_compass("east", "rear") == "west"
    for front in COMPASS:
        assert from_local(front, *to_local(front, 3.0, -2.0)) == (3.0, -2.0)


def _sheet() -> ImportReading:
    return ImportReading.model_validate_json(
        (FIXTURES / "sheet-2-with-elevations.json").read_text("utf-8")
    )


def test_the_elevations_become_build_hints() -> None:
    reading = _sheet()
    plan = reading.plans[0]
    hints = build_hints(reading.sheet, plan.view, plan.reading)
    assert hints.front == "south" and hints.storeys == 2
    assert hints.garage is not None and hints.garage.side == "right"
    assert hints.garage.width_ratio is not None
    assert abs(hints.garage.width_ratio - 2 / 3) < 1e-9
    assert set(hints.windows) == {"south", "east"}  # the front and right elevations
    assert any("2 storeys" in a for a in hints.applied)


def _complete_sheet() -> tuple[BuildingModel, list[str]]:
    reading = _sheet()
    plan = reading.plans[0]
    hints = build_hints(reading.sheet, plan.view, plan.reading)
    c = plan.crop
    aspect = crop_aspect(PlanImage(b"", 626, 390), (c.x0, c.y0, c.x1, c.y1))
    base = _base(plan.reading, aspect, garage=hints.garage)
    done = complete_building(
        base,
        CompleteOptions(
            id_namespace=NS, storeys=hints.storeys, roof_type=RoofType.HIP, windows=hints.windows
        ),
        PROFILE,
    )
    return done.model, done.notes


def test_the_users_sheet_becomes_the_house_of_its_elevations() -> None:
    """The user's working drawing: a two-storey house with a hipped roof and a single-storey
    garage on the right (front elevation), its ground-floor plan, windows on the elevations.
    The plan reading is a real AI answer; the elevation readings in this fixture were written
    by hand from the same sheet (what the sheet-reading@2 prompt asks for)."""
    model, _ = _complete_sheet()
    assert _errors(model) == []
    assert [lv.elevation for lv in model.levels] == [0.0, 3.0]
    els = model.elements
    assert any(isinstance(e, Room) and e.properties.room_type == RoomType.GARAGE for e in els)
    assert any(isinstance(e, Door) and e.properties.door_kind == DoorKind.GARAGE for e in els)
    roofs = [e for e in els if isinstance(e, Roof)]
    assert len(roofs) >= 2 and all(r.properties.roof_type == RoofType.HIP for r in roofs)
    assert roofs[0].name == "Roof" and any(r.name == "Garage roof" for r in roofs)
    upper = model.levels[1].id
    assert sum(isinstance(e, Window) and e.level_id == upper for e in els) >= 4
    assert any(isinstance(e, Slab) and e.level_id == upper for e in els)
    assert any(isinstance(e, Furniture) for e in els)


def test_completion_is_deterministic() -> None:
    a, _ = _complete_sheet()
    b, _ = _complete_sheet()
    assert a.model_dump(mode="json") == b.model_dump(mode="json")


def _stair_house() -> PlanReading:
    """A 12 x 7 m image: living 5 x 5, a 2.5 x 5 stair hall, bedroom 3 x 5 (sizes written)."""

    def room(ref: str, name: str, x0: float, x1: float, kind: str, w: float) -> dict[str, object]:
        return {
            "ref": ref,
            "name": name,
            "room_type": kind,
            "written_size": f"{w} x 5",
            "width_m": w,
            "depth_m": 5.0,
            "box": {"x0": x0, "y0": 1 / 7, "x1": x1, "y1": 6 / 7},
        }

    return PlanReading.model_validate(
        {
            "is_floor_plan": True,
            "rooms": [
                room("R1", "LIVING", 0.5 / 12, 5.5 / 12, "living", 5.0),
                room("R2", "STAIR", 5.5 / 12, 8.0 / 12, "staircase", 2.5),
                room("R3", "BEDROOM", 8.0 / 12, 11.0 / 12, "bedroom", 3.0),
            ],
            "doors": [
                {"a": "R1", "b": "outside"},
                {"a": "R1", "b": "R2"},
                {"a": "R2", "b": "R3"},
            ],
            "windows": [
                {"room": "R1", "side": "bottom"},
                {"room": "R1", "side": "left"},
                {"room": "R3", "side": "right"},
            ],
        }
    )


def test_a_two_storey_house_gets_a_stair_and_a_slab_opening_over_it() -> None:
    base = _base(_stair_house(), 7 / 12)
    done = complete_building(
        base, CompleteOptions(id_namespace=NS, storeys=2, roof_type=RoofType.HIP), PROFILE
    )
    assert _errors(done.model) == []
    (stair,) = [e for e in done.model.elements if isinstance(e, Stair)]
    upper = done.model.levels[1].id
    (slab,) = [e for e in done.model.elements if isinstance(e, Slab) and e.level_id == upper]
    assert len(slab.properties.holes) == 1
    assert stair.properties.to_level_id == upper
    # A rectangular house: one hip roof; facades without elevations stack their windows.
    assert len([e for e in done.model.elements if isinstance(e, Roof)]) == 1
    assert any("above the ground-floor windows" in n for n in done.notes)


def test_a_single_storey_pitched_roof_covers_any_rectilinear_outline() -> None:
    """Before §6.4 a pitched roof was built only over rectangles; now one per rectangle."""
    base = _base(upper_floor(), UPPER_FLOOR_ASPECT)
    done = complete_building(
        base, CompleteOptions(id_namespace=NS, roof_type=RoofType.GABLE), PROFILE
    )
    assert _errors(done.model) == []
    roofs = [e for e in done.model.elements if isinstance(e, Roof)]
    assert len(roofs) >= 2 and all(r.properties.roof_type == RoofType.GABLE for r in roofs)


def test_a_flat_roofed_single_storey_house_keeps_one_flat_roof_and_is_furnished() -> None:
    done = complete_building(_base(small_house(), 0.5), CompleteOptions(id_namespace=NS), PROFILE)
    assert _errors(done.model) == []
    assert len(done.model.levels) == 1
    (roof,) = [e for e in done.model.elements if isinstance(e, Roof)]
    assert roof.properties.roof_type == RoofType.FLAT
    assert any(isinstance(e, Furniture) for e in done.model.elements)
