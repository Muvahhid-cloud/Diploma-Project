import math

from app.modules.building.enums import RoomType
from app.modules.plan_import.domain.drawing import Arc, Drawing, Segment, Text
from app.modules.plan_import.domain.recognize import (
    ImportedPlan,
    Point,
    RecognizeConfig,
    RecognizedWall,
    recognize,
    room_type_of,
)
from tests.plan_import.drawings import EXT, INT, sample_house


def _wall(plan: ImportedPlan, start: Point, end: Point) -> RecognizedWall:
    for w in plan.walls:
        if {w.start, w.end} == {start, end}:
            return w
    raise AssertionError(f"no wall {start}-{end} in {[(w.start, w.end) for w in plan.walls]}")


def test_walls_on_centerlines_with_thickness_and_corners_joined() -> None:
    plan = recognize(sample_house())
    assert len(plan.walls) == 5, plan.walls
    south = _wall(plan, (0.0, 0.0), (10.0, 0.0))
    north = _wall(plan, (0.0, 8.0), (10.0, 8.0))
    west = _wall(plan, (0.0, 0.0), (0.0, 8.0))
    east = _wall(plan, (10.0, 0.0), (10.0, 8.0))
    inner = _wall(plan, (6.0, 0.0), (6.0, 8.0))  # T-junctions reach the exterior centerlines
    for w in (south, north, west, east):
        assert w.thickness == EXT and w.exterior
    assert inner.thickness == INT and not inner.exterior


def test_openings_doors_with_hinges_and_windows_from_glazing_lines() -> None:
    plan = recognize(sample_house())
    walls = {w.key: w for w in plan.walls}
    got = sorted(
        (walls[o.wall_key].start, walls[o.wall_key].end, o.kind, o.offset, o.width, o.hinge)
        for o in plan.openings
    )
    assert got == sorted(
        [
            ((0.0, 0.0), (10.0, 0.0), "door", 1.5, 0.9, "start"),  # entrance
            ((6.0, 0.0), (6.0, 8.0), "door", 3.0, 0.8, "start"),
            ((0.0, 8.0), (10.0, 8.0), "window", 2.0, 1.5, None),
            ((10.0, 0.0), (10.0, 8.0), "window", 3.0, 1.5, None),
        ]
    )


def test_rooms_from_closed_regions_named_by_their_labels() -> None:
    plan = recognize(sample_house())
    rooms = {r.name: r for r in plan.rooms}
    assert set(rooms) == {"Living room", "Спальня"}
    assert rooms["Living room"].room_type == RoomType.LIVING
    assert rooms["Спальня"].room_type == RoomType.BEDROOM  # Russian labels too
    assert sorted(rooms["Living room"].polygon) == [(0.0, 0.0), (0.0, 8.0), (6.0, 0.0), (6.0, 8.0)]
    assert all(r.labeled for r in plan.rooms)
    assert plan.warnings == []


def test_deterministic() -> None:
    assert recognize(sample_house()) == recognize(sample_house())


def test_problems_become_warnings_never_silent_guesses() -> None:
    d = sample_house()
    d.texts = [t for t in d.texts if t.text != "Спальня"]  # the bedroom loses its name
    d.segments.append(Segment(20.0, 0.0, 23.0, 2.0))  # a diagonal line
    plan = recognize(d)
    codes = {w.code for w in plan.warnings}
    assert {"ROOM_UNLABELED", "LINE_NOT_ORTHOGONAL"} <= codes
    unnamed = next(r for r in plan.rooms if not r.labeled)
    assert unnamed.room_type == RoomType.HALL  # neutral, to be set in the review


def test_empty_drawing_reports_no_walls() -> None:
    plan = recognize(Drawing(texts=[Text(0, 0, "Kitchen")]))
    assert plan.walls == [] and [w.code for w in plan.warnings] == ["NO_WALLS"]


def test_room_words() -> None:
    assert room_type_of("Master bedroom") == RoomType.BEDROOM
    assert room_type_of("Kitchen / living") == RoomType.OPEN_KITCHEN_LIVING
    assert room_type_of("WC") == RoomType.WC
    assert room_type_of("Кухня") == RoomType.KITCHEN
    assert room_type_of("Санузел") == RoomType.BATHROOM
    assert room_type_of("Garage") == RoomType.GARAGE
    assert room_type_of("12.4") is None


def test_a_door_near_a_wall_end_does_not_turn_the_open_stretch_into_a_door() -> None:
    """Two walls on one line with 2.8 m of open space between them; a 0.9 m door stands on the
    crossing wall right at the corner. The stretch stays open (no 2.8 m wide door)."""
    d = Drawing()
    for y in (-0.15, 0.15):
        d.segments += [Segment(0, y, 3, y), Segment(5.8, y, 9, y)]
    d.arcs.append(Arc(3.0, 0.3, 0.9, 0.0, math.pi / 2))
    plan = recognize(d, RecognizeConfig(empty_gaps_are_doors=False))
    assert not [o for o in plan.openings if o.width > 2]
    d.arcs.append(Arc(3.0, 0.0, 2.8, 0.0, math.pi / 2))  # a real one: as wide as the gap
    plan = recognize(d, RecognizeConfig(empty_gaps_are_doors=False))
    assert [round(o.width, 1) for o in plan.openings] == [2.8]
    d.arcs[-1:] = [Arc(3.0, 0.0, 1.4, 0.0, math.pi / 2)]  # one leaf of two is not enough
    assert not recognize(d, RecognizeConfig(empty_gaps_are_doors=False)).openings
    d.arcs.append(Arc(5.8, 0.0, 1.4, math.pi / 2, math.pi))
    assert len(recognize(d, RecognizeConfig(empty_gaps_are_doors=False)).openings) == 1
