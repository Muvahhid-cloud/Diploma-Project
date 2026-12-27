"""Furniture seen on a plan: room types, storeys, and where it is put (`things.py`)."""

import json
import math
import uuid
from collections import Counter
from pathlib import Path

import pytest
from shapely.geometry import Polygon, box

from app.modules.building.elements import Door, Furniture, Room, Wall
from app.modules.building.enums import FurnitureKind, RoomType
from app.modules.building.geometry import to_absolute, wall_frame
from app.modules.building.migrations import load_model
from app.modules.building.model import BuildingModel
from app.modules.building.validation import validate_model
from app.modules.plan_import.domain.build import BuildOptions, build_model
from app.modules.plan_import.domain.complete import rectangles
from app.modules.plan_import.domain.fit import apply_room_types, fit_reading
from app.modules.plan_import.domain.reading import Box, PlanReading
from app.modules.plan_import.domain.recognize import RecognizeConfig, recognize
from app.modules.plan_import.domain.things import (
    Seen,
    place_things,
    room_type,
    storeys,
    with_room_types,
    with_wash_stands,
)
from app.shared.data_files import material_ids
from evals.recognizer.plans import THING_OF

DATA = Path(__file__).resolve().parents[4] / "data"
NS = uuid.UUID("5f8c8e2a-3b1d-4a77-9e0b-1f2a3b4c5d6e")

#: Two rooms side by side, 10 x 5 m: a bedroom left, a living room right.
SEEN = [
    Seen("bed", (0.14, 0.03, 0.32, 0.43)),
    Seen("table", (0.08, 0.03, 0.13, 0.11)),
    Seen("cupboard", (0.12, 0.86, 0.34, 0.98)),
    Seen("sofa", (0.88, 0.03, 0.98, 0.45)),
    Seen("tv", (0.52, 0.06, 0.56, 0.38)),
    Seen("table", (0.68, 0.14, 0.75, 0.34)),
]


def _reading() -> PlanReading:
    return PlanReading.model_validate(
        {
            "is_floor_plan": True,
            "overall_width_m": 10.3,
            "rooms": [
                {"ref": "R1", "name": "Room 1", "box": {"x0": 0, "y0": 0, "x1": 0.5, "y1": 1}},
                {"ref": "R2", "name": "Room 2", "box": {"x0": 0.5, "y0": 0, "x1": 1, "y1": 1}},
            ],
            "doors": [{"a": "R1", "b": "R2"}, {"a": "R2", "b": "outside"}],
            "windows": [{"room": "R1", "side": "left"}, {"room": "R2", "side": "bottom"}],
        }
    )


def _built(reading: PlanReading, aspect: float) -> BuildingModel:
    fit = fit_reading(reading, aspect=aspect)
    plan = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(plan, fit.room_types)
    return build_model(plan, BuildOptions(id_namespace=NS))


def _placed(seen: list[Seen]) -> tuple[BuildingModel, dict[FurnitureKind, Furniture]]:
    reading = with_room_types(_reading(), seen)
    model = _built(reading, 0.5)
    things, _ = place_things(
        model, model.levels[0].id, reading, seen, lambda key: uuid.uuid5(NS, key)
    )
    model = model.model_copy(update={"elements": [*model.elements, *things]})
    kinds = {t.properties.furniture_kind: t for t in things if isinstance(t, Furniture)}
    return model, kinds


def test_furniture_says_what_a_room_is_for() -> None:
    reading = with_room_types(_reading(), SEEN)
    assert [(r.name, r.room_type) for r in reading.rooms] == [
        ("Bedroom", RoomType.BEDROOM),
        ("Living room", RoomType.LIVING),
    ]
    box = (0.1, 0.1, 0.2, 0.2)
    assert room_type([Seen("toilet", box), Seen("basin", box)]) == RoomType.WC
    assert room_type([Seen("toilet", box), Seen("shower", box)]) == RoomType.BATHROOM
    assert room_type([Seen("cupboard", box)]) is None
    # A wash-stand looks like a counter; a flat in one room has a sofa too.
    assert room_type([Seen("kitchen", box), Seen("bath", box)]) == RoomType.BATHROOM
    assert room_type([Seen("kitchen", box), Seen("toilet", box)]) == RoomType.WC
    assert room_type([Seen("kitchen", box)]) == RoomType.KITCHEN


