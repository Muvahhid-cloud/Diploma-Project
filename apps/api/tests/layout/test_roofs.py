"""One roof per volume (spec 1.5.0, design.composition.roofs, docs/3d-engine.md §16.22).

Each requested roof is rebuilt from the walls that carry it and kept only if the model stays
valid and rules-clean; a roof that cannot be built (a hip against the house, a ridge along the
house wall, a volume the house does not have) leaves the previous roof and is reported."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.modules.building.elements import Roof
from app.modules.building.enums import RoofType
from app.modules.building.geometry import to_absolute
from app.modules.building.specification import BuildingSpecification, Composition, VolumeRoof
from app.modules.building.validation import errors, validate_model
from app.modules.layout.compose import in_model_frame
from app.modules.layout.config import LayoutConfig
from app.modules.layout.engine import LayoutResult, generate_layout
from app.modules.layout.roofs import apply_roofs
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SPECS = DATA / "fixtures/specs"
FAMILY = json.loads((SPECS / "01-family-house-280.spec.json").read_text("utf-8"))
L_HOUSE = json.loads((SPECS / "11-l-shaped-bungalow-160.spec.json").read_text("utf-8"))


def _spec(raw: dict[str, Any], roofs: list[dict[str, Any]]) -> BuildingSpecification:
    raw = json.loads(json.dumps(raw))
    design = raw.get("design") or {}
    composition = design.get("composition") or {}
    composition["roofs"] = roofs
    design["composition"] = composition
    raw["design"] = design
    return BuildingSpecification.model_validate(raw)


def _run(raw: dict[str, Any], roofs: list[dict[str, Any]]) -> LayoutResult:
    return generate_layout(
        _spec(raw, roofs),
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=0,
        material_ids=MATERIALS,
    )


def _roof(result: LayoutResult, key: str) -> Roof:
    (roof,) = [
        el for el in result.model.elements if isinstance(el, Roof) and el.semantic_key == key
    ]
    return roof


def _bounds(roof: Roof) -> tuple[float, float, float, float]:
    pts = to_absolute(roof.properties.outline, roof.position, roof.rotation)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _clean(result: LayoutResult) -> None:
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    assert check_model(result.model, PROFILE) == []


@pytest.fixture(scope="module")
def tiled() -> LayoutResult:
    """The family house as a traditional one: hipped tile roof, gabled tile garage."""
    return _run(
        FAMILY,
        [
            {"volume": "main", "type": "hip", "pitch_deg": 35, "covering": "tiles_terracotta"},
            {"volume": "garage", "type": "gable", "pitch_deg": 35, "covering": "tiles_terracotta"},
        ],
    )


@pytest.fixture(scope="module")
def plain() -> LayoutResult:
    return _run(FAMILY, [])


def test_each_volume_gets_its_own_roof(tiled: LayoutResult) -> None:
    main, garage = _roof(tiled, "roof:main"), _roof(tiled, "roof:garage")
    assert main.properties.roof_type == RoofType.HIP and main.properties.pitch_deg == 35
    assert garage.properties.roof_type == RoofType.GABLE and garage.properties.pitch_deg == 35
    assert main.material_id == garage.material_id == "roof_terracotta"
    assert not [w for w in tiled.warnings if w.code == "LAYOUT_ROOF_SKIPPED"]
    assert sum("roof on the" in n and "was built" in n for n in tiled.notes) == 2
    _clean(tiled)


def test_the_garage_gable_ends_against_the_house(tiled: LayoutResult) -> None:
    """The garage's ridge runs away from the house wall, its gable end meets it without an
    overhang (the roof never reaches into the house)."""
    garage, main = _roof(tiled, "roof:garage"), _roof(tiled, "roof:main")
    assert garage.properties.ridge_axis == "x"
    gx0, _, gx1, _ = _bounds(garage)
    mx0, _, mx1, _ = _bounds(main)
    over = main.dimensions.overhang
    # The house's outer wall face is the main roof's outline minus its overhang.
    house_face = mx0 + over if gx1 <= mx0 + over + 1e-6 else mx1 - over
    assert min(abs(gx1 - house_face), abs(gx0 - house_face)) < 1e-6


def test_without_roofs_nothing_changes(plain: LayoutResult) -> None:
    same = apply_roofs(plain.model, _spec(FAMILY, []), PROFILE, LayoutConfig(), materials=MATERIALS)
    assert same.model is plain.model and not same.notes and not same.warnings


def test_rooms_and_walls_are_untouched(tiled: LayoutResult, plain: LayoutResult) -> None:
    def rest(result: LayoutResult) -> list[str]:
        return [el.model_dump_json() for el in result.model.elements if not isinstance(el, Roof)]

    assert rest(tiled) == rest(plain)


def test_gable_end_toward_the_street_and_lean_to_garage() -> None:
    result = _run(
        FAMILY,
        [
            {"volume": "main", "type": "gable", "ridge": "across_street"},
            {"volume": "garage", "type": "shed"},
        ],
    )
    main, garage = _roof(result, "roof:main"), _roof(result, "roof:garage")
    assert main.properties.roof_type == RoofType.GABLE and main.properties.ridge_axis == "y"
    assert garage.properties.roof_type == RoofType.SHED
    # A lean-to rises toward the house it stands against.
    _, _, gx1, _ = _bounds(garage)
    mx0, _, mx1, _ = _bounds(main)
    toward_house = "E" if gx1 <= (mx0 + mx1) / 2 else "W"
    assert garage.properties.high_side == toward_house
    _clean(result)


@pytest.mark.parametrize(
    ("roofs", "reason"),
    [
        ([{"volume": "garage", "type": "hip"}], "slopes down on all four sides"),
        ([{"volume": "garage", "type": "gable", "ridge": "across_street"}], "along the house wall"),
        ([{"volume": "wing", "type": "gable"}], "this house has no wing"),
    ],
)
def test_impossible_roofs_are_reported_not_built(
    plain: LayoutResult, roofs: list[dict[str, Any]], reason: str
) -> None:
    result = apply_roofs(
        plain.model, _spec(FAMILY, roofs), PROFILE, LayoutConfig(), materials=MATERIALS
    )
    assert result.model is plain.model
    (warning,) = result.warnings
    assert warning.code == "LAYOUT_ROOF_SKIPPED"
    assert warning.path == "/design/composition/roofs/0"
    assert reason in warning.message


def test_an_l_house_gets_a_main_and_a_wing_roof() -> None:
    result = _run(
        L_HOUSE,
        [
            {"volume": "main", "type": "hip", "pitch_deg": 30},
            {"volume": "wing", "type": "gable", "ridge": "across_street"},
        ],
    )
    assert _roof(result, "roof:main").properties.roof_type == RoofType.HIP
    wing = _roof(result, "roof:wing")
    assert wing.properties.roof_type == RoofType.GABLE and wing.properties.ridge_axis == "y"
    assert not [w for w in result.warnings if w.code == "LAYOUT_ROOF_SKIPPED"]
    _clean(result)


def test_deterministic() -> None:
    roofs = [{"volume": "main", "type": "gable"}, {"volume": "garage", "type": "gable"}]
    assert _run(FAMILY, roofs).model == _run(FAMILY, roofs).model


def test_imported_fronts_facing_east_turn_the_ridge() -> None:
    composition = Composition(
        roofs=[VolumeRoof(volume="main", type=RoofType.GABLE, ridge="along_street")]
    )
    assert in_model_frame(composition, "east").roofs[0].ridge == "across_street"
    assert in_model_frame(composition, "north").roofs[0].ridge == "along_street"


def test_one_roof_per_volume_in_the_spec() -> None:
    with pytest.raises(ValueError, match="at most one roof"):
        Composition.model_validate(
            {"roofs": [{"volume": "main", "type": "hip"}, {"volume": "main", "type": "flat"}]}
        )


ROOF = st.fixed_dictionaries(
    {
        "type": st.sampled_from([t.value for t in RoofType]),
        "pitch_deg": st.one_of(st.none(), st.integers(min_value=5, max_value=60)),
        "ridge": st.sampled_from([None, "along_street", "across_street"]),
        "covering": st.sampled_from([None, "tiles_brown", "standing_seam_black"]),
    }
)


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    main=st.one_of(st.none(), ROOF),
    garage=st.one_of(st.none(), ROOF),
)
def test_any_request_is_built_valid_or_reported(
    plain: LayoutResult, main: dict[str, Any] | None, garage: dict[str, Any] | None
) -> None:
    roofs = [{"volume": v, **r} for v, r in (("main", main), ("garage", garage)) if r is not None]
    result = apply_roofs(
        plain.model, _spec(FAMILY, roofs), PROFILE, LayoutConfig(), materials=MATERIALS
    )
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    assert check_model(result.model, PROFILE) == []
    assert len(result.notes) + len(result.warnings) == len(roofs)
