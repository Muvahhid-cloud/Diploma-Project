"""Houses that stand above the ground (spec 1.7.0 `shell.raised_m`, 3d-engine.md §16.27 6d)."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.modules.building.elements import Door, Railing, Slab, Stair, Wall, Window
from app.modules.building.enums import DoorKind, RelationshipKind
from app.modules.building.geometry import ground_depth
from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout import shell
from app.modules.layout.engine import LayoutResult, generate_layout
from app.modules.plan_import.domain.views import model_faces
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SHELLS = sorted((DATA / "fixtures/shells").glob("*.spec.json"))


def _build(name: str, raised: float | None, **shell: Any) -> LayoutResult:
    path = next(p for p in SHELLS if p.name.startswith(name))
    raw: dict[str, Any] = json.loads(path.read_text("utf-8"))
    raw["shell"] |= {"raised_m": raised, **shell}
    spec = BuildingSpecification.model_validate(raw)
    return generate_layout(spec, PROFILE, id_namespace=uuid.UUID(int=7), material_ids=MATERIALS)


def _of(model: BuildingModel, kind: Any) -> list[Any]:
    return [e for e in model.elements if isinstance(e, kind)]


@pytest.mark.parametrize("raised", [0.5, 1.5, 2.5])
@pytest.mark.parametrize("path", SHELLS, ids=[p.name.split(".")[0] for p in SHELLS])
def test_every_reference_shell_can_stand_above_the_ground(
    path: Path, raised: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _build(path.name, raised)
    issues = validate_model(result.model, material_ids=MATERIALS)
    assert errors(issues) == []
    assert "ROOM_UNREACHABLE" not in [i.code for i in issues]
    # The reference programs are small for these houses: a huge bedroom may lack daylight.
    assert {i.code for i in check_model(result.model, PROFILE)} <= {"RULE_GLAZING_RATIO"}
    assert ground_depth(result.model.elements) == pytest.approx(raised)
    stairs = [s for s in _of(result.model, Stair) if s.properties.outside]
    assert [s.semantic_key for s in stairs][:1] == ["stair:outside:front"]
    assert all(s.dimensions.rise_total == pytest.approx(raised) for s in stairs)
    assert any(r.properties.rise == pytest.approx(raised) for r in _of(result.model, Railing))
    # The outside alone breaks no rule at all.
    monkeypatch.setattr(shell, "_with_rooms", shell._assemble)
    assert check_model(_build(path.name, raised).model, PROFILE) == []


def test_the_garage_stays_at_ground_level_under_the_raised_floor() -> None:
    model = _build("02", 1.5).model
    door = next(d for d in _of(model, Door) if d.properties.door_kind == DoorKind.GARAGE)
    hosts = [r.target_id for r in door.relationships if r.kind == RelationshipKind.HOSTED_BY]
    wall = next(w for w in _of(model, Wall) if w.id == hosts[0])
    assert (wall.position.z, door.position.z) == (-1.5, 0)
    floor = next(s for s in _of(model, Slab) if s.semantic_key == "slab:garage:garage")
    assert floor.position.z == -1.5 and floor.properties.base is None
    # Its walls still end where the storey above begins.
    assert wall.position.z + wall.dimensions.height == pytest.approx(2.8)
    assert not [d for d in _of(model, Door) if d.semantic_key.endswith("garage:inside")]


def test_a_window_of_the_house_goes_above_the_garage_door() -> None:
    listed = [
        {"volume": "garage", "facade": "front", "center": 0.5, "width_m": 2.5,
         "kind": "garage_door"},
        {"volume": "garage", "facade": "front", "center": 0.5, "width_m": 1.4, "height_m": 1.0,
         "sill_m": 1.2},
    ]  # fmt: skip
    model = _build("02", 1.5, openings=listed).model
    door = next(d for d in _of(model, Door) if d.properties.door_kind == DoorKind.GARAGE)
    host = next(r.target_id for r in door.relationships if r.kind == RelationshipKind.HOSTED_BY)
    above = [w for w in _of(model, Window) if any(r.target_id == host for r in w.relationships)]
    assert len(above) == 1
    assert above[0].position.z == pytest.approx(2.7)  # 1.2 m above the floor of the house
    assert errors(validate_model(model, material_ids=MATERIALS)) == []


def test_a_house_on_the_ground_has_none_of_it() -> None:
    model = _build("02", None).model
    assert ground_depth(model.elements) == 0
    assert not any(s.properties.outside for s in _of(model, Stair))
    assert all(e.position.z >= 0 for e in model.elements)


def test_checks_catch_a_stair_or_base_that_does_not_reach_the_ground() -> None:
    model = _build("01", 1.5).model

    def codes(old: Any, **update: Any) -> list[str]:
        new = old.model_copy(update=update)
        swapped = [new if e.id == old.id else e for e in model.elements]
        issues = validate_model(model.model_copy(update={"elements": swapped}))
        return [i.code for i in errors(issues)]

    stair = next(s for s in _of(model, Stair) if s.properties.outside)
    out = stair.position.model_copy(update={"y": stair.position.y - 0.5})
    into = stair.position.model_copy(update={"y": stair.position.y + 0.5})
    assert "STAIR_LEVELS" in codes(stair, position=out)  # ends in the air before the deck
    assert "STAIR_LEVELS" in codes(stair, position=into)  # runs into it
    slab = next(s for s in _of(model, Slab) if s.semantic_key == "slab:ground")
    base = slab.properties.base.model_copy(update={"height": 1.0})
    props = slab.properties.model_copy(update={"base": base})
    assert "SLAB_BASE_INVALID" in codes(slab, properties=props)


def test_the_drawn_views_stand_on_the_lower_ground() -> None:
    def span(raised: float | None) -> tuple[float, float]:
        zs = [p[2] for f in model_faces(_build("01", raised).model, {}) for p in f.points]
        return min(zs), max(zs)

    low, top = span(None)
    raised_low, raised_top = span(1.5)
    assert raised_low == pytest.approx(0, abs=0.01) or raised_low == pytest.approx(low)
    assert raised_top == pytest.approx(top + 1.5)
