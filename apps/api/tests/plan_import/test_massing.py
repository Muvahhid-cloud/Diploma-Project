"""A house from elevations alone, built in their massing (docs/plan-import.md §6.7).

Regression on a real AI reading (sheet-reading@7, 2026-11-16) of the user's elevation sheet:
two elevations (8 580 and 14 770 mm written) and an axonometry of a two-storey brick house with
a one-storey covered terrace in front. Before: a plain box (no terrace, the engine's windows)."""

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.building.elements import (
    Chimney,
    Column,
    Door,
    Railing,
    Roof,
    Room,
    Slab,
    Wall,
    Window,
)
from app.modules.building.enums import DoorKind, RelationshipKind, RoofType, RoomType, WallKind
from app.modules.building.geometry_checks import check_geometry
from app.modules.plan_import.adapters.image import PlanImage
from app.modules.plan_import.domain.massing import read_massing
from app.modules.plan_import.domain.sheet import ImportReading
from app.modules.plan_import.schemas import ImportOptions
from app.modules.plan_import.service import _from_reading

FIXTURE = Path(__file__).parent / "fixtures" / "ai-reading-elevations-terrace.json"
PROJECT = SimpleNamespace(id=uuid.UUID(int=11), rules_profile_id="generic-residential@1")


def _data() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text("utf-8"))
    return data


def _import(data: dict[str, Any]) -> Any:
    reading = ImportReading.model_validate(data)
    image = PlanImage(b"", 1680, 1187)
    return _from_reading(reading, image, ImportOptions(), PROJECT, "House", None)  # type: ignore[arg-type]


def test_the_elevations_give_the_block_and_the_terrace_in_front() -> None:
    m = read_massing(ImportReading.model_validate(_data()).sheet)
    assert m is not None and m.storeys == 2
    assert (m.width, m.depth) == (8.58, 14.77)
    assert m.main.width == pytest.approx(8.58) and m.main.depth == pytest.approx(11.37, abs=0.01)
    (terrace,) = m.volumes
    assert terrace.kind == "covered_terrace" and terrace.side == "S"
    assert terrace.rect.depth == pytest.approx(3.4, abs=0.01)


def test_the_house_is_built_as_drawn() -> None:
    result = _import(_data())
    assert result.can_import
    assert [i.message for i in result.issues if i.severity == "error"] == []
    els = result.model.elements
    posts = [e for e in els if isinstance(e, Column)]
    roofs = [e for e in els if isinstance(e, Roof)]
    assert len(posts) >= 4 and len(roofs) == 2
    terrace_roof = next(r for r in roofs if r.semantic_key.startswith("roof:terrace"))
    assert all(
        any(
            r.kind == RelationshipKind.SUPPORTS and r.target_id == terrace_roof.id
            for r in p.relationships
        )
        for p in posts
    )
    assert any(isinstance(e, Slab) and e.semantic_key.startswith("slab:terrace:elev") for e in els)
    # The front (south) facade: two upper windows and the glazed door under the terrace.
    ground, upper = result.model.levels[0].id, result.model.levels[1].id
    south_y = min(e.position.y for e in els if isinstance(e, Wall) and e.level_id == ground)

    def on_south(o: Door | Window, level: uuid.UUID) -> bool:
        host = next(r.target_id for r in o.relationships if r.kind == RelationshipKind.HOSTED_BY)
        w = next(e for e in els if e.id == host)
        return (
            isinstance(w, Wall)
            and w.level_id == level
            and w.properties.wall_kind == WallKind.EXTERIOR
            and abs(w.position.y - south_y) < 0.01
            and abs(w.rotation.z) < 1e-6
        )

    upper_windows = [e for e in els if isinstance(e, Window) and on_south(e, upper)]
    assert len(upper_windows) == 2
    assert any(
        isinstance(e, Door) and e.properties.door_kind == DoorKind.SLIDING and on_south(e, ground)
        for e in els
    )
    assert any("Covered terrace" in a for a in result.sheet.applied)


def test_a_side_elevation_read_mirrored_is_turned_to_match_the_front() -> None:
    data = _data()
    for e in data["sheet"]["elevations"]:
        if e["facade"] == "right":
            e["facade"] = "left"  # the AI's left for right: the terrace would land at the rear
    m = read_massing(ImportReading.model_validate(data).sheet)
    assert m is not None and [v.side for v in m.volumes] == ["S"]
    assert any("mirrored" in a for a in m.applied)


