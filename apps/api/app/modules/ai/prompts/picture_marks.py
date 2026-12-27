"""Prompt for marking a house on its pictures (decision 26, plan-import.md §6.17).

Second call of a pictures-only read: the sheet reading gave the house as boxes; this call marks
where those boxes, their gables, windows and doors are on one view (cropped from the sheet), on a
0-1000 grid. Code (`plan_import/domain/marks.py`) measures the sizes from the marks; the AI states
no metres here.
Changing the wording or structure = bump PICTURE_MARKS_PROMPT_VERSION.
"""

import json

from app.modules.ai.structured import AIImage, AIMessage, AITask, StructuredRequest
from app.modules.building.specification import Shell
from app.modules.plan_import.domain.marks import marks_schema

PICTURE_MARKS_PROMPT_VERSION = (
    "picture-marks@3"  # @2: eaves and roof top told apart; @3: shutters, skirt_roof
)
OUTPUT_NAME = "picture_marks"
OUTPUT_DESCRIPTION = "Where the house's walls, roofs, windows and doors are on this view."


def picture_marks_system_prompt() -> str:
    return "\n".join(
        [
            "You mark where the parts of a house are on ONE picture of it, a view of one side.",
            "Sizes are measured from your marks, so be exact: look at each edge before you",
            "write its position.",
            "All positions are on a grid of 0-1000 over this image: x from its left edge (0) to",
            "its right edge (1000), y from its top edge (0) to its bottom edge (1000).",
            "The house is known as boxes with a key; use only these keys. Neighbouring houses,",
            "fences and trees are not marked.",
            "- facade: the side of the house shown: front (the street side with the entrance),",
            "  rear, left or right (left / right as seen when facing the front); null for an",
            "  aerial view or a picture that is mainly of a corner of the house.",
            "- straight: true when the facade is seen straight on (its horizontal lines are",
            "  level), false when it is seen at an angle.",
            "- ground_y: where the house's walls meet the ground.",
            "- boxes [{volume, x0, x1, eaves_y, top_y}]: every box visible.",
            "  x0, x1: the left and right corner of its WALLS (not the roof's overhang, a porch",
            "  or a chimney). eaves_y: where its wall ends under the roof's lower edge (at a",
            "  gable end: the height where the slopes start; at a flat roof: the underside of",
            "  the roof edge). On the long side of a sloped roof this is the gutter line right",
            "  above the top windows, well below the ridge. top_y: its highest roof line,",
            "  without chimneys and without a cross gable. A box partly hidden",
            "  by another: the edges you can see.",
            "- gables [{volume, x0, x1, eaves_y, top_y}]: each cross gable or dormer on that",
            "  facade: the corners of its wall, where its slopes start, and its peak.",
            "- openings [{kind, volume, x0, y0, x1, y1, shutters}]: every window and door,",
            "  the glass and frame without shutters. kind: window,",
            "  glass_door (glass down to the floor),",
            "  entrance (the front door with its side lights, one only) or garage_door. Windows",
            "  side by side with only a post between them are one entry. Include windows in",
            "  gables and dormers, leave out skylights and basement windows.",
            "  shutters: true when that window has shutters, narrow panels on the wall right",
            "  beside its frame; false when there is only wall, trim or a frame beside it. x0 and",
            "  x1 of a window with shutters are the inner edges of its two shutters: the panels",
            "  are outside the marked window, never part of its width.",
            "- shutter_color: the colour of the shutters as #rrggbb; null without shutters.",
            "- skirt_roof: true when a narrow roof hangs on this facade's own wall between two",
            "  storeys and runs along it (its slope faces you). false when there is none, also",
            "  when what you see is the roof of a porch or garage, or such a roof on another",
            "  side seen from its end.",
            "- porch {x0, x1}: the covered entrance porch from its outer posts, front view only;",
            "  null if there is none.",
            "Answer with one JSON object only.",
        ]
    )


def build_picture_marks_request(
    image: AIImage, shell: Shell, *, max_tokens: int, title: str | None = None
) -> StructuredRequest:
    boxes = [
        {
            "key": v.key,
            "place": place_in_words(shell, v.key),
            "storeys": v.storeys,
            "base_storey": v.base_storey,
            "garage": v.garage,
            "roof": v.roof.type.value,
        }
        for v in shell.volumes
    ]
    gables = [{"volume": g.volume, "facade": g.facade, "type": g.type} for g in shell.gables]
    user = (
        "The house's boxes:\n"
        + json.dumps(boxes, ensure_ascii=False)
        + "\nIts cross gables and dormers:\n"
        + json.dumps(gables, ensure_ascii=False)
        + (f"\nThis picture is titled: {title}" if title else "")
        + f"\nMark them on this picture as the {OUTPUT_NAME} JSON object."
    )
    return StructuredRequest(
        task=AITask.MARK_PICTURE,
        prompt_version=PICTURE_MARKS_PROMPT_VERSION,
        system=picture_marks_system_prompt(),
        messages=(AIMessage(role="user", content=user, images=(image,)),),
        output_name=OUTPUT_NAME,
        output_description=OUTPUT_DESCRIPTION,
        output_schema=marks_schema(),
        max_tokens=max_tokens,
    )


def place_in_words(shell: Shell, key: str) -> str:
    """Where a box is, in words: the read metres would invite copying them."""
    v = next(b for b in shell.volumes if b.key == key)
    others = [b for b in shell.volumes if b.key != key]
    if not others:
        return "the whole house"
    big = max(others, key=lambda b: b.width_m * b.depth_m)
    words = []
    if v.x_m + v.width_m / 2 < big.x_m:
        words.append(f"left of {big.key}")
    elif v.x_m + v.width_m / 2 > big.x_m + big.width_m:
        words.append(f"right of {big.key}")
    if v.y_m + v.depth_m / 2 < big.y_m:
        words.append(f"in front of {big.key}")
    elif v.y_m + v.depth_m / 2 > big.y_m + big.depth_m:
        words.append(f"behind {big.key}")
    if v.base_storey > big.base_storey:
        words.append("on an upper storey")
    return ", ".join(words) + " (seen from the street)" if words else "the main part"


def build_picture_marks_repair_request(
    image: AIImage,
    shell: Shell,
    *,
    previous_output: str,
    issues: list[str],
    max_tokens: int,
    title: str | None = None,
) -> StructuredRequest:
    first = build_picture_marks_request(image, shell, max_tokens=max_tokens, title=title)
    feedback = "\n".join(
        [
            "Your previous answer did not validate:",
            *[f"- {issue}" for issue in issues[:20]],
            "Answer again with one corrected JSON object.",
        ]
    )
    return StructuredRequest(
        task=AITask.MARK_PICTURE,
        prompt_version=PICTURE_MARKS_PROMPT_VERSION,
        system=first.system,
        messages=(
            *first.messages,
            AIMessage(role="assistant", content=previous_output[:20_000]),
            AIMessage(role="user", content=feedback),
        ),
        output_name=OUTPUT_NAME,
        output_description=OUTPUT_DESCRIPTION,
        output_schema=first.output_schema,
        max_tokens=max_tokens,
    )
