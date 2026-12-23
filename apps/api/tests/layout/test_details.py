"""Facade details (spec 1.5.0, composition.plinth / gable_skin, docs/3d-engine.md §16.24): a
base band along the foot of the ground storey and the cladding of the gable ends. Appearance
only — every other element is unchanged — and kept only if valid and rules-clean."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.modules.building.elements import Roof, Wall
from app.modules.building.enums import RoofType, WallKind
from app.modules.building.facades import facade_of_wall
from app.modules.building.fingerprint import geometry_sha256
from app.modules.building.specification import (
    BuildingSpecification,
    Composition,
    FacadeSide,
    PlinthDesign,
)
from app.modules.building.validation import errors, validate_model
from app.modules.layout.compose import in_model_frame
from app.modules.layout.config import LayoutConfig
from app.modules.layout.details import apply_details
from app.modules.layout.engine import LayoutResult, generate_layout
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
FAMILY = json.loads((DATA / "fixtures/specs/01-family-house-280.spec.json").read_text("utf-8"))


def _spec(composition: dict[str, Any] | None, **roof: Any) -> BuildingSpecification:
    raw = json.loads(json.dumps(FAMILY))
    raw["design"] = {**(raw.get("design") or {}), "composition": composition}
    if roof:
        raw["style"]["roof"] = roof
    return BuildingSpecification.model_validate(raw)


def _run(spec: BuildingSpecification) -> LayoutResult:
    return generate_layout(
        spec, PROFILE, id_namespace=uuid.UUID(int=7), seed=0, material_ids=MATERIALS
    )


@pytest.fixture(scope="module")
def plain() -> LayoutResult:
    return _run(_spec(None, type="gable"))


def _walls(result: LayoutResult) -> list[Wall]:
    return [e for e in result.model.elements if isinstance(e, Wall)]


def test_the_plinth_runs_along_the_ground_storey_only(plain: LayoutResult) -> None:
    spec = _spec({"plinth": {"height_m": 0.7, "skin": "stone"}}, type="gable")
    result = apply_details(plain.model, spec, PROFILE, LayoutConfig(), materials=MATERIALS)
    ground = result.model.levels[0].id
    banded = [w for w in _walls_of(result.model) if w.properties.plinth_height is not None]
    assert banded
    for w in _walls_of(result.model):
        outside = w.properties.wall_kind == WallKind.EXTERIOR and w.level_id == ground
        assert (w.properties.plinth_height is not None) == outside
    assert {w.properties.plinth_material_id for w in banded} == {"cladding_stone"}
    assert {w.properties.plinth_height for w in banded} == {0.7}
    assert any("base band" in n for n in result.notes)
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    assert check_model(result.model, PROFILE) == []


def _walls_of(model: Any) -> list[Wall]:
    return [e for e in model.elements if isinstance(e, Wall)]


def test_the_plinth_can_stay_on_some_facades(plain: LayoutResult) -> None:
    spec = _spec({"plinth": {"skin": "brick", "facades": ["front"]}}, type="gable")
    result = apply_details(plain.model, spec, PROFILE, LayoutConfig(), materials=MATERIALS)
    banded = [w for w in _walls_of(result.model) if w.properties.plinth_height is not None]
    assert banded
    assert {facade_of_wall(w.properties.wall_kind, w.rotation.z) for w in banded} == {
        FacadeSide.FRONT
    }


def test_gable_ends_are_clad(plain: LayoutResult) -> None:
    spec = _spec({"gable_skin": "timber_cladding"}, type="gable")
    result = apply_details(plain.model, spec, PROFILE, LayoutConfig(), materials=MATERIALS)
    gables = [
        e
        for e in result.model.elements
        if isinstance(e, Roof) and e.properties.roof_type == RoofType.GABLE
    ]
    assert gables and {g.properties.gable_material_id for g in gables} == {"cladding_timber"}
    flat = [
        e
        for e in result.model.elements
        if isinstance(e, Roof) and e.properties.roof_type == RoofType.FLAT
    ]
    assert all(r.properties.gable_material_id is None for r in flat)


def test_gable_cladding_on_a_flat_house_is_reported() -> None:
    result = _run(_spec({"gable_skin": "brick"}, type="flat"))
    assert any(
        w.code == "LAYOUT_DETAIL_SKIPPED" and w.path == "/design/composition/gable_skin"
        for w in result.warnings
    )


def test_details_change_nothing_else(plain: LayoutResult) -> None:
    spec = _spec({"plinth": {}, "gable_skin": "brick"}, type="gable")
    result = apply_details(plain.model, spec, PROFILE, LayoutConfig(), materials=MATERIALS)

    def stripped(model: Any) -> list[str]:
        out = []
        for el in model.elements:
            props = el.properties.model_copy(
                update={
                    k: None
                    for k in ("plinth_height", "plinth_material_id", "gable_material_id")
                    if hasattr(el.properties, k)
                }
            )
            out.append(el.model_copy(update={"properties": props}).model_dump_json())
        return out

    assert stripped(result.model) == stripped(plain.model)


def test_without_details_the_fingerprint_is_unchanged(plain: LayoutResult) -> None:
    same = apply_details(plain.model, _spec(None), PROFILE, LayoutConfig(), materials=MATERIALS)
    assert geometry_sha256(same.model) == geometry_sha256(plain.model)


def test_the_engine_builds_both() -> None:
    result = _run(
        _spec({"plinth": {"height_m": 0.6}, "gable_skin": "timber_cladding"}, type="gable")
    )
    assert sum("base band" in n or "Gable ends clad" in n for n in result.notes) == 2
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    assert check_model(result.model, PROFILE) == []


def test_imported_fronts_turn_the_plinth_facades() -> None:
    comp = Composition(plinth=PlinthDesign(facades=[FacadeSide.FRONT]))
    turned = in_model_frame(comp, "east")
    assert turned.plinth is not None and turned.plinth.facades != [FacadeSide.FRONT]
    assert in_model_frame(comp, "south").plinth == comp.plinth


def test_a_plinth_needs_both_values() -> None:
    wall = next(
        e
        for e in _run(_spec(None)).model.elements
        if isinstance(e, Wall) and e.properties.wall_kind == WallKind.EXTERIOR
    )
    with pytest.raises(ValueError, match="both its height and its material"):
        wall.properties.model_validate(
            {**wall.properties.model_dump(), "plinth_height": 0.5, "plinth_material_id": None}
        )
