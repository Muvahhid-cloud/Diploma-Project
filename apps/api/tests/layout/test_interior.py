"""Rooms inside a shell (S3, docs/3d-engine.md §16.28): the outside is given, the planner divides
the storeys inside it, and the result is a valid house in which every room can be reached."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from shapely.geometry import LineString, box
from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import Door, Railing, Roof, Room, Stair, Wall, Window
from app.modules.building.enums import (
    DoorKind,
    RelationshipKind,
    RoomType,
    StairType,
    WallKind,
)
from app.modules.building.geometry import stair_arrival, stair_region, to_absolute, wall_axis
from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout import shell
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.layout.engine import LayoutResult, generate_layout
from app.modules.layout.interior import Hole, Storey, Want, plan_interior
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SHELLS = sorted((DATA / "fixtures/shells").glob("*.spec.json"))
OPEN = DEFAULT_CONFIG.model_copy(update={"shell_rooms": False})


def _raw(name: str) -> dict[str, Any]:
    path = next(p for p in SHELLS if p.name.startswith(name))
    raw: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return raw


def _build(raw: dict[str, Any], *, rooms: bool = True) -> LayoutResult:
    spec = BuildingSpecification.model_validate(raw)
    config = DEFAULT_CONFIG if rooms else OPEN
    return generate_layout(
        spec, PROFILE, config=config, id_namespace=uuid.UUID(int=7), material_ids=MATERIALS
    )


def _rooms(model: BuildingModel) -> list[Room]:
    return [e for e in model.elements if isinstance(e, Room)]


def _poly(room: Room) -> ShapelyPolygon:
    return ShapelyPolygon(to_absolute(room.properties.boundary, room.position, room.rotation))


def _planned(result: LayoutResult) -> bool:
    return any(r.semantic_key == "room:L0:hall" for r in _rooms(result.model))


def _outside(model: BuildingModel) -> list[str]:
    """Everything one sees from outside, without which rooms it touches."""
    seen = []
    for e in model.elements:
        exterior = isinstance(e, Wall) and e.properties.wall_kind == WallKind.EXTERIOR
        own_door = isinstance(e, Door) and e.properties.door_kind != DoorKind.INTERIOR
        if exterior or own_door or isinstance(e, Window | Roof):
            seen.append(e.model_copy(update={"relationships": [], "name": ""}).model_dump_json())
    return sorted(seen)


@pytest.fixture(scope="module")
def built() -> dict[str, LayoutResult]:
    return {p.name[:2]: _build(_raw(p.name[:2])) for p in SHELLS}


@pytest.mark.parametrize("name", [p.name[:2] for p in SHELLS])
def test_the_house_is_valid_reachable_and_looks_the_same(
    name: str, built: dict[str, LayoutResult]
) -> None:
    model = built[name].model
    issues = validate_model(model, material_ids=MATERIALS)
    assert errors(issues) == []
    assert "ROOM_UNREACHABLE" not in [i.code for i in issues]
    assert _outside(model) == _outside(_build(_raw(name), rooms=False).model)
    # Room sizes and doors keep the rules; only daylight may be short (the windows are given).
    if _planned(built[name]):
        found = {i.code for i in check_model(model, PROFILE)}
        assert found <= {"RULE_GLAZING_RATIO"}


def test_most_reference_shells_get_rooms(built: dict[str, LayoutResult]) -> None:
    open_floors = {n for n, r in built.items() if not _planned(r)}
    for name in open_floors:  # said, never silent
        assert any("left open" in w.message for w in built[name].warnings)
    assert len(open_floors) <= 3


def test_a_family_house_has_the_rooms_it_needs(built: dict[str, LayoutResult]) -> None:
    result = built["02"]
    assert _planned(result)
    rooms = _rooms(result.model)
    types = {r.properties.room_type for r in rooms}
    assert {RoomType.HALL, RoomType.BEDROOM, RoomType.BATHROOM, RoomType.GARAGE} <= types
    assert types & {RoomType.KITCHEN, RoomType.OPEN_KITCHEN_LIVING}
    # Every room has a door, and the stair starts in the hall.
    joined = {
        r.target_id
        for e in result.model.elements
        if isinstance(e, Door)
        for r in e.relationships
        if r.kind == RelationshipKind.CONNECTS
    }
    assert {r.id for r in rooms} <= joined
    stair = next(e for e in result.model.elements if isinstance(e, Stair))
    hall = next(r for r in rooms if r.semantic_key == "room:L0:hall")
    assert [r.target_id for r in stair.relationships] == [hall.id]


def test_rooms_fill_each_storey_without_overlap(built: dict[str, LayoutResult]) -> None:
    model = built["02"].model
    plain = _build(_raw("02"), rooms=False).model
    for level, open_level in zip(model.levels, plain.levels, strict=True):
        polys = [_poly(r) for r in _rooms(model) if r.level_id == level.id]
        for i, a in enumerate(polys):
            assert all(a.intersection(b).area < 0.01 for b in polys[i + 1 :])
        whole = sum(_poly(r).area for r in _rooms(plain) if r.level_id == open_level.id)
        # Only the stair opening may differ (it moves, and has walls beside it).
        assert sum(p.area for p in polys) == pytest.approx(whole, abs=1.0)


def test_no_inside_wall_ends_on_a_window(built: dict[str, LayoutResult]) -> None:
    for result in built.values():
        walls = {e.id: e for e in result.model.elements if isinstance(e, Wall)}
        inside = [w for w in walls.values() if w.properties.wall_kind == WallKind.INTERIOR]
        for e in result.model.elements:
            if not isinstance(e, Window) or e.properties.gable_end:
                continue
            host = walls[e.relationships[0].target_id]
            axis = LineString(wall_axis(host))
            glass = LineString(
                [
                    axis.interpolate(e.position.x),
                    axis.interpolate(e.position.x + e.dimensions.width),
                ]
            )
            for w in inside:
                if w.level_id == e.level_id and w.id != host.id:
                    assert LineString(wall_axis(w)).distance(glass) > 0.05


def _small(width: float, depth: float) -> dict[str, Any]:
    raw = _raw("01")
    raw["targets"]["storeys"] = 2
    raw["shell"] = {
        "volumes": [
            {"key": "main", "x_m": 0, "y_m": 0, "width_m": width, "depth_m": depth,
             "storeys": 2, "roof": {"type": "gable"}}
        ]
    }  # fmt: skip
    return raw


def test_a_small_house_gets_a_stair_that_turns() -> None:
    """6.2 x 8.2 m: a straight flight takes too much of it, a half turn does not."""
    result = _build(_small(6.2, 8.2))
    assert _planned(result)
    model = result.model
    stair = next(e for e in model.elements if isinstance(e, Stair))
    assert stair.properties.stair_type == StairType.HALF_TURN
    assert errors(validate_model(model, material_ids=MATERIALS)) == []
    # Both ends are at the same side, in the hall below and on the landing above.
    for level, probe in ((0, stair.position), (1, None)):
        hall = next(r for r in _rooms(model) if r.semantic_key == f"room:L{level}:hall")
        at = (probe.x, probe.y) if probe else stair_arrival(stair, 0.1)
        assert _poly(hall).buffer(0.01).contains(LineString([at, at]).centroid)
    types = [r.properties.room_type for r in _rooms(model)]
    assert types.count(RoomType.BEDROOM) == 2 and {RoomType.KITCHEN, RoomType.WC} <= set(types)


def test_a_house_too_small_for_a_straight_flight_is_built() -> None:
    """The open floors turn the stair too, where no straight flight fits."""
    result = _build(_small(5.0, 5.0), rooms=False)
    stair = next(e for e in result.model.elements if isinstance(e, Stair))
    assert stair.properties.stair_type == StairType.HALF_TURN
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []


@pytest.mark.parametrize("name", ["01", "02", "08"])
def test_the_stair_opening_upstairs_has_railings(name: str, built: dict[str, LayoutResult]) -> None:
    """Nobody falls in: every open side of the opening has one, but where the stair arrives."""
    model = built[name].model
    stair = next(e for e in model.elements if isinstance(e, Stair))
    region = ShapelyPolygon(stair_region(stair))
    landing = next(r for r in _rooms(model) if r.semantic_key == "room:L1:hall")
    open_side = _poly(landing).exterior.intersection(region.exterior.buffer(0.005)).length
    rails = [e for e in model.elements if isinstance(e, Railing) and "stair_void" in e.semantic_key]
    assert rails and all(e.level_id == landing.level_id for e in rails)
    guarded = sum(e.dimensions.length for e in rails)
    assert guarded == pytest.approx(open_side - stair.dimensions.width, abs=0.1)


def test_people_come_from_the_garage_into_the_hall() -> None:
    """A house whose only entrance is in the garage: the hall takes the door from there."""
    outline, wall = box(0, 0, 12, 9), ((12.0, 1.0), (12.0, 7.0))
    holes = [_window(x, x + 1.8, y) for x in (0.8, 3.4, 6.4, 9.2) for y in (0.0, 9.0)]
    plans = plan_interior(
        [Storey(outline, tuple(holes), (wall,))], _want(*HOME), [], PROFILE, DEFAULT_CONFIG
    )
    hall = plans[0].storeys[0].rooms[0]
    assert hall.poly.buffer(0.01).intersection(LineString(wall)).length > 1.1


def test_the_same_house_gets_the_same_rooms() -> None:
    shell._PLANNED.clear()
    first = _build(_raw("02")).model.model_dump_json()
    shell._PLANNED.clear()
    assert _build(_raw("02")).model.model_dump_json() == first


def test_a_house_of_three_storeys_stays_open_and_says_so() -> None:
    raw = _raw("01")
    raw["targets"]["storeys"] = 3
    raw["shell"] = {
        "volumes": [
            {"key": "main", "x_m": 0, "y_m": 0, "width_m": 11, "depth_m": 9, "storeys": 3,
             "roof": {"type": "gable"}}
        ]
    }  # fmt: skip
    result = _build(raw)
    assert not _planned(result)
    assert any("one or two storeys" in w.message for w in result.warnings)


# --- the planner alone -----------------------------------------------------------------------


def _window(x0: float, x1: float, y: float) -> Hole:
    return Hole((x0, y), (x1, y), "window", (x1 - x0) * 1.5)


def _bungalow(width: float = 14, depth: float = 9.5) -> Storey:
    holes = [Hole((6.5, 0), (7.5, 0), "entrance")]
    holes += [_window(x, x + 1.8, y) for x in (1.0, 3.6, 9.0, 11.6) for y in (0.0, depth)]
    return Storey(box(0, 0, width, depth), tuple(holes))


def _want(*types: RoomType) -> list[Want]:
    return [Want(f"r{i}", t, t.value, 0, f"/rooms/{i}") for i, t in enumerate(types)]


HOME = (RoomType.LIVING, RoomType.KITCHEN, RoomType.BEDROOM, RoomType.BEDROOM, RoomType.BATHROOM)


def test_the_planner_places_every_room_of_a_plain_bungalow() -> None:
    plans = plan_interior([_bungalow()], _want(*HOME), [], PROFILE, DEFAULT_CONFIG)
    assert plans and plans[0].missing == []
    storey = plans[0].storeys[0]
    front_door = LineString([(6.5, 0), (7.5, 0)])
    hall = next(r for r in storey.rooms if r.type == RoomType.HALL)
    living = [r for r in storey.rooms if r.type in (RoomType.LIVING, RoomType.OPEN_KITCHEN_LIVING)]
    assert any(r.poly.exterior.buffer(0.01).contains(front_door) for r in [hall, *living])
    for r in storey.rooms[1:]:
        rule = PROFILE.room(r.type)
        assert r.poly.area >= rule.min_area_m2 - 0.01


def test_a_room_without_a_place_is_named_not_squeezed() -> None:
    many = _want(*HOME, *[RoomType.BEDROOM] * 6)
    plans = plan_interior([_bungalow()], many, [], PROFILE, DEFAULT_CONFIG)
    assert plans and RoomType.BEDROOM in {w.type for w in plans[0].missing}
    beds = [r for r in plans[0].storeys[0].rooms if r.type == RoomType.BEDROOM]
    assert beds and all(r.poly.area >= PROFILE.room(r.type).min_area_m2 - 0.01 for r in beds)


def test_no_plan_rather_than_a_house_without_a_kitchen() -> None:
    dark = Storey(box(0, 0, 14, 9.5), (Hole((6.5, 0), (7.5, 0), "entrance"),))
    assert plan_interior([dark], _want(*HOME), [], PROFILE, DEFAULT_CONFIG) == []


@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    width=st.floats(8, 13).map(lambda v: round(v, 2)),
    depth=st.floats(7, 10).map(lambda v: round(v, 2)),
    storeys=st.integers(1, 2),
    beside=st.sampled_from(["nothing", "garage", "wing"]),
)
def test_random_houses_with_rooms_are_valid(
    width: float, depth: float, storeys: int, beside: str
) -> None:
    raw = _raw("02")
    raw["targets"]["storeys"] = storeys
    volumes: list[dict[str, Any]] = [
        {"key": "main", "x_m": 0, "y_m": 0, "width_m": width, "depth_m": depth,
         "storeys": storeys, "roof": {"type": "gable"}}
    ]  # fmt: skip
    if beside == "nothing" or beside == "wing":
        raw["features"].pop("garage", None)
    if beside != "nothing":
        volumes.append(
            {
                "key": "garage" if beside == "garage" else "wing",
                "x_m": width,
                "y_m": 0.8,
                "width_m": 4.5,
                "depth_m": 6,
                "storeys": 1,
                "garage": beside == "garage",
                "roof": {"type": "flat"},
            }
        )
    raw["shell"] = {"volumes": volumes}
    if storeys == 1:
        for room in raw["rooms"]:
            room["level"] = 0
    result = _build(raw)
    issues = validate_model(result.model, material_ids=MATERIALS)
    assert errors(issues) == []
    assert "ROOM_UNREACHABLE" not in [i.code for i in issues]
    assert _planned(result) or any("left open" in w.message for w in result.warnings)
