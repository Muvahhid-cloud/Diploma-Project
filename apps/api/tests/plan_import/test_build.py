import math
import uuid
from dataclasses import replace
from pathlib import Path

from app.modules.building.elements import Door, Roof, Room, Slab, Wall, Window
from app.modules.building.enums import DoorKind, DoorSwing, RoomType, WallKind
from app.modules.building.model import BuildingModel
from app.modules.building.validation import validate_model
from app.modules.plan_import.domain.build import BuildOptions, build_model
from app.modules.plan_import.domain.recognize import recognize
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile
from tests.plan_import.drawings import sample_house

NS = uuid.UUID("0b8e2a64-36c1-4b59-9d0a-6a3c4f9f2c11")
DATA = Path(__file__).resolve().parents[4] / "data"


def _model() -> BuildingModel:
    return build_model(recognize(sample_house()), BuildOptions(id_namespace=NS, name="Test house"))


def test_imported_model_passes_the_same_checks_as_generated_models() -> None:
    model = _model()
    issues = validate_model(model, material_ids=material_ids(DATA))
    assert [i for i in issues if i.severity == "error"] == [], issues
    # The rules profile judges the drawing like any design: this test plan has too little glazing
    # for its two rooms, and the import reports that (shown in the review), never hides it.
    findings = check_model(model, rules_profile(DATA, "generic-residential@1"))
    assert sorted(f.code for f in findings) == ["RULE_GLAZING_RATIO", "RULE_GLAZING_RATIO"]
    assert model.metadata.source == "import"


def test_elements_follow_the_drawing() -> None:
    model = _model()
    walls = [e for e in model.elements if isinstance(e, Wall)]
    rooms = {e.name: e for e in model.elements if isinstance(e, Room)}
    doors = [e for e in model.elements if isinstance(e, Door)]
    windows = [e for e in model.elements if isinstance(e, Window)]
    assert len(walls) == 5
    assert sum(w.properties.wall_kind == WallKind.EXTERIOR for w in walls) == 4
    assert {n: r.properties.room_type for n, r in rooms.items()} == {
        "Living room": RoomType.LIVING,
        "Спальня": RoomType.BEDROOM,
    }
    assert math.isclose(rooms["Living room"].dimensions.area, 48.0)
    assert sorted(d.properties.door_kind for d in doors) == [DoorKind.ENTRANCE, DoorKind.INTERIOR]
    assert len(windows) == 2
    assert sum(isinstance(e, Slab) for e in model.elements) == 1
    assert sum(isinstance(e, Roof) for e in model.elements) == 1


def test_exterior_walls_run_counter_clockwise_and_openings_follow_the_flip() -> None:
    model = _model()
    by_id = {e.id: e for e in model.elements}
    for w in (e for e in model.elements if isinstance(e, Wall)):
        if w.properties.wall_kind != WallKind.EXTERIOR:
            continue
        # The outside lies to the right of start -> end: the left normal points into the house.
        nx, ny = -math.sin(w.rotation.z), math.cos(w.rotation.z)
        mx = w.position.x + math.cos(w.rotation.z) * w.dimensions.length / 2 + nx * 0.5
        my = w.position.y + math.sin(w.rotation.z) * w.dimensions.length / 2 + ny * 0.5
        assert 0 < mx < 10 and 0 < my < 8, w.name
    entrance = next(
        e
        for e in model.elements
        if isinstance(e, Door) and e.properties.door_kind == DoorKind.ENTRANCE
    )
    host = by_id[entrance.relationships[0].target_id]
    assert isinstance(host, Wall)
    # The south wall runs west -> east (CCW): the door stays at x 1.5..2.4, hinged at 1.5.
    assert math.isclose(host.position.x + entrance.position.x, 1.5)
    assert entrance.properties.swing == DoorSwing.LEFT


def test_deterministic_ids() -> None:
    assert _model() == _model()


def test_a_slightly_thicker_wall_leaves_no_bump_in_the_roof() -> None:
    """Regression (2026-12-26, the user's plan): a wall 6 mm thicker than its neighbours reached
    3 mm past the corner, and the roof with it."""
    plan = recognize(sample_house())
    first = next(w for w in plan.walls if w.exterior)
    plan.walls = [
        replace(w, thickness=round(w.thickness + 0.006, 3)) if w is first else w for w in plan.walls
    ]
    model = build_model(plan, BuildOptions(id_namespace=NS, name="Test house"))
    issues = validate_model(model, material_ids=material_ids(DATA))
    assert [i.message for i in issues if i.severity == "error"] == []