def test_a_wash_stand_is_no_kitchen() -> None:
    seen = [Seen("bath", (0.1, 0.1, 0.3, 0.2)), Seen("kitchen", (0.1, 0.8, 0.25, 0.9))]
    reading = with_room_types(_reading(), seen)
    assert reading.rooms[0].room_type == RoomType.BATHROOM
    assert [s.what for s in with_wash_stands(seen, reading)] == ["bath", "basin"]


def test_a_type_that_was_read_is_kept() -> None:
    data = _reading().model_dump(mode="json")
    data["rooms"][0]["room_type"] = "study"
    reading = with_room_types(PlanReading.model_validate(data), SEEN)
    assert (reading.rooms[0].name, reading.rooms[0].room_type) == ("Room 1", RoomType.STUDY)


def test_things_stand_where_they_are_drawn() -> None:
    model, kinds = _placed(SEEN)
    issues = validate_model(model, material_ids=material_ids(DATA))
    assert not [i for i in issues if i.severity == "error"]
    assert not [i for i in issues if i.code == "FURNITURE_OUTSIDE_ROOMS"]
    assert set(kinds) == {
        FurnitureKind.BED,
        FurnitureKind.NIGHTSTAND,
        FurnitureKind.WARDROBE,
        FurnitureKind.SOFA,
        FurnitureKind.TV_UNIT,
        FurnitureKind.COFFEE_TABLE,
    }
    rooms = {r.id: r.name for r in model.elements if isinstance(r, Room)}
    where = {k: rooms[f.relationships[0].target_id] for k, f in kinds.items()}
    assert where[FurnitureKind.BED] == "Bedroom" and where[FurnitureKind.SOFA] == "Living room"
    # The bed's head is on the top wall, so its front looks down the page (-y).
    bed, sofa, tv = (
        kinds[k] for k in (FurnitureKind.BED, FurnitureKind.SOFA, FurnitureKind.TV_UNIT)
    )
    assert math.isclose(math.cos(bed.rotation.z), 1, abs_tol=1e-6)
    # Sofa and TV look at each other along x.
    assert math.isclose(math.sin(sofa.rotation.z), -1, abs_tol=1e-6)
    assert math.isclose(math.sin(tv.rotation.z), 1, abs_tol=1e-6)
    assert tv.position.x < sofa.position.x and abs(tv.position.y - sofa.position.y) < 0.3


def test_nothing_stands_in_a_wall_or_before_a_door() -> None:
    crowded = [
        *SEEN,
        Seen("cupboard", (0.44, 0.4, 0.5, 0.6)),
        Seen("chair", (0.47, 0.5, 0.52, 0.6)),
    ]
    model, _ = _placed(crowded)
    level = [e for e in model.elements if isinstance(e, Wall)]
    walls = [wall_frame(w).footprint() for w in level]
    for f in (e for e in model.elements if isinstance(e, Furniture)):
        turned = abs(math.sin(f.rotation.z)) > 0.5
        w, d = f.dimensions.width, f.dimensions.depth
        hx, hy = (d / 2, w / 2) if turned else (w / 2, d / 2)
        foot = box(f.position.x - hx, f.position.y - hy, f.position.x + hx, f.position.y + hy)
        assert all(foot.intersection(Polygon(p)).area < 0.04 * foot.area for p in walls), f.name
    names = Counter(f.name for f in model.elements if isinstance(f, Furniture))
    assert names["Wardrobe"] + names["Bookshelf"] == 1  # the one before the door is left out


def test_things_outside_every_room_and_cars_are_not_built() -> None:
    _, kinds = _placed([Seen("car", (0.1, 0.1, 0.3, 0.9))])
    assert not kinds


def test_deterministic() -> None:
    assert _placed(SEEN)[0] == _placed(SEEN)[0]