def test_unlabelled_elevations_take_the_first_as_the_front() -> None:
    data = _data()
    for e in data["sheet"]["elevations"]:
        e["facade"] = None
    m = read_massing(ImportReading.model_validate(data).sheet)
    assert m is not None and [v.side for v in m.volumes] == ["S"]
    assert any("not labelled" in a for a in m.applied)


def test_a_roof_floating_above_its_posts_is_reported() -> None:
    model = _import(_data()).model
    els = [
        e.model_copy(update={"dimensions": e.dimensions.model_copy(update={"height": 2.0})})
        if isinstance(e, Column)
        else e
        for e in model.elements
    ]
    issues = check_geometry(model.model_copy(update={"elements": els}))
    assert any(i.constraint == "support.roof" and "floats" in i.message for i in issues)


def test_the_import_builds_exactly_what_was_previewed() -> None:
    a, b = _import(_data()).model, _import(_data()).model
    assert a.model_dump_json() == b.model_dump_json()


def test_railing_chimney_and_the_tall_window_are_built_as_drawn() -> None:
    result = _import(_data())
    els = result.model.elements
    terrace = [
        e for e in els if isinstance(e, Railing) and e.semantic_key.startswith("railing:terrace")
    ]
    assert len(terrace) >= 3  # two pieces either side of the front opening, the sides
    (chimney,) = [e for e in els if isinstance(e, Chimney)]
    roof_tops = max(
        r.position.z + result.model.levels[-1].elevation for r in els if isinstance(r, Roof)
    )
    assert chimney.dimensions.height > roof_tops  # it rises above the main roof
    tall = [e for e in els if isinstance(e, Window) and ":tall" in e.semantic_key]
    assert len(tall) == 2 and len({round(w.dimensions.width, 3) for w in tall}) == 1
    assert {w.level_id for w in tall} == {lv.id for lv in result.model.levels[:2]}


def test_no_posts_along_the_house_the_roof_meets_the_wall() -> None:
    model = _import(_data()).model
    posts = [e for e in model.elements if isinstance(e, Column)]
    ground = model.levels[0].id
    south = min(
        e.position.y for e in model.elements if isinstance(e, Wall) and e.level_id == ground
    )
    # The house face is 0.15 m in front of the wall centreline; no post stands within 0.6 m.
    assert all(south - 0.15 - p.position.y > 0.6 for p in posts)


def test_the_block_depth_is_fitted_to_the_drawing_and_the_width_kept_for_the_rules() -> None:
    result = _import(_data())
    ground = result.model.levels[0].id
    walls = [
        e
        for e in result.model.elements
        if isinstance(e, Wall)
        and e.level_id == ground
        and e.properties.wall_kind == WallKind.EXTERIOR
    ]
    ys = [e.position.y for e in walls]
    assert max(ys) - min(ys) + 0.3 == pytest.approx(11.37, abs=0.01)
    assert any(
        "Kept the layout's width" in a and "2.7 m minimum" in a for a in result.sheet.applied
    )


def test_an_enclosed_one_storey_wing_is_built_with_its_room_door_and_roof() -> None:
    data = _data()
    for e in data["sheet"]["elevations"]:
        for p in e["parts"]:
            if p["kind"] == "covered_terrace":
                p.update(kind="enclosed", use="dining", railing=False)
    result = _import(data)
    assert result.can_import
    assert [i.message for i in result.issues if i.severity == "error"] == []
    assert [i.code for i in result.issues if i.severity != "error"] == []
    els = result.model.elements
    (wing,) = [e for e in els if isinstance(e, Room) and e.semantic_key == "room:wing:1"]
    assert wing.properties.room_type == RoomType.DINING
    roof = next(e for e in els if isinstance(e, Roof) and e.semantic_key == "roof:wing:1")
    assert roof.properties.roof_type == RoofType.GABLE
    doors_in = [
        e
        for e in els
        if isinstance(e, Door)
        and any(
            r.kind == RelationshipKind.CONNECTS and r.target_id == wing.id for r in e.relationships
        )
    ]
    assert doors_in  # reachable from the house
    assert not any(isinstance(e, Column) for e in els)  # a wing, not a terrace
