"""Pitched porch roofs and covered balconies (spec 1.5.0, features.porch / balconies[].covered,
docs/3d-engine.md §16.23).

A porch roof can be a gable (its end facing out) or a lean-to rising toward the house, on
metal, timber or stone posts; it stays below the windows and roofs above the entrance (pitch
lowered, or flat and reported). A top-storey balcony can get its own roof on posts from the
ground, below the main roof's eaves. Every change is kept only if valid and rules-clean."""

import json
import math
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.modules.building.elements import Column, Roof
from app.modules.building.enums import RoofType
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout.engine import LayoutResult, generate_layout
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SPECS = DATA / "fixtures/specs"
FAMILY = json.loads((SPECS / "01-family-house-280.spec.json").read_text("utf-8"))
BUNGALOW = json.loads((SPECS / "02-compact-bungalow-90.spec.json").read_text("utf-8"))


def _run(raw: dict[str, Any], features: dict[str, Any], **style: Any) -> LayoutResult:
    raw = json.loads(json.dumps(raw))
    raw.setdefault("features", {}).update(features)
    if style:
        raw.setdefault("style", {}).update(style)
    return generate_layout(
        BuildingSpecification.model_validate(raw),
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=0,
        material_ids=MATERIALS,
    )


def _el(result: LayoutResult, key: str) -> Any:
    (el,) = [e for e in result.model.elements if e.semantic_key == key]
    return el


def _clean(result: LayoutResult) -> None:
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    assert check_model(result.model, PROFILE) == []


@pytest.fixture(scope="module")
def gabled() -> LayoutResult:
    return _run(
        FAMILY,
        {
            "porch": {
                "roof": "gable",
                "pitch_deg": 35,
                "posts": "timber",
                "covering": "tiles_terracotta",
            }
        },
    )


def test_a_gabled_porch_on_timber_posts(gabled: LayoutResult) -> None:
    roof: Roof = _el(gabled, "roof:porch")
    assert roof.properties.roof_type == RoofType.GABLE and roof.properties.pitch_deg == 35
    assert roof.material_id == "roof_terracotta"
    posts = [
        e for e in gabled.model.elements if isinstance(e, Column) and "porch" in e.semantic_key
    ]
    assert len(posts) == 2 and all(p.material_id == "wood" for p in posts)
    # The gable end faces out: the ridge runs from the (front) wall, across the street.
    assert roof.properties.ridge_axis == "y"
    assert any("gable roof 35°" in n for n in gabled.notes)
    _clean(gabled)


def test_the_porch_roof_stays_below_the_windows_above(gabled: LayoutResult) -> None:
    roof: Roof = _el(gabled, "roof:porch")
    pts = [(roof.position.x + p.x, roof.position.y + p.y) for p in roof.properties.outline]
    span = max(x for x, _ in pts) - min(x for x, _ in pts)
    ridge_top = roof.position.z + math.tan(math.radians(35)) * span / 2
    upper = gabled.model.levels[1].elevation
    assert ridge_top < upper + 0.9  # below any upper-floor sill (the profile's lowest)


def test_a_lean_to_porch_rises_toward_the_house() -> None:
    result = _run(FAMILY, {"porch": {"roof": "shed", "posts": "stone"}})
    roof: Roof = _el(result, "roof:porch")
    assert roof.properties.roof_type == RoofType.SHED
    assert roof.properties.high_side == "N"  # the front wall stands north of the porch
    assert _el(result, "column:porch:1").material_id == "cladding_stone"
    _clean(result)


def test_a_pitched_porch_that_does_not_fit_is_built_flat_and_reported() -> None:
    result = _run(BUNGALOW, {"porch": {"roof": "gable", "pitch_deg": 40}})
    assert _el(result, "roof:porch").properties.roof_type == RoofType.FLAT
    assert any(
        w.code == "LAYOUT_TREATMENT_SKIPPED" and "built flat" in w.message for w in result.warnings
    )
    _clean(result)


def test_the_default_porch_is_unchanged() -> None:
    """1.3.0 porches (no roof given) still get a flat roof on metal posts."""
    result = _run(FAMILY, {"porch": {}})
    assert _el(result, "roof:porch").properties.roof_type == RoofType.FLAT
    assert _el(result, "column:porch:1").material_id == "roof_trim"


@pytest.mark.parametrize("main", ["hip", "flat"])
@pytest.mark.parametrize("cover", [{"roof": "shed"}, {"roof": "flat", "posts": "metal"}])
def test_a_top_storey_balcony_gets_a_roof_on_posts(main: str, cover: dict[str, Any]) -> None:
    result = _run(
        FAMILY,
        {"balconies": [{"level": 1, "attached_to": "master_bedroom", "covered": cover}]},
        roof={"type": main},
    )
    roof: Roof = _el(result, "roof:balcony_0")
    assert roof.properties.roof_type == RoofType(cover["roof"])
    posts = [
        e for e in result.model.elements if isinstance(e, Column) and "balcony_0" in e.semantic_key
    ]
    assert len(posts) == 2
    floor = result.model.levels[1].elevation
    # Posts stand on the ground and reach above the balcony with headroom.
    assert all(p.level_id == result.model.levels[0].id and p.position.z == 0 for p in posts)
    assert all(p.dimensions.height - floor >= 2.1 for p in posts)
    assert any("Balcony 1 is covered" in n for n in result.notes)
    _clean(result)


def test_only_a_top_storey_balcony_is_roofed() -> None:
    raw = json.loads(json.dumps(FAMILY))
    raw["targets"]["storeys"] = 3
    raw["targets"]["gross_floor_area_m2"] = 360
    result = _run(raw, {"balconies": [{"level": 1, "covered": {"roof": "shed"}}]})
    assert not [e for e in result.model.elements if e.semantic_key == "roof:balcony_0"]
    assert any(
        w.path == "/features/balconies/0/covered" and "top-storey" in w.message
        for w in result.warnings
    )
    _clean(result)


def test_deterministic() -> None:
    features = {
        "porch": {"roof": "gable", "posts": "timber"},
        "balconies": [{"level": 1, "covered": {"roof": "shed"}}],
    }
    assert _run(FAMILY, features).model == _run(FAMILY, features).model


def test_a_porch_beside_a_front_wing_narrows_instead_of_vanishing() -> None:
    """Regression (user import 2026-12-22): the AI self-check added a front wing next to the
    entrance; the porch reached into the wing's ground slab and was dropped. It now narrows
    toward the door and stays."""
    raw = json.loads((SPECS / "09-small-two-storey-120.spec.json").read_text("utf-8"))
    raw["targets"] = {"storeys": 2, "gross_floor_area_m2": 200}
    raw["style"]["roof"] = {"type": "gable", "pitch_deg": 35}
    raw["design"] = {
        "composition": {"projections": [{"place": "left", "depth_m": 2.0, "roof": "gable"}]}
    }
    result = _run(raw, {"porch": {"roof": "gable", "posts": "timber"}, "garage": {"cars": 1}})
    keys = {e.semantic_key for e in result.model.elements}
    assert {"roof:porch", "roof:projection:1"} <= keys
    _clean(result)
