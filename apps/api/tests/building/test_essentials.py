"""Rooms every home needs are added to AI-read specs that left them out (essentials.py).

Regression (2026-12-15): GPT-6 Luna read "Scandinavian style house … 3 bedrooms, sauna, mudroom"
as bedrooms, a sauna (typed bathroom) and a mudroom — no kitchen, living room or bathroom."""

from app.modules.building.essentials import complete_essentials
from app.modules.building.specification import BuildingSpecification, SpecRoomType


def _spec(*rooms: dict) -> BuildingSpecification:  # type: ignore[type-arg]
    return BuildingSpecification.model_validate(
        {"name": "t", "targets": {"storeys": 2}, "rooms": list(rooms)}
    )


def _types(spec: BuildingSpecification) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in spec.rooms:
        out[r.type] = out.get(r.type, 0) + r.count
    return out


def test_the_literal_scandinavian_reading_gets_kitchen_living_and_bathrooms() -> None:
    spec, notes = complete_essentials(
        _spec(
            {"key": "bedroom", "type": "bedroom", "count": 3},
            {"key": "sauna", "type": "bathroom", "name": "Sauna"},
            {"key": "mudroom", "type": "utility", "name": "Mudroom"},
        )
    )
    t = _types(spec)
    assert t[SpecRoomType.OPEN_KITCHEN_LIVING] == 1
    assert t[SpecRoomType.BATHROOM] == 1 + 2  # the sauna + 2 bathrooms for 3 bedrooms
    assert len(notes) == 2
    paths = {a.path for a in spec.assumptions}
    assert {f"/rooms/{i}" for i in (3, 4)} <= paths
    kitchen = next(r for r in spec.rooms if r.type == SpecRoomType.OPEN_KITCHEN_LIVING)
    assert kitchen.level == 0


def test_one_missing_half_is_added() -> None:
    spec, _ = complete_essentials(
        _spec(
            {"key": "living", "type": "living"},
            {"key": "bedroom", "type": "bedroom", "count": 2},
            {"key": "bathroom", "type": "bathroom"},
        )
    )
    assert _types(spec)[SpecRoomType.KITCHEN] == 1
    spec, _ = complete_essentials(
        _spec({"key": "kitchen", "type": "kitchen"}, {"key": "bathroom", "type": "bathroom"})
    )
    assert _types(spec)[SpecRoomType.LIVING] == 1


def test_en_suites_count_as_bathrooms_and_complete_specs_are_untouched() -> None:
    complete = _spec(
        {"key": "kitchen_living", "type": "open_kitchen_living"},
        {"key": "bedroom", "type": "bedroom", "count": 4, "features": ["en_suite"]},
    )
    spec, notes = complete_essentials(complete)
    assert spec == complete and notes == []


def test_added_keys_never_clash() -> None:
    spec, _ = complete_essentials(
        _spec({"key": "bathroom", "type": "bedroom"}, {"key": "living", "type": "living"})
    )
    keys = [r.key for r in spec.rooms]
    assert len(keys) == len(set(keys))
    assert "bathroom_2" in keys
