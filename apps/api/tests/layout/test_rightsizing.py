"""Leftover space in oversized service rooms becomes storage (layout@1.16.0, rightsizing.py).

Regression (2026-12-11) on a real AI reading of a Russian prompt ("Дом 160 м², два этажа, 4
спальни…"): the planner gave the guest WC 14 m². Now the WC keeps about 2.6 m² by its door and
the rest is a store room with its own door; everything stays valid and rules-clean."""

import json
import uuid
from pathlib import Path

from app.modules.building.elements import Door, Room
from app.modules.building.enums import RelationshipKind, RoomType
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.layout.engine import generate_layout
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
SPEC = BuildingSpecification.model_validate(
    json.loads((Path(__file__).parent / "ai-spec-ru-160.json").read_text("utf-8"))
)


def _layout(on: bool):  # type: ignore[no-untyped-def]
    config = DEFAULT_CONFIG.model_copy(update={"room_right_sizing": on})
    return generate_layout(
        SPEC,
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=1,
        material_ids=material_ids(DATA),
        config=config,
    )


def test_the_oversized_wc_gives_its_surplus_to_a_store_room() -> None:
    before = {e.semantic_key: e for e in _layout(False).model.elements if isinstance(e, Room)}
    result = _layout(True)
    model = result.model
    assert errors(validate_model(model, material_ids=material_ids(DATA))) == []
    assert not [i for i in validate_model(model) if i.code == "ROOM_UNREACHABLE"]
    assert check_model(model, PROFILE) == []
    rooms = {e.semantic_key: e for e in model.elements if isinstance(e, Room)}
    wc = next(r for k, r in rooms.items() if r.properties.room_type == RoomType.WC)
    assert before[wc.semantic_key].dimensions.area > 10
    assert wc.dimensions.area < 4.5  # the cap
    store = rooms[f"{wc.semantic_key}:store"]
    assert store.properties.room_type == RoomType.STORAGE
    # The WC keeps its door to the house; the store is reached from the WC's side.
    doors = [e for e in model.elements if isinstance(e, Door)]
    links = [
        {r.target_id for r in d.relationships if r.kind == RelationshipKind.CONNECTS} for d in doors
    ]
    assert any(wc.id in s and store.id in s for s in links)
    assert any(wc.id in s and store.id not in s for s in links)
    assert any("became" in n for n in result.notes)


def test_switched_off_nothing_is_split() -> None:
    model = _layout(False).model
    assert not any(e.semantic_key.endswith(":store") for e in model.elements)
