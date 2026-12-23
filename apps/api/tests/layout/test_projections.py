"""A part of a facade brought forward (spec 1.5.0, composition.projections, A3,
docs/3d-engine.md §16.25): a front wing or bay over the storeys asked for, the rooms behind it
grown into it, the slabs following, its own roof and glazed front. Every result is valid and
rules-clean or the house is unchanged and the reason reported; a place that cannot be built
moves to another place on the same facade (reported), never silently."""

import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.modules.building.elements import Roof, Room, Slab, Wall, Window
from app.modules.building.enums import RoofType, SlabKind
from app.modules.building.specification import BuildingSpecification, Composition, Projection
from app.modules.building.validation import errors, validate_model
from app.modules.layout.compose import in_model_frame
from app.modules.layout.config import LayoutConfig
from app.modules.layout.engine import LayoutResult, generate_layout
from app.modules.layout.projections import apply_projections
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SPECS = DATA / "fixtures/specs"
FAMILY = json.loads((SPECS / "01-family-house-280.spec.json").read_text("utf-8"))
BUNGALOW = json.loads((SPECS / "02-compact-bungalow-90.spec.json").read_text("utf-8"))


def _spec(raw: dict[str, Any], projections: list[dict[str, Any]], roof: str) -> Any:
    raw = json.loads(json.dumps(raw))
    raw["design"] = {**(raw.get("design") or {}), "composition": {"projections": projections}}
    raw["style"]["roof"] = {"type": roof}
    return BuildingSpecification.model_validate(raw)


def _run(raw: dict[str, Any], projections: list[dict[str, Any]], roof: str = "hip") -> LayoutResult:
    return generate_layout(
        _spec(raw, projections, roof),
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=0,
        material_ids=MATERIALS,
    )


def _clean(result: LayoutResult) -> None:
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    assert check_model(result.model, PROFILE) == []


@pytest.fixture(scope="module")
def wing() -> LayoutResult:
    return _run(FAMILY, [{"place": "centre", "depth_m": 2.5, "roof": "gable", "pitch_deg": 40}])


def test_a_two_storey_front_wing_with_a_gable_roof(wing: LayoutResult) -> None:
    roof = next(e for e in wing.model.elements if e.semantic_key == "roof:projection:1")
    assert isinstance(roof, Roof)
    assert roof.properties.roof_type == RoofType.GABLE and roof.properties.pitch_deg == 40
    assert roof.properties.ridge_axis == "y"  # the gable end faces the street
    fronts = [
        e
        for e in wing.model.elements
        if isinstance(e, Wall) and re.fullmatch(r"wall:ext:L\d:S:projection:1", e.semantic_key)
    ]
    assert len(fronts) == 2  # both storeys came forward
    assert any("projection on the centre of the front facade was built" in n for n in wing.notes)
    _clean(wing)


def test_rooms_and_slabs_grow_into_it(wing: LayoutResult) -> None:
    plain = _run(FAMILY, [])

    def areas(result: LayoutResult) -> float:
        return sum(
            e.dimensions.area
            for e in result.model.elements
            if isinstance(e, Room) and e.properties.zone.value != "exterior"
        )

    def ground_slab(result: LayoutResult) -> float:
        return sum(
            e.dimensions.area
            for e in result.model.elements
            if isinstance(e, Slab) and e.properties.slab_kind == SlabKind.GROUND
        )

    assert areas(wing) > areas(plain) + 2 * 2.5 * 2.0  # two storeys, at least 2 m wide
    assert ground_slab(wing) > ground_slab(plain)


def test_the_bay_front_is_glazed(wing: LayoutResult) -> None:
    front_ids = {
        e.id
        for e in wing.model.elements
        if isinstance(e, Wall) and re.fullmatch(r"wall:ext:L\d:S:projection:1", e.semantic_key)
    }
    windows = [
        e
        for e in wing.model.elements
        if isinstance(e, Window)
        and any(r.kind.value == "hosted_by" and r.target_id in front_ids for r in e.relationships)
    ]
    assert windows


def test_a_one_storey_house_gets_a_gabled_front_wing() -> None:
    result = _run(BUNGALOW, [{"place": "left", "depth_m": 2.0, "roof": "gable"}], "gable")
    assert any(e.semantic_key == "roof:projection:1" for e in result.model.elements)
    _clean(result)


def test_a_place_that_cannot_be_built_moves_and_is_reported() -> None:
    result = _run(FAMILY, [{"place": "left", "depth_m": 2.5, "roof": "gable"}])
    moved = [w for w in result.warnings if w.code == "LAYOUT_PROJECTION_MOVED"]
    built = [n for n in result.notes if "projection" in n and "was built" in n]
    assert (moved and built) or [
        w for w in result.warnings if w.code == "LAYOUT_PROJECTION_SKIPPED"
    ]
    _clean(result)


def test_without_projections_nothing_changes() -> None:
    plain = _run(FAMILY, [])
    same = apply_projections(
        plain.model,
        _spec(FAMILY, [], "hip"),
        PROFILE,
        LayoutConfig(),
        materials=MATERIALS,
        id_namespace=uuid.UUID(int=7),
    )
    assert same.model is plain.model and not same.notes and not same.warnings


def test_deterministic() -> None:
    request = [{"place": "right", "depth_m": 1.5, "roof": "hip"}]
    assert _run(FAMILY, request).model == _run(FAMILY, request).model


def test_imported_fronts_turn_the_projection_facade() -> None:
    comp = Composition(projections=[Projection()])
    assert in_model_frame(comp, "east").projections[0].facade.value != "front"
    assert in_model_frame(comp, "south").projections[0].facade.value == "front"


@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    place=st.sampled_from(["left", "centre", "right"]),
    depth=st.sampled_from([0.8, 1.5, 2.5, 4.0]),
    storeys=st.sampled_from(["all", "ground"]),
    roof=st.sampled_from(["gable", "hip", "flat", "shed"]),
    facade=st.sampled_from(["front", "rear"]),
)
def test_any_projection_is_built_valid_or_reported(
    place: str, depth: float, storeys: str, roof: str, facade: str
) -> None:
    result = _run(
        FAMILY,
        [
            {
                "place": place,
                "depth_m": depth,
                "storeys": storeys,
                "roof": roof,
                "facade": facade,
            }
        ],
    )
    _clean(result)
    built = any("projection" in n and "was built" in n for n in result.notes)
    skipped = any(w.code == "LAYOUT_PROJECTION_SKIPPED" for w in result.warnings)
    assert built != skipped


def test_two_front_gables_on_one_facade() -> None:
    """A cross-gabled front (user sheet 2026-12-22): two shallow two-storey projections with
    gable roofs; the second finds the facade line split by the first and still fits."""
    raw = json.loads((SPECS / "05-three-storey-villa-360.spec.json").read_text("utf-8"))
    result = _run(
        raw,
        [
            {"place": "left", "depth_m": 0.8, "roof": "gable"},
            {"place": "right", "depth_m": 0.8, "roof": "gable"},
        ],
    )
    keys = {e.semantic_key for e in result.model.elements}
    assert {"roof:projection:1", "roof:projection:2"} <= keys
    _clean(result)
