"""Half-turn stairs (BuildingModel 1.5.0): the shared plan arithmetic in `geometry.py` that the
validator, the geometric checks and the rules checks all use."""

import math
import uuid

import pytest
from pydantic import ValidationError

from app.modules.building.elements import Stair, StairDimensions, StairProperties
from app.modules.building.enums import Layer, Origin, StairType
from app.modules.building.geometry import (
    flight_risers,
    stair_arrival,
    stair_breadth,
    stair_flight_run,
    stair_high_regions,
    stair_region,
    stair_start,
)
from app.modules.building.primitives import Rotation, Vec3

R, T, W, LANDING = 0.1875, 0.27, 1.0, 1.1


def _stair(kind: StairType = StairType.HALF_TURN, risers: int = 16, yaw: float = 0.0) -> Stair:
    n1 = math.ceil(risers / 2)
    run = (n1 - 1) * T + LANDING if kind == StairType.HALF_TURN else (risers - 1) * T
    return Stair(
        id=uuid.uuid4(),
        name="Stair",
        layer=Layer.STRUCTURE,
        level_id=uuid.uuid4(),
        position=Vec3(x=2.0, y=1.0, z=0.0),
        rotation=Rotation(z=yaw),
        material_id="wood",
        relationships=[],
        origin=Origin.GENERATED,
        semantic_key="stair:t",
        dimensions=StairDimensions(
            width=W,
            run_length=round(run, 4),
            rise_total=risers * R,
            landing_depth=LANDING if kind == StairType.HALF_TURN else None,
        ),
        properties=StairProperties(
            stair_type=kind,
            risers=risers,
            riser_height=R,
            tread_depth=T,
            from_level_id=uuid.uuid4(),
            to_level_id=uuid.uuid4(),
        ),
    )


def test_a_half_turn_needs_its_landing_and_a_straight_stair_has_none() -> None:
    for kind, landing in ((StairType.HALF_TURN, None), (StairType.STRAIGHT, 1.0)):
        doc = _stair(kind).model_dump()
        doc["dimensions"]["landing_depth"] = landing
        with pytest.raises(ValidationError):
            Stair.model_validate(doc)


def test_flights_footprint_and_ends() -> None:
    s = _stair(risers=17)
    assert flight_risers(s) == (9, 8)
    assert stair_breadth(s) == 2 * W
    assert stair_flight_run(s) == pytest.approx(8 * T)
    xs = [p[0] for p in stair_region(s)]
    ys = [p[1] for p in stair_region(s)]
    assert (min(xs), max(xs)) == pytest.approx((2.0, 2.0 + 8 * T + LANDING))
    assert (min(ys), max(ys)) == pytest.approx((1.0, 1.0 + 2 * W))
    assert stair_start(s, 0.2) == pytest.approx((1.8, 1.0 + W / 2))
    # The second flight (8 risers, 7 treads) arrives one tread short of the start line.
    assert stair_arrival(s, 0.2) == pytest.approx((2.0 + T - 0.2, 1.0 + 1.5 * W))


def test_straight_stairs_keep_their_old_arithmetic() -> None:
    s = _stair(StairType.STRAIGHT)
    assert flight_risers(s) == (16,)
    assert stair_arrival(s, 0.3) == pytest.approx((2.0 + 15 * T + 0.3, 1.0 + W / 2))
    (high,) = stair_high_regions(s, 2.0)
    assert min(p[0] for p in high) == pytest.approx(2.0 + 10 * T)  # tread 11 is 2.06 m up


def test_high_regions_follow_the_turn() -> None:
    s = _stair()  # 8 + 8 risers, landing at 1.5 m
    assert len(stair_high_regions(s, 0.0)) == 3  # first flight, landing, second flight
    above_landing = stair_high_regions(s, 1.6)
    assert len(above_landing) == 1  # only the second flight is higher
    ys = [p[1] for p in above_landing[0]]
    assert min(ys) == pytest.approx(1.0 + W)
    assert stair_high_regions(s, 3.0) == []


def test_rotated_half_turn_is_rotated_as_a_whole() -> None:
    s = _stair(yaw=math.pi / 2)
    start, arrival = stair_start(s, 0.0), stair_arrival(s, 0.0)
    # Rotated a quarter turn: the flights run along +y, side by side towards -x.
    assert start[0] == pytest.approx(2.0 - W / 2)
    assert arrival[0] == pytest.approx(2.0 - 1.5 * W)
