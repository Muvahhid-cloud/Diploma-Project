"""Prompt for marking walls photographed at an angle (decision 26, plan-import.md §6.18).

Used for the sides of a house no straight view shows: the AI marks each wall's two vertical edges
and its openings on a 0-1000 grid; `plan_import/domain/angled.py` straightens the wall and
measures it. No metres here. Changing the wording or structure = bump the version.
"""

import json

from app.modules.ai.prompts.picture_marks import place_in_words
from app.modules.ai.structured import AIImage, AIMessage, AITask, StructuredRequest
from app.modules.building.specification import Shell
from app.modules.plan_import.domain.angled import AngledMarks
from app.modules.plan_import.domain.marks_base import grid_schema

ANGLED_MARKS_PROMPT_VERSION = "angled-marks@2"  # @2: shutters
OUTPUT_NAME = "angled_marks"
OUTPUT_DESCRIPTION = "The walls of the house on this picture, with their windows and doors."


def angled_marks_system_prompt() -> str:
    return "\n".join(
        [
            "You mark the walls of a house on ONE picture taken at an angle, usually of a corner",
            "of the house, so that two sides are seen. Each wall gets smaller with distance: its",
            "near vertical edge is drawn taller than its far edge. The walls are straightened and",
            "measured from your marks, so be exact: look at each edge before you write it.",
            "All positions are on a grid of 0-1000 over this image: x from its left edge (0) to",
            "its right edge (1000), y from its top edge (0) to its bottom edge (1000).",
            "The house is known as boxes with a key; use only these keys. Neighbouring houses,",
            "fences and trees are not marked.",
            "- walls [{volume, facade, left_x, left_top_y, left_bottom_y, right_x, right_top_y,",
            "  right_bottom_y, openings}]: one entry for every outside wall of a box that is",
            "  seen whole. facade: front (the street side with the entrance), rear, left or",
            "  right (as seen when facing the front).",
            "  left_x, right_x: the wall's left and right corner on the picture (not the roof's",
            "  overhang). For each corner: top_y = where the wall ends under the roof's lower",
            "  edge there (at a gable end: where the slope starts, not the peak), bottom_y =",
            "  where it meets the ground. A wall of two storeys goes from the ground to the",
            "  roof, over both storeys.",
            "  openings [{kind, x0, y0, x1, y1, shutters}]: every window and door on that",
            "  wall, the glass and frame without shutters. kind: window,",
            "  glass_door (glass down to the floor),",
            "  entrance (the front door, one only) or garage_door. Small and narrow windows",
            "  too; leave out basement windows. Windows on another wall belong to that wall.",
            "  shutters: true when that window has shutters, narrow panels on the wall right",
            "  beside its frame. x0 and x1 are then the inner edges of its two shutters: the",
            "  panels are outside the marked window, never part of its width.",
            "- shutter_color: the colour of the shutters as #rrggbb; null without shutters.",
            "A wall that is partly hidden by another box or cut by the picture's edge is left out.",
            "Answer with one JSON object only.",
        ]
    )


def build_angled_marks_request(
    image: AIImage,
    shell: Shell,
    *,
    max_tokens: int,
    title: str | None = None,
    previous_output: str | None = None,
    issues: list[str] | None = None,
) -> StructuredRequest:
    """The request, or its one repair turn when `previous_output` did not validate."""
    boxes = [
        {
            "key": v.key,
            "place": place_in_words(shell, v.key),
            "storeys": v.storeys,
            "garage": v.garage,
            "roof": v.roof.type.value,
        }
        for v in shell.volumes
    ]
    user = (
        "The house's boxes:\n"
        + json.dumps(boxes, ensure_ascii=False)
        + (f"\nThis picture is titled: {title}" if title else "")
        + f"\nMark the walls on this picture as the {OUTPUT_NAME} JSON object."
    )
    messages = [AIMessage(role="user", content=user, images=(image,))]
    if previous_output is not None:
        feedback = "\n".join(
            [
                "Your previous answer did not validate:",
                *[f"- {issue}" for issue in (issues or [])[:20]],
                "Answer again with one corrected JSON object.",
            ]
        )
        messages += [
            AIMessage(role="assistant", content=previous_output[:20_000]),
            AIMessage(role="user", content=feedback),
        ]
    return StructuredRequest(
        task=AITask.MARK_PICTURE,
        prompt_version=ANGLED_MARKS_PROMPT_VERSION,
        system=angled_marks_system_prompt(),
        messages=tuple(messages),
        output_name=OUTPUT_NAME,
        output_description=OUTPUT_DESCRIPTION,
        output_schema=grid_schema(AngledMarks),
        max_tokens=max_tokens,
    )
