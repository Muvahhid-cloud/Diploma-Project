"""Rooms in a test picture whose plan once went wrong. Free: its saved reading."""

import json

from shapely.geometry import LineString
from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import Door, Room, Stair, Wall
from app.modules.building.enums import DoorKind, RelationshipKind, RoomType, StairType
from app.modules.building.geometry import stair_region, wall_axis
from app.modules.plan_import.domain.sheet import ImportReading
from evals.picture_batch import PICTURES, _build, pictures


def test_no_door_opens_into_the_turning_stair_of_a_small_house() -> None:
    """House 03 (6.0 x 8.6 m): a stair that turns leaves room for a living room and two bedrooms.
    The garage door once stood under its landing."""
    name = "03_modern_flat_roof_stucco_wood"
    doc = json.loads((PICTURES / "readings" / f"{name}.json").read_text("utf-8"))
    path = next(p for p in pictures({name}, scored=True))
    model, _, _ = _build(path, ImportReading.model_validate(doc["reading"]), None)
    assert model is not None
    types = [e.properties.room_type for e in model.elements if isinstance(e, Room)]
    assert RoomType.LIVING in types and types.count(RoomType.BEDROOM) >= 2
    stair = next(e for e in model.elements if isinstance(e, Stair))
    assert stair.properties.stair_type == StairType.HALF_TURN
    region = ShapelyPolygon(stair_region(stair))
    walls = {e.id: e for e in model.elements if isinstance(e, Wall)}
    inside = [
        e
        for e in model.elements
        if isinstance(e, Door)
        and e.level_id == stair.level_id
        and e.properties.door_kind == DoorKind.INTERIOR
    ]
    assert inside
    for door in inside:
        host = next(r for r in door.relationships if r.kind == RelationshipKind.HOSTED_BY)
        axis = LineString(wall_axis(walls[host.target_id]))
        middle = axis.interpolate(door.position.x + door.dimensions.width / 2)
        assert region.distance(middle) > 0.4, door.semantic_key
