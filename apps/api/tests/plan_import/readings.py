"""AI plan readings for the tests (what a vision model returns; docs/plan-import.md).

`upper_floor()` is a reading of a real marketing floor plan (650 x 411 px, upper floor: four
bedrooms, family room, two bathrooms, hall, stair, balcony; sizes written on the drawing).
"""

from typing import Any

from app.modules.plan_import.domain.reading import PlanReading

#: Image height / width of that plan.
UPPER_FLOOR_ASPECT = 411 / 650


def _room(
    ref: str,
    name: str,
    box: tuple[float, float, float, float],
    room_type: str | None = None,
    size: tuple[float, float] | None = None,
) -> dict[str, Any]:
    w, d = size if size else (None, None)
    return {
        "ref": ref,
        "name": name,
        "room_type": room_type,
        "written_size": f"{w}M X {d}M" if size else None,
        "width_m": w,
        "depth_m": d,
        "box": dict(zip(("x0", "y0", "x1", "y1"), box, strict=True)),
    }


def upper_floor() -> PlanReading:
    return PlanReading.model_validate(
        {
            "is_floor_plan": True,
            "storey": "upper floor",
            "rooms": [
                _room(
                    "R1", "MASTER'S BEDROOM", (0.018, 0.287, 0.372, 0.730), "bedroom", (5.7, 4.5)
                ),
                _room("R2", "BEDROOM 1", (0.372, 0.036, 0.600, 0.328), "bedroom", (3.6, 3.2)),
                _room("R3", "BEDROOM 2", (0.720, 0.036, 0.985, 0.328), "bedroom", (4.0, 3.2)),
                _room("R4", "BEDROOM 3", (0.372, 0.474, 0.600, 0.949), "bedroom", (3.6, 4.5)),
                _room("R5", "FAMILY", (0.715, 0.341, 0.985, 0.730), "living", (6.0, 4.0)),
                _room("R6", "Bathroom", (0.146, 0.036, 0.372, 0.287), "bathroom"),
                _room("R7", "Bathroom 2", (0.600, 0.036, 0.720, 0.243), "bathroom"),
                _room("R8", "Hall", (0.372, 0.328, 0.715, 0.474), "hall"),
                _room("R9", "Stair", (0.715, 0.730, 0.985, 0.975), "staircase"),
                _room("R10", "BALCONY", (0.018, 0.730, 0.372, 0.975), "balcony", (5.7, 2.4)),
            ],
            "doors": [
                {"a": "R1", "b": "R8"},
                {"a": "R2", "b": "R8"},
                {"a": "R4", "b": "R8"},
                {"a": "R5", "b": "R8"},
                {"a": "R3", "b": "R5"},
                {"a": "R6", "b": "R1"},
                {"a": "R7", "b": "R2"},
                {"a": "R9", "b": "R5"},
            ],
            "windows": [
                {"room": "R1", "side": "left"},
                {"room": "R2", "side": "top"},
                {"room": "R3", "side": "top"},
                {"room": "R3", "side": "right"},
                {"room": "R4", "side": "bottom"},
                {"room": "R5", "side": "right"},
                {"room": "R6", "side": "top"},
            ],
            "notes": [],
        }
    )


def small_house() -> PlanReading:
    """A rectangular ground floor (10 x 4 m): living room and kitchen, bedroom; an entrance."""
    return PlanReading.model_validate(
        {
            "is_floor_plan": True,
            "storey": "ground floor",
            "rooms": [
                _room("R1", "LIVING", (0.05, 0.1, 0.55, 0.9), "living", (5.0, 4.0)),
                _room("R2", "KITCHEN", (0.55, 0.1, 0.75, 0.9), "kitchen", (2.0, 4.0)),
                _room("R3", "BEDROOM", (0.75, 0.1, 0.95, 0.9), "bedroom", (2.0, 4.0)),
            ],
            "doors": [
                {"a": "R1", "b": "outside"},
                {"a": "R1", "b": "R2"},
                {"a": "R2", "b": "R3"},
            ],
            "windows": [
                {"room": "R1", "side": "bottom"},
                {"room": "R1", "side": "left"},
                {"room": "R2", "side": "top"},
                {"room": "R3", "side": "right"},
                {"room": "R3", "side": "top"},
            ],
        }
    )


def view(
    ref: str,
    kind: str,
    box: tuple[float, float, float, float],
    title: str | None = None,
    storey_index: int | None = None,
    main_building: bool = True,
) -> dict[str, Any]:
    return {
        "ref": ref,
        "kind": kind,
        "title": title,
        "box": dict(zip(("x0", "y0", "x1", "y1"), box, strict=True)),
        "summary": f"A {kind.replace('_', ' ')}.",
        "storey_index": storey_index,
        "main_building": main_building,
    }


def single_plan_sheet() -> dict[str, Any]:
    """The sheet reading of an image that is one floor plan (read from the whole image)."""
    return {
        "is_architectural": True,
        "views": [view("V1", "floor_plan", (0.0, 0.0, 1.0, 1.0), "Upper floor", 1)],
    }


def composite_sheet() -> dict[str, Any]:
    """A sheet like a real working drawing: elevations, a floor plan, a kitchen detail, an
    unrelated apartment sketch and a foundation detail, with written heights and roof."""
    return {
        "is_architectural": True,
        "views": [
            view("V1", "elevation", (0.05, 0.05, 0.55, 0.45), "Front elevation"),
            view("V2", "elevation", (0.62, 0.05, 0.95, 0.45), "Side elevation"),
            view("V3", "floor_plan", (0.03, 0.5, 0.33, 0.98), "Ground floor", 0),
            view("V4", "detail", (0.55, 0.5, 0.7, 0.75), "Kitchen"),
            view("V5", "floor_plan", (0.38, 0.65, 0.72, 0.98), "Living room", None, False),
            view("V6", "foundation_plan", (0.74, 0.5, 0.97, 0.98), "Foundation wall"),
        ],
        "building": {
            "storeys": 2,
            "ceiling_height_m": 2.7,
            "roof_type": "hip",
            "roof_pitch_deg": 22.5,
            "garage": True,
            "facade_materials": ["Rendered masonry"],
            "roof_material": "Roof tiles",
            "facts": ["Colorbond garage door"],
        },
        "notes": [],
    }
