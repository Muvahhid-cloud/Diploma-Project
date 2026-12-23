"""An integrated garage (spec 1.5.0, features.garage.integrated, docs/3d-engine.md §16.26): the
garage inside the house — under the upper storey with a room above it, or under the main roof
of a one-storey house — instead of a low annex beside it. Kept only if valid and rules-clean;
otherwise it stays beside the house and the reason is reported."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.modules.building.elements import Door, Roof, Room, Slab, Wall
from app.modules.building.enums import RelationshipKind, RoomType
from app.modules.building.geometry import to_absolute
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.layout.engine import LayoutResult, generate_layout
from app.modules.layout.garage import integrate_garage
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SPECS = DATA / "fixtures/specs"


def _raw(name: str, integrated: bool = True, roof: str = "hip") -> dict[str, Any]:
    raw: dict[str, Any] = json.loads((SPECS / f"{name}.spec.json").read_text("utf-8"))
    features = raw.setdefault("features", {})
    cars = (features.get("garage") or {}).get("cars", 1)
    features["garage"] = {"cars": cars, "integrated": integrated}
    raw["style"]["roof"] = {"type": roof}
    return raw


def _run(raw: dict[str, Any]) -> LayoutResult:
    return generate_layout(
        BuildingSpecification.model_validate(raw),
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=0,
        material_ids=MATERIALS,
    )


def _clean(result: LayoutResult) -> None:
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    assert check_model(result.model, PROFILE) == []


def _rooms(result: LayoutResult, kind: RoomType) -> list[Room]:
    return [
        e for e in result.model.elements if isinstance(e, Room) and e.properties.room_type == kind
    ]


@pytest.fixture(scope="module")
def two_storey() -> LayoutResult:
    return _run(_raw("01-family-house-280"))


def test_a_two_storey_house_gets_a_room_above_its_garage(two_storey: LayoutResult) -> None:
    assert any("garage is inside the house, under the upper storey" in n for n in two_storey.notes)
    assert not any(
        e.semantic_key == "roof:garage" for e in two_storey.model.elements
    )  # its own roof is gone
    (above,) = [
        e
        for e in two_storey.model.elements
        if isinstance(e, Room) and e.semantic_key == "room:L1:above_garage"
    ]
    (garage,) = _rooms(two_storey, RoomType.GARAGE)
    over = to_absolute(above.properties.boundary, above.position, above.rotation)
    under = to_absolute(garage.properties.boundary, garage.position, garage.rotation)
    # Above the garage: the same x range.
    assert {round(x, 3) for x, _ in over} == {round(x, 3) for x, _ in under}
    door = next(e for e in two_storey.model.elements if e.semantic_key == "door:L1:above_garage")
    assert isinstance(door, Door)
    assert above.id in {
        r.target_id for r in door.relationships if r.kind == RelationshipKind.CONNECTS
    }
    _clean(two_storey)


def test_the_garage_walls_carry_the_floor_above(two_storey: LayoutResult) -> None:
    slab = next(
        e for e in two_storey.model.elements if isinstance(e, Slab) and e.semantic_key == "slab:L1"
    )
    carriers = [
        e
        for e in two_storey.model.elements
        if isinstance(e, Wall)
        and (e.semantic_key or "").startswith("wall:garage")
        and any(
            r.kind == RelationshipKind.SUPPORTS and r.target_id == slab.id for r in e.relationships
        )
    ]
    assert carriers


def test_a_normal_garage_with_a_store_behind(two_storey: LayoutResult) -> None:
    (garage,) = _rooms(two_storey, RoomType.GARAGE)
    assert garage.dimensions.area < 60  # not stretched over the house's depth
    assert any(e.semantic_key == "room:garage_store" for e in two_storey.model.elements)


def test_a_one_storey_house_keeps_its_garage_under_the_main_roof() -> None:
    result = _run(_raw("02-compact-bungalow-90", roof="gable"))
    assert any("under the main roof" in n for n in result.notes)
    roofs = {e.semantic_key for e in result.model.elements if isinstance(e, Roof)}
    assert roofs == {"roof:main"}
    _clean(result)


def test_a_three_storey_house_gets_a_room_above_the_garage_on_each_upper_storey() -> None:
    result = _run(_raw("05-three-storey-villa-360"))
    keys = {e.semantic_key for e in result.model.elements}
    assert {"room:L1:above_garage", "room:L2:above_garage"} <= keys
    _clean(result)


def test_without_the_request_nothing_changes() -> None:
    plain = _run(_raw("01-family-house-280", integrated=False))
    same = integrate_garage(
        plain.model,
        BuildingSpecification.model_validate(_raw("01-family-house-280", integrated=False)),
        PROFILE,
        LayoutConfig(),
        materials=MATERIALS,
        id_namespace=uuid.UUID(int=7),
    )
    assert same.model is plain.model and not same.notes and not same.warnings


def test_deterministic() -> None:
    raw = _raw("09-small-two-storey-120")
    assert _run(raw).model == _run(raw).model


@settings(max_examples=10, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    name=st.sampled_from(
        [
            "01-family-house-280",
            "02-compact-bungalow-90",
            "05-three-storey-villa-360",
            "09-small-two-storey-120",
            "10-large-bungalow-3-car",
        ]
    ),
    roof=st.sampled_from(["hip", "gable", "flat", "shed"]),
)
def test_any_house_is_built_valid_with_the_garage_inside_or_reported(name: str, roof: str) -> None:
    result = _run(_raw(name, roof=roof))
    _clean(result)
    inside = any("garage is inside the house" in n for n in result.notes)
    kept = any(w.code == "LAYOUT_GARAGE_KEPT_SIDE" for w in result.warnings)
    assert inside != kept
