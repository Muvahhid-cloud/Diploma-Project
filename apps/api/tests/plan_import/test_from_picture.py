"""A house from pictures alone (docs/plan-import.md §6.6). User test 2026-11-16: a render of a
two-storey red-brick house, and an elevation sheet with no floor plan; both were refused with
NO_FLOOR_PLAN. Readings scripted from what the AI read on them (no paid API)."""

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.building.elements import Roof, Room, Wall, Window
from app.modules.building.enums import RoofType, WallKind
from app.modules.building.specification import SpecRoomType
from app.modules.plan_import.adapters.image import PlanImage
from app.modules.plan_import.domain.from_picture import spec_from_pictures
from app.modules.plan_import.domain.sheet import ImportReading, SheetReading
from app.modules.plan_import.schemas import ImportOptions
from app.modules.plan_import.service import _from_reading

PROJECT = SimpleNamespace(id=uuid.UUID(int=7), rules_profile_id="generic-residential@1")


def _render_sheet(**building: Any) -> dict[str, Any]:
    """The red-brick render (as read live, sheet-reading@3: no size estimates)."""
    return {
        "is_architectural": True,
        "views": [
            {
                "ref": "V1",
                "kind": "render",
                "box": {"x0": 0, "y0": 0, "x1": 1, "y1": 1},
                "summary": "Perspective render of a two-storey brick house with hipped roof.",
                "main_building": True,
            }
        ],
        "building": {
            "storeys": 2,
            "roof_type": "hip",
            "garage": False,
            "facade_material": "brick",
            "facade_color": "#6b3b30",
            "roof_color": "#5b5f55",
            "window_frame_color": "#f0f0ec",
            **building,
        },
        "elevations": [],
    }


def _elevation_sheet() -> dict[str, Any]:
    """Two elevations + an axonometry, overall sizes written (8 580 and 14 770 mm)."""
    view = {"box": {"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.5}, "main_building": True}
    return {
        "is_architectural": True,
        "views": [
            {**view, "ref": "V1", "kind": "elevation", "summary": "Facade 7-1 (front)."},
            {**view, "ref": "V2", "kind": "elevation", "summary": "Facade I-A (side)."},
            {**view, "ref": "V3", "kind": "render", "summary": "Axonometry of the facade."},
        ],
        "building": {
            "storeys": 2,
            "roof_type": "hip",
            "garage": False,
            "facade_material": "brick",
            "facade_color": "#d8d2ca",
            "roof_color": "#55575b",
            "window_frame_color": "#3a3d42",
            "architectural_style": "contemporary",
            "estimated_width_m": 8.58,
            "estimated_depth_m": 14.77,
            "estimated_bedrooms": 3,
        },
        "elevations": [],
    }


def _import(sheet: dict[str, Any]) -> Any:
    reading = ImportReading.model_validate({"sheet": sheet, "plans": []})
    return _from_reading(reading, PlanImage(b"", 800, 500), ImportOptions(), PROJECT, "House", None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "sheet", [_render_sheet(), _elevation_sheet()], ids=["render", "elevations"]
)
def test_a_house_is_designed_from_pictures_alone(sheet: dict[str, Any]) -> None:
    result = _import(sheet)
    assert result.can_import, result.sheet.applied
    model = result.model
    assert [i.message for i in result.issues if i.severity == "error"] == []
    assert len(model.levels) == 2
    rooms = [e for e in model.elements if isinstance(e, Room)]
    assert sum(r.properties.room_type == "bedroom" for r in rooms) >= 2
    roofs = [e for e in model.elements if isinstance(e, Roof)]
    assert roofs and all(r.properties.roof_type == RoofType.HIP for r in roofs)
    color = sheet["building"]["facade_color"]
    exterior = [
        e
        for e in model.elements
        if isinstance(e, Wall) and e.properties.wall_kind == WallKind.EXTERIOR
    ]
    assert exterior and all(w.properties.finish_right_color == color for w in exterior)
    assert result.sheet.applied[0].startswith("No floor plan on the sheet")
    assert result.plan.warnings == []


def test_pictures_choose_the_closest_roof_and_frames() -> None:
    model = _import(_render_sheet()).model
    assert {e.material_id for e in model.elements if isinstance(e, Roof)} == {"roof"}
    frames = {e.properties.frame_material_id for e in model.elements if isinstance(e, Window)}
    assert frames == {"window_frame_white"}


def test_written_facade_sizes_set_the_floor_area_and_the_footprint() -> None:
    sheet = SheetReading.model_validate(_elevation_sheet())
    wanted = spec_from_pictures(
        sheet, name="House", storey_height=None, roof_type=RoofType.HIP, roof_pitch_deg=None
    )
    first = wanted.attempts[0]
    assert first.targets.gross_floor_area_m2 == round(8.58 * 14.77 * 2)
    assert first.targets.max_footprint_width_m == pytest.approx(10.1)
    bedrooms = next(r for r in first.rooms if r.type == SpecRoomType.BEDROOM)
    assert bedrooms.count == 3 and bedrooms.level == 1
    assert any(a.path == "/targets/gross_floor_area_m2" for a in first.assumptions)


def test_the_import_builds_exactly_what_was_previewed() -> None:
    a, b = _import(_render_sheet()).model, _import(_render_sheet()).model
    assert a.model_dump_json() == b.model_dump_json()


def test_a_sheet_without_any_picture_of_the_house_is_still_refused() -> None:
    sheet = _render_sheet()
    sheet["views"][0]["kind"] = "detail"
    result = _import(sheet)
    assert not result.can_import
    assert [w.code for w in result.plan.warnings] == ["NO_FLOOR_PLAN"]


def test_a_porch_and_a_covered_balcony_seen_in_the_picture_are_built() -> None:
    """sheet-reading@9 (spec 1.5.0): the porch and balconies the photo shows reach the house."""
    result = _import(
        _render_sheet(
            porch={"roof": "gable", "pitch_deg": 35, "posts": "timber"},
            balconies=[{"level": 1, "side": "garden", "covered": {"roof": "shed"}}],
        )
    )
    assert result.can_import, result.sheet.applied
    keys = {e.semantic_key for e in result.model.elements}
    assert {"roof:porch", "slab:balcony_0", "roof:balcony_0"} <= keys
    porch = next(e for e in result.model.elements if e.semantic_key == "roof:porch")
    assert isinstance(porch, Roof) and porch.properties.roof_type == RoofType.GABLE
    assert any("covered porch" in a for a in result.sheet.applied)
    assert [i.message for i in result.issues if i.severity == "error"] == []


def test_a_garage_seen_inside_the_house_is_built_inside() -> None:
    """sheet-reading@10 (spec 1.5.0): garage_integrated brings the garage into the house."""
    result = _import(_render_sheet(garage=True, garage_integrated=True))
    assert result.can_import, result.sheet.applied
    keys = {e.semantic_key for e in result.model.elements}
    assert "roof:garage" not in keys
    assert any(k.startswith("room:L1:above_garage") for k in keys)
