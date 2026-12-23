"""Rooms every home needs, added to an AI-read specification that left them out (2026-12-15).

Cheaper models read a prompt literally: "3 bedrooms, sauna, mudroom" came back without a kitchen,
a living room or a bathroom (GPT-6 Luna test, docs/ai-pipeline.md §6.4). Whatever model
answered, the interpreter completes the program here — deterministically, before validation —
and records every addition as an assumption the user sees and can change:

- no kitchen and no living space: one open kitchen-living room;
- a living space but no kitchen: a kitchen; a kitchen but no living space: a living room;
- no bathroom at all (en-suites count; a sauna or steam room typed as a bathroom does not):
  one bathroom per two bedrooms, at least one.

Kitchen and living spaces go on the ground floor. Nothing a user asked for is changed or
removed; specs typed in the form never pass through here.
"""

import math
import re

from app.modules.building.specification import (
    Assumption,
    BuildingSpecification,
    RoomFeature,
    RoomRequirement,
    SpecRoomType,
)

# Rooms typed as bathrooms that are not one (the prompt maps saunas to the bathroom type).
NOT_A_BATHROOM = re.compile(r"sauna|steam|banya|hammam|баня|сауна", re.IGNORECASE)


def _count(spec: BuildingSpecification, *types: SpecRoomType) -> int:
    return sum(r.count for r in spec.rooms if r.type in types)


def _free_key(spec: BuildingSpecification, key: str) -> str:
    taken = {r.key for r in spec.rooms}
    n, candidate = 2, key
    while candidate in taken:
        candidate, n = f"{key}_{n}", n + 1
    return candidate


def complete_essentials(spec: BuildingSpecification) -> tuple[BuildingSpecification, list[str]]:
    """The spec with the missing essentials added, and a note per addition."""
    rooms = list(spec.rooms)
    assumptions = list(spec.assumptions)
    notes: list[str] = []

    def add(
        type_: SpecRoomType, key: str, name: str, count: int, reason: str, level: int | None
    ) -> None:
        key = _free_key(spec.model_copy(update={"rooms": rooms}), key)
        rooms.append(RoomRequirement(key=key, type=type_, name=name, count=count, level=level))
        assumptions.append(Assumption(path=f"/rooms/{len(rooms) - 1}", value=name, reason=reason))
        notes.append(f"{name} added: {reason}")

    kitchens = _count(spec, SpecRoomType.KITCHEN, SpecRoomType.OPEN_KITCHEN_LIVING)
    livings = _count(spec, SpecRoomType.LIVING, SpecRoomType.OPEN_KITCHEN_LIVING)
    if not kitchens and not livings:
        add(
            SpecRoomType.OPEN_KITCHEN_LIVING,
            "kitchen_living",
            "Kitchen-living room",
            1,
            "every home needs a kitchen and a living space; none was requested.",
            0,
        )
    elif not kitchens:
        add(SpecRoomType.KITCHEN, "kitchen", "Kitchen", 1, "no kitchen was requested.", 0)
    elif not livings:
        add(SpecRoomType.LIVING, "living", "Living room", 1, "no living room was requested.", 0)

    bathrooms = sum(
        r.count
        for r in spec.rooms
        if r.type == SpecRoomType.BATHROOM and not NOT_A_BATHROOM.search(f"{r.key} {r.name or ''}")
    )
    bedrooms = _count(spec, SpecRoomType.BEDROOM)
    en_suites = sum(r.count for r in spec.rooms if RoomFeature.EN_SUITE in r.features)
    if not bathrooms and not en_suites:
        n = max(1, math.ceil(bedrooms / 2))
        add(
            SpecRoomType.BATHROOM,
            "bathroom",
            "Bathroom",
            n,
            f"no bathroom was requested; {n} for {bedrooms} bedroom(s).",
            None,
        )
    if not notes:
        return spec, []
    return spec.model_copy(update={"rooms": rooms, "assumptions": assumptions}), notes
