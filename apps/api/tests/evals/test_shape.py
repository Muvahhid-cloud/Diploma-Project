"""The shape score: built elevations against traced pictures (evals/shape.py)."""

import json
import math
import uuid
from pathlib import Path

import pytest

from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification
from app.modules.layout.engine import generate_layout
from app.shared.data_files import material_ids, rules_profile
from evals.shape import (
    GRID,
    Elevation,
    Opening,
    Trace,
    built_elevation,
    compare,
    openings_score,
    shape_score,
    traced_elevation,
)

ROOT = Path(__file__).resolve().parents[4]
PICTURES = Path(__file__).resolve().parents[2] / "evals" / "pictures"
TRACES = sorted(PICTURES.glob("*.trace.json"))


def _shell(name: str) -> BuildingModel:
    text = (ROOT / "data/fixtures/shells" / f"{name}.spec.json").read_text("utf-8")
    return generate_layout(
        BuildingSpecification.model_validate(json.loads(text)),
        rules_profile(ROOT / "data", "generic-residential@1"),
        id_namespace=uuid.UUID(int=7),
        material_ids=material_ids(ROOT / "data"),
    ).model


@pytest.fixture(scope="module")
def gable() -> BuildingModel:
    return _shell("01-gable-two-storey-band")


@pytest.fixture(scope="module")
def garage() -> BuildingModel:
    return _shell("02-house-and-garage")


def _box(x: float, z: float = 0.1, w: float = 0.1, kind: str = "window") -> Opening:
    return Opening(kind, (x, z, x + w, z + 0.1))  # type: ignore[arg-type]


def test_the_same_view_scores_100_and_another_house_far_less(
    gable: BuildingModel, garage: BuildingModel
) -> None:
    front = built_elevation(gable, "front")
    assert compare(front, front).score == 100
    assert compare(front, built_elevation(garage, "front")).score < 60


def test_a_photo_from_close_by_finds_its_camera(gable: BuildingModel) -> None:
    """The perspective of the photo is not the house's fault."""
    photo = built_elevation(gable, "front", 1.4)
    flat = compare(photo, built_elevation(gable, "front", math.inf))
    assert compare(photo, built_elevation(gable, "front", 1.4)).score == 100
    assert flat.score < 100


def test_roof_slopes_show_from_the_street_and_not_on_the_gable_side(gable: BuildingModel) -> None:
    assert len(built_elevation(gable, "front").roof) > 500
    slopes = built_elevation(gable, "left").roof
    ground_roof = max((cell // GRID for cell in slopes), default=0) / GRID
    assert ground_roof < 0.6 * max(built_elevation(gable, "left").skyline)  # only the band


def test_a_roof_seen_from_below_is_not_roof(gable: BuildingModel) -> None:
    near, far = built_elevation(gable, "left", 1.0), built_elevation(gable, "left", 6.0)
    assert len(near.roof) <= len(far.roof) * 1.2


def test_openings_earn_by_position_and_size() -> None:
    seen = [_box(0.1), _box(0.5)]
    assert openings_score(seen, seen) == pytest.approx(100)
    moved = openings_score(seen, [_box(0.1), _box(0.56)])
    assert moved == pytest.approx(75)  # half of OPENING_REACH away: that pair earns half
    assert openings_score(seen, [_box(0.1)]) == pytest.approx(200 / 3)  # a missing one
    assert openings_score(seen[:1], seen) == pytest.approx(200 / 3)  # an invented one
    assert openings_score([_box(0.1, w=0.1)], [_box(0.125, w=0.05)]) == pytest.approx(70.7, abs=0.1)
    assert openings_score([_box(0.1)], [_box(0.1, kind="garage")]) == 0
    assert openings_score([], []) is None


def test_a_roof_only_the_picture_shows_scores_0() -> None:
    heights = [0.5] * GRID
    roof = frozenset(range(100 * GRID, 110 * GRID))
    result = compare(Elevation(heights, roof, []), Elevation(heights, frozenset(), []))
    assert (result.skyline, result.roof, result.openings) == (100, 0, None)
    assert (
        compare(Elevation(heights, frozenset(), []), Elevation(heights, frozenset(), [])).roof
        is None
    )


def test_nothing_built_scores_0() -> None:
    trace = Trace.model_validate_json(TRACES[0].read_text("utf-8"))
    assert shape_score(trace, None).score == 0


def test_the_score_is_deterministic(gable: BuildingModel) -> None:
    trace = Trace.model_validate_json(TRACES[0].read_text("utf-8"))
    assert shape_score(trace, gable, (2.0,)) == shape_score(trace, gable, (2.0,))


@pytest.mark.parametrize("path", TRACES, ids=lambda p: p.name)
def test_every_trace_is_valid_and_inside_its_house(path: Path) -> None:
    trace = Trace.model_validate_json(path.read_text("utf-8"))
    assert "front" in trace.views
    for view in trace.views.values():
        e = traced_elevation(view)
        assert e.openings
        for o in e.openings:
            x0, z0, x1, z1 = o.box
            assert 0 <= x0 < x1 <= 1 and -0.03 <= z0 < z1
            middle = e.skyline[min(GRID - 1, int((x0 + x1) / 2 * GRID))]
            assert z1 < middle  # an opening lies under the roof line
        outside = [c for c in e.roof if (c // GRID) / GRID > e.skyline[c % GRID] + 3 / GRID]
        assert len(outside) < 0.01 * max(1, len(e.roof))
