"""The design composition (spec 1.4.0, N4, decision 24): the house as combinable parts.

The atelier prompt's look written as a composition — a 12 x 9 m main volume, the upper storey
cantilevered 1.2 m toward the pond and set back 1.5 m on the left, white plaster with graphite
panels upstairs and oak at the entrance, glass walls toward the pond on both storeys (the upper
one behind a glass guard), ribbon windows upstairs at the street, a flat roof overhanging 1 m
with a dark fascia — is built as asked, valid and rules-clean."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.modules.building.elements import Roof, Wall, Window
from app.modules.building.enums import WallKind
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout.engine import LayoutError, LayoutResult, generate_layout
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
RAW = json.loads((Path(__file__).parent / "ai-spec-atelier-composition.json").read_text("utf-8"))


def _run(raw: dict[str, Any], seed: int = 0) -> LayoutResult:
    return generate_layout(
        BuildingSpecification.model_validate(raw),
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=seed,
        material_ids=material_ids(DATA),
    )


@pytest.fixture(scope="module")
def atelier() -> LayoutResult:
    return _run(RAW)


def test_the_main_volume_has_the_requested_size(atelier: LayoutResult) -> None:
    assert atelier.metrics is not None
    assert (atelier.metrics.footprint_width_m, atelier.metrics.footprint_depth_m) == (12.0, 9.0)
    assert atelier.evaluation is not None
    (size,) = [c for c in atelier.evaluation.criteria if c.key == "volume_size"]
    assert size.score == 1.0


def test_both_offsets_are_built_and_the_model_is_clean(atelier: LayoutResult) -> None:
    assert any("cantilevers 1.2 m beyond the rear" in n for n in atelier.notes)
    assert any("set back 1.5 m on the left" in n for n in atelier.notes)
    assert not [w for w in atelier.warnings if w.code == "LAYOUT_MASSING_SKIPPED"]
    assert errors(validate_model(atelier.model, material_ids=material_ids(DATA))) == []
    assert check_model(atelier.model, PROFILE) == []


def test_skins_glass_walls_ribbons_and_the_roof_edge(atelier: LayoutResult) -> None:
    m = atelier.model
    ground, upper = m.levels[0].id, m.levels[1].id
    skins = {
        (w.level_id, w.properties.finish_right_id)
        for w in m.elements
        if isinstance(w, Wall) and w.properties.wall_kind == WallKind.EXTERIOR
    }
    assert (upper, "concrete_panel_graphite") in skins
    assert (ground, "cladding_oak_light") in skins
    windows = [e for e in m.elements if isinstance(e, Window)]
    guarded = [w for w in windows if w.level_id == upper and w.properties.guard == "glass"]
    assert guarded and all(w.position.z == 0.0 for w in guarded)  # to the floor, guarded
    assert [w for w in windows if w.level_id == ground and w.position.z == 0.0]
    (roof,) = [e for e in m.elements if isinstance(e, Roof) and e.semantic_key == "roof:main"]
    assert roof.dimensions.overhang == 1.0
    assert roof.properties.parapet_height == 0.0
    assert roof.properties.fascia_material_id == "metal_black"


def test_without_a_composition_nothing_changes() -> None:
    raw = json.loads(json.dumps(RAW))
    raw["design"]["composition"] = None
    result = _run(raw)
    windows = [e for e in result.model.elements if isinstance(e, Window)]
    assert not [w for w in windows if w.properties.guard is not None]


_FACES = st.lists(
    st.fixed_dictionaries(
        {
            "facades": st.lists(
                st.sampled_from(["front", "rear", "left", "right"]), unique=True, max_size=2
            ),
            "storeys": st.sampled_from(["all", "ground", "upper"]),
            "skin": st.one_of(
                st.none(),
                st.sampled_from(
                    [
                        "white_plaster",
                        "graphite_concrete_panels",
                        "light_oak_cladding",
                        "dark_metal",
                    ]
                ),
            ),
            "openings": st.one_of(
                st.none(), st.sampled_from(["punched", "ribbon", "glass_wall", "solid"])
            ),
        }
    ),
    max_size=4,
)


@settings(
    max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow], derandomize=True
)
@given(
    faces=_FACES,
    offsets=st.lists(
        st.tuples(
            st.sampled_from(["front", "rear", "left", "right"]),
            st.sampled_from([-2.0, -1.5, 0.8, 1.2]),
        ),
        unique_by=lambda t: t[0],
        max_size=2,
    ),
    width=st.sampled_from([10.0, 12.0, 14.0]),
    depth=st.sampled_from([8.0, 9.0, 11.0]),
    overhang=st.sampled_from([0.0, 0.6, 1.2]),
)
def test_any_composition_gives_a_valid_reachable_house(
    faces: list[dict[str, Any]],
    offsets: list[tuple[str, float]],
    width: float,
    depth: float,
    overhang: float,
) -> None:
    raw = json.loads(json.dumps(RAW))
    raw["design"]["composition"] = {
        "main": {"width_m": width, "depth_m": depth},
        "upper": [{"facade": f, "offset_m": o} for f, o in offsets],
        "faces": faces,
        "roof_edge": {"overhang_m": overhang, "fascia": "dark_metal"},
    }
    try:
        result = _run(raw)
    except LayoutError as exc:
        assert exc.code in ("LAYOUT_INFEASIBLE", "LAYOUT_REQUIREMENTS_UNMET"), exc.issues
        return
    issues = validate_model(result.model, material_ids=material_ids(DATA))
    assert errors(issues) == []
    assert not [i for i in issues if i.code == "ROOM_UNREACHABLE"]
    assert check_model(result.model, PROFILE) == []
