"""Fitting a designed block to the drawn size (docs/plan-import.md §6.8)."""

import uuid
from pathlib import Path

import pytest

from app.modules.building.elements import Door, Room, Stair, Wall, Window
from app.modules.building.enums import WallKind
from app.modules.building.model import BuildingModel
from app.modules.building.specification import (
    BuildingSpecification,
    RoofSpec,
    Style,
    Targets,
)
from app.modules.building.validation import validate_model
from app.modules.layout.engine import generate_layout
from app.modules.plan_import.domain.from_picture import _program
from app.modules.plan_import.domain.stretch import stretch_to
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"


def _house() -> BuildingModel:
    spec = BuildingSpecification(
        name="x",
        targets=Targets(storeys=2, gross_floor_area_m2=200),
        style=Style(roof=RoofSpec(type="hip")),
        rooms=_program(2, 3, 200),
    )
    profile = rules_profile(DATA, "generic-residential@1")
    return generate_layout(spec, profile, id_namespace=uuid.UUID(int=3), seed=1).model


def _outer(model: BuildingModel) -> tuple[float, float]:
    ground = model.levels[0].id
    walls = [
        e
        for e in model.elements
        if isinstance(e, Wall)
        and e.level_id == ground
        and e.properties.wall_kind == WallKind.EXTERIOR
    ]
    xs = [e.position.x for e in walls]
    ys = [e.position.y for e in walls]
    return max(xs) - min(xs) + 0.3, max(ys) - min(ys) + 0.3


def test_the_block_lands_exactly_on_the_drawn_size_and_stays_valid() -> None:
    model = _house()
    w, d = _outer(model)
    done = stretch_to(model, round(w * 1.04, 2), round(d * 1.03, 2), 0.3)
    assert done is not None
    assert _outer(done.model) == pytest.approx((round(w * 1.04, 2), round(d * 1.03, 2)), abs=2e-3)
    errors = [
        i.message
        for i in validate_model(done.model, material_ids=material_ids(DATA))
        if i.severity == "error"
    ]
    assert errors == []


def test_thicknesses_openings_and_the_stair_keep_their_sizes() -> None:
    model = _house()
    w, d = _outer(model)
    done = stretch_to(model, w * 1.05, d * 1.05, 0.3)
    assert done is not None
    before = {e.id: e for e in model.elements}
    for e in done.model.elements:
        old = before[e.id]
        if isinstance(e, Wall) and isinstance(old, Wall):
            assert e.dimensions.thickness == old.dimensions.thickness
        if isinstance(e, Door | Window | Stair):
            assert e.dimensions == old.dimensions
    rooms = [e for e in done.model.elements if isinstance(e, Room)]
    assert sum(r.dimensions.area for r in rooms) > sum(
        r.dimensions.area for r in model.elements if isinstance(r, Room)
    )


def test_large_corrections_are_not_a_grid_effect_and_are_refused() -> None:
    model = _house()
    w, d = _outer(model)
    assert stretch_to(model, w * 1.3, d, 0.3) is None
    assert stretch_to(model, w, d, 0.3) is None  # nothing to do
