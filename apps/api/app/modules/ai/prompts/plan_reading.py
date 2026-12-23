"""Prompt for reading a floor-plan image (roadmap decision 21, docs/plan-import.md).

The model reports what the drawing shows — rooms, the sizes written on it, approximate room
boxes as image fractions, doors and window sides — as a `PlanReading`. It never produces wall
coordinates; `plan_import/domain/fit.py` makes the geometry. Changing the wording or structure
of this prompt = bump PLAN_READING_PROMPT_VERSION.
"""

from typing import Any

from app.modules.ai.structured import AIImage, AIMessage, AITask, StructuredRequest
from app.modules.building.enums import RoomType
from app.modules.plan_import.domain.reading import PlanReading

PLAN_READING_PROMPT_VERSION = "plan-reading@4"
PLAN_READING_OUTPUT_NAME = "plan_reading"
PLAN_READING_OUTPUT_DESCRIPTION = (
    "What the floor-plan image shows: rooms with their written sizes and approximate boxes "
    "(fractions of the image), doors between rooms or to the outside, and window sides."
)


def plan_reading_output_schema() -> dict[str, Any]:
    return PlanReading.model_json_schema(mode="validation")


def plan_reading_system_prompt() -> str:
    room_types = ", ".join(t.value for t in RoomType)
    return "\n".join(
        [
            "You read architectural floor-plan images for a residential design platform.",
            "Report only what the drawing shows. Never invent rooms, sizes, doors or windows.",
            "",
            "Rooms:",
            "- One entry per enclosed room or space (also stairs, halls, corridors, balconies).",
            "  Refs R1, R2, … in reading order (top-left to bottom-right).",
            "- name: the label as written (keep the language and spelling); if a room has no",
            "  label, a short descriptive name (e.g. 'Bathroom' for a room with a toilet).",
            f"- room_type: one of: {room_types}; null if unclear. A family room or lounge is",
            "  'living'; a toilet-only room is 'wc'; a dressing room is 'walk_in_closet'.",
            "- written_size: the size text exactly as written next to the room (e.g. '3.6M X",
            "  3.2M'), null if none. width_m / depth_m: those numbers in meters along the",
            "  image's horizontal / vertical axis (convert mm or cm); null when not written.",
            "  Never estimate a size that is not written.",
            "- area_m2: the room's area when written (e.g. '17.9 m²', '17,9'); null if not.",
            "- box: the room's extent on the image, as fractions 0..1 of the image width (x)",
            "  and height (y), origin at the top-left corner, measured to the wall centres.",
            "  Neighbouring rooms that share a wall must share the same edge value.",
            "",
            "Overall dimensions: overall_width_m / overall_depth_m = the total building",
            "dimensions written on the outer dimension lines along the image's horizontal /",
            "vertical axis (e.g. '15 210' mm = 15.21), null when not written. Read every number",
            "on the drawing carefully: they set the true scale of the house.",
            "",
            "Doors: one entry per door or open passage between two rooms (a, b = refs) or from",
            "a room to the outside (b = 'outside'). Windows: one entry per window, with the",
            "side of its room it is on (top/bottom/left/right as seen on the image).",
            "Before answering, check that every room can be reached from an outside door",
            "through your doors. If one cannot, look again for the missed door or open",
            "passage (a gap in a wall, an arch, an opening without a door leaf); list it only",
            "if the drawing shows it, otherwise say so in notes.",
            "",
            "If the image is not a floor plan, set is_floor_plan to false and leave the lists",
            "empty. Put anything uncertain into notes (short sentences).",
        ]
    )


def _user_message(view: str | None) -> str:
    ask = f"answer with the {PLAN_READING_OUTPUT_NAME} JSON object."
    if view is None:
        return f"Read this floor plan and {ask}"
    return " ".join(
        [
            f"This image is cut out of a larger drawing sheet around the floor plan '{view}'.",
            "Read only that floor plan; ignore parts of other drawings (elevations, details,",
            "other plans) that show at the edges. Box fractions refer to this image.",
            f"Then {ask}",
        ]
    )


def build_plan_reading_request(
    image: AIImage, *, max_tokens: int, view: str | None = None
) -> StructuredRequest:
    user = _user_message(view)
    return StructuredRequest(
        task=AITask.READ_FLOOR_PLAN,
        prompt_version=PLAN_READING_PROMPT_VERSION,
        system=plan_reading_system_prompt(),
        messages=(AIMessage(role="user", content=user, images=(image,)),),
        output_name=PLAN_READING_OUTPUT_NAME,
        output_description=PLAN_READING_OUTPUT_DESCRIPTION,
        output_schema=plan_reading_output_schema(),
        max_tokens=max_tokens,
    )


def build_plan_reading_repair_request(
    image: AIImage,
    *,
    previous_output: str,
    issues: list[str],
    max_tokens: int,
    view: str | None = None,
) -> StructuredRequest:
    """One follow-up turn after an answer that did not validate."""
    first = build_plan_reading_request(image, max_tokens=max_tokens, view=view)
    feedback = "\n".join(
        [
            "Your previous answer did not validate:",
            *[f"- {issue}" for issue in issues[:20]],
            "Answer again with one corrected JSON object.",
        ]
    )
    return StructuredRequest(
        task=AITask.READ_FLOOR_PLAN,
        prompt_version=PLAN_READING_PROMPT_VERSION,
        system=first.system,
        messages=(
            *first.messages,
            AIMessage(role="assistant", content=previous_output[:20_000]),
            AIMessage(role="user", content=feedback),
        ),
        output_name=PLAN_READING_OUTPUT_NAME,
        output_description=PLAN_READING_OUTPUT_DESCRIPTION,
        output_schema=first.output_schema,
        max_tokens=max_tokens,
    )
