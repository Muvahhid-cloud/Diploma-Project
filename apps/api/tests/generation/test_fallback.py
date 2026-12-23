"""Size targets an AI derived are eased just enough to lay out (generation/fallback.py).

Regression (2026-12-11): a real AI reading of the user's "two-story house with a ground-floor
atelier … footprint roughly 12x10 m" prompt set max footprint 12.0 x 10.0 m and exactly
240 m² gross; the walls do not fit and the generation failed with LAYOUT_INFEASIBLE."""

import json
import uuid
from pathlib import Path

import pytest

from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import validate_model
from app.modules.generation.fallback import relaxations
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.layout.engine import LayoutError, LayoutResult, generate_layout
from app.shared.data_files import rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
SPEC = Path(__file__).parent / "ai-spec-atelier-tight-footprint.json"


def _spec() -> BuildingSpecification:
    return BuildingSpecification.model_validate(json.loads(SPEC.read_text("utf-8")))


def _layout(spec: BuildingSpecification, *, half_turn: bool = False) -> object:
    # The easing is tested on the straight-stair plans this spec was recorded against; since
    # layout@1.17.0 the half-turn core lays it out as given (test below).
    profile = rules_profile(DATA, "generic-residential@1")
    config = DEFAULT_CONFIG.model_copy(update={"half_turn_core": half_turn})
    return generate_layout(spec, profile, id_namespace=uuid.UUID(int=5), seed=1, config=config)


def test_a_half_turn_core_lays_the_spec_out_as_given() -> None:
    result = _layout(_spec(), half_turn=True)
    assert isinstance(result, LayoutResult)
    assert [i for i in validate_model(result.model) if i.severity == "error"] == []
    assert not [w for w in result.warnings if w.code == "LAYOUT_GFA_DEVIATION"]


def test_the_ai_spec_as_given_has_no_layout() -> None:
    with pytest.raises(LayoutError) as exc:
        _layout(_spec())
    assert exc.value.code == "LAYOUT_INFEASIBLE"


def test_the_first_easing_lays_out_and_keeps_the_footprint() -> None:
    spec = _spec()
    first = next(relaxations(spec))
    assert first.spec.targets.max_footprint_width_m == 12.0
    assert first.spec.targets.max_footprint_depth_m == 10.0
    assert first.spec.targets.gross_floor_area_m2 is not None
    assert first.spec.targets.gross_floor_area_m2 < 240
    _layout(first.spec)  # no exception
    assert first.issue.code == "LAYOUT_TARGET_EASED" and first.issue.severity == "warning"


def test_easing_never_touches_rooms_requirements_or_goes_beyond_the_plot() -> None:
    spec = _spec()
    for option in relaxations(spec):
        assert option.spec.rooms == spec.rooms
        assert option.spec.requirements == spec.requirements
        site = spec.site
        assert site is not None and site.plot_width_m is not None
        w = option.spec.targets.max_footprint_width_m
        assert w is None or w <= site.plot_width_m - 2 * site.setback_side_m


def test_nothing_to_ease_without_targets() -> None:
    spec = _spec()
    bare = spec.model_copy(
        update={
            "targets": spec.targets.model_copy(
                update={
                    "gross_floor_area_m2": None,
                    "max_footprint_width_m": None,
                    "max_footprint_depth_m": None,
                }
            )
        }
    )
    assert list(relaxations(bare)) == []
