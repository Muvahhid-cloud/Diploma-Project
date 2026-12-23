"""Whole-sheet reading (docs/plan-import.md §6.3): views, building facts, plan choice, the pitched
roof the elevations show."""

import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.modules.ai.plan_reading import plan_crops
from app.modules.building.elements import Roof
from app.modules.building.enums import RoofType
from app.modules.building.validation import validate_model
from app.modules.plan_import.domain.build import BuildOptions, build_model
from app.modules.plan_import.domain.fit import apply_room_types, fit_reading
from app.modules.plan_import.domain.reading import Box
from app.modules.plan_import.domain.recognize import RecognizeConfig, recognize
from app.modules.plan_import.domain.sheet import (
    BuildingFacts,
    ImportReading,
    SheetReading,
    sheet_choices,
    sheet_summary,
)
from app.shared.data_files import material_ids
from tests.plan_import.readings import composite_sheet, single_plan_sheet, small_house, view

DATA = Path(__file__).resolve().parents[4] / "data"
NS = uuid.UUID("5f8c8e2a-3b1d-4a77-9e0b-1f2a3b4c5d6e")
SMALL_HOUSE_ASPECT = 0.5


def _sheet(data: dict[str, Any]) -> SheetReading:
    return SheetReading.model_validate(data)


def test_every_view_is_counted_in_the_summary() -> None:
    sheet = _sheet(composite_sheet())
    assert sheet_summary(sheet) == ("2 floor plans, 2 elevations, 1 foundation plan and 1 detail")
    assert sheet_summary(_sheet({"is_architectural": True})) == "no drawings"


def test_only_the_main_buildings_floor_plans_are_read_lowest_storey_first() -> None:
    sheet = _sheet(
        {
            "is_architectural": True,
            "views": [
                view("V1", "floor_plan", (0.5, 0.0, 1.0, 0.5), "First floor", 1),
                view("V2", "floor_plan", (0.0, 0.0, 0.5, 0.5), "Ground floor", 0),
                view("V3", "floor_plan", (0.0, 0.5, 0.5, 1.0), "Other flat", None, False),
                view("V4", "elevation", (0.5, 0.5, 1.0, 1.0)),
            ],
        }
    )
    crops = plan_crops(sheet)
    assert [v.ref for v, _ in crops] == ["V2", "V1"]
    # Cropped with a margin (AI boxes are a few percent off), clamped to the sheet.
    assert crops[0][1] == Box(x0=0.0, y0=0.0, x1=0.53, y1=0.53)


def test_a_plan_that_fills_the_sheet_is_read_from_the_whole_image() -> None:
    ((only, box),) = plan_crops(_sheet(single_plan_sheet()))
    assert only.ref == "V1" and box == Box(x0=0, y0=0, x1=1, y1=1)


def test_written_heights_and_roof_become_build_options() -> None:
    facts = BuildingFacts.model_validate(composite_sheet()["building"])
    choices = sheet_choices(facts, user_storey_height=None, floor_slab_thickness=0.3)
    assert choices.storey_height == 3.0  # 2.7 m ceiling + the floor build-up
    assert choices.roof_type == RoofType.HIP and choices.roof_pitch_deg == 22.5
    assert any("ceiling height" in a for a in choices.applied)
    assert any("Hip roof" in a for a in choices.applied)


def test_the_users_height_wins_and_odd_written_heights_are_reported() -> None:
    facts = BuildingFacts(floor_to_floor_m=5.5)
    assert (
        sheet_choices(facts, user_storey_height=2.8, floor_slab_thickness=0.3).storey_height == 2.8
    )
    choices = sheet_choices(facts, user_storey_height=None, floor_slab_thickness=0.3)
    assert choices.storey_height is None  # not clamped silently
    assert "outside" in choices.applied[0]
    nothing = sheet_choices(BuildingFacts(), user_storey_height=None, floor_slab_thickness=0.3)
    assert nothing.storey_height is None and nothing.roof_type == RoofType.FLAT
    assert nothing.applied == []


def test_the_plan_to_build_is_the_requested_one_or_the_lowest_storey() -> None:
    plan = small_house().model_dump(mode="json")
    reading = ImportReading.model_validate(
        {
            "sheet": {
                "is_architectural": True,
                "views": [
                    view("V1", "floor_plan", (0.5, 0, 1, 1), "First floor", 1),
                    view("V2", "floor_plan", (0, 0, 0.5, 1), "Ground floor", 0),
                ],
            },
            "plans": [
                {"view": "V1", "crop": {"x0": 0.5, "y0": 0, "x1": 1, "y1": 1}, "reading": plan},
                {"view": "V2", "crop": {"x0": 0, "y0": 0, "x1": 0.5, "y1": 1}, "reading": plan},
            ],
        }
    )
    chosen = reading.plan(None)
    assert chosen is not None and chosen.view == "V2"
    picked = reading.plan("V1")
    assert picked is not None and picked.view == "V1"
    assert reading.plan("V9") is None


def test_a_plan_reading_must_belong_to_a_view_on_the_sheet() -> None:
    with pytest.raises(ValidationError, match="unknown view"):
        ImportReading.model_validate(
            {
                "sheet": {"is_architectural": True, "views": []},
                "plans": [
                    {
                        "view": "V1",
                        "crop": {"x0": 0, "y0": 0, "x1": 1, "y1": 1},
                        "reading": small_house().model_dump(mode="json"),
                    }
                ],
            }
        )


def _small_house_model(roof: RoofType, pitch: float | None = None) -> Any:
    fit = fit_reading(small_house(), aspect=SMALL_HOUSE_ASPECT)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    return build_model(plan, BuildOptions(id_namespace=NS, roof_type=roof, roof_pitch_deg=pitch))


def test_a_rectangular_house_gets_the_pitched_roof_of_the_elevations() -> None:
    model = _small_house_model(RoofType.HIP, 22.5)
    errors = [
        i for i in validate_model(model, material_ids=material_ids(DATA)) if i.severity == "error"
    ]
    assert errors == []
    (roof,) = [e for e in model.elements if isinstance(e, Roof)]
    assert roof.properties.roof_type == RoofType.HIP
    assert roof.properties.pitch_deg == 22.5 and roof.properties.parapet_height == 0
    assert roof.dimensions.overhang > 0


def test_a_pitched_roof_is_not_forced_onto_a_non_rectangular_outline() -> None:
    from tests.plan_import.readings import UPPER_FLOOR_ASPECT, upper_floor

    fit = fit_reading(upper_floor(), aspect=UPPER_FLOOR_ASPECT)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    model = build_model(plan, BuildOptions(id_namespace=NS, roof_type=RoofType.GABLE))
    (roof,) = [e for e in model.elements if isinstance(e, Roof)]
    assert roof.properties.roof_type == RoofType.FLAT