def test_the_storeys_of_a_page() -> None:
    box = (0.1, 0.1, 0.2, 0.2)
    ground = (_reading(), [Seen("kitchen", box), Seen("car", box), Seen("bed", box)])
    upper = (_reading(), [Seen("bed", box), Seen("bed", box), Seen("bath", box)])
    assert storeys([upper, ground]) == [1, 0]
    assert storeys([ground, upper]) == [0, 1]
    assert storeys([upper, upper]) == [0, 1]  # nothing to go by: the order on the page


def test_designed_houses_get_their_own_furniture_back(demo_like: list[BuildingModel]) -> None:
    """A storey's own rooms and furniture, seen as on a drawing, come back as they were."""
    right = total = 0
    for model in demo_like:
        for level in model.levels:
            here = [e for e in model.elements if e.level_id == level.id]
            rooms = [e for e in here if isinstance(e, Room)]
            items = [e for e in here if isinstance(e, Furniture)]
            shapes = {
                r.id: to_absolute(r.properties.boundary, r.position, r.rotation) for r in rooms
            }
            names = Counter(r.name for r in rooms)
            if not items or max(names.values()) > 1:
                continue
            size = 1.0 + max(max(abs(v) for p in s for v in p) for s in shapes.values())

            def on_page(x: float, y: float, size: float = size) -> tuple[float, float]:
                return (x + size) / (2 * size), (size - y) / (2 * size)

            read = []
            more: dict[str, list[Box]] = {}
            for n, r in enumerate(rooms):  # an angled room has several boxes, the largest first
                found = sorted(
                    rectangles(Polygon(shapes[r.id])),
                    key=lambda q: -(q[2] - q[0]) * (q[3] - q[1]),
                )
                spots = []
                for x0, y0, x1, y1 in found:
                    (a0, b0), (a1, b1) = on_page(x0, y1), on_page(x1, y0)
                    if min(a1 - a0, b1 - b0) >= 0.01:
                        spots.append(Box(x0=a0, y0=b0, x1=a1, y1=b1))
                more[f"R{n + 1}"] = spots[1:]
                read.append({"ref": f"R{n + 1}", "name": r.name, "box": spots[0].model_dump()})
            seen = []
            for f in items:
                turned = abs(math.sin(f.rotation.z)) > 0.5
                w, d = f.dimensions.width, f.dimensions.depth
                hx, hy = (d / 2, w / 2) if turned else (w / 2, d / 2)
                a = on_page(f.position.x - hx, f.position.y + hy)
                b = on_page(f.position.x + hx, f.position.y - hy)
                seen.append(Seen(THING_OF[f.properties.furniture_kind], (*a, *b)))  # type: ignore[arg-type]
            reading = PlanReading.model_validate({"is_floor_plan": True, "rooms": read})
            bare = model.model_copy(
                update={"elements": [e for e in model.elements if not isinstance(e, Furniture)]}
            )
            things, _ = place_things(
                bare, level.id, reading, seen, lambda key: uuid.uuid5(NS, key), more
            )
            placed = [t for t in things if isinstance(t, Furniture)]
            for f in items:
                total += 1
                right += any(
                    p.properties.furniture_kind == f.properties.furniture_kind
                    and math.hypot(p.position.x - f.position.x, p.position.y - f.position.y) < 0.3
                    and (
                        f.properties.furniture_kind
                        in (
                            FurnitureKind.DINING_TABLE,
                            FurnitureKind.COFFEE_TABLE,
                            FurnitureKind.KITCHEN_ISLAND,
                            FurnitureKind.SHOWER,  # the same from every side
                        )
                        or math.cos(p.rotation.z - f.rotation.z) > 0.9
                    )
                    for p in placed
                )
    assert total > 60
    assert right / total > 0.85, f"{right} of {total}"


@pytest.fixture(scope="module")
def demo_like() -> list[BuildingModel]:
    folder = DATA / "fixtures"
    found = sorted(folder.glob("*.model.json"))
    models = [load_model(json.loads(p.read_text("utf-8"))) for p in found]
    return [m for m in models if any(isinstance(e, Door) for e in m.elements)]
