"""Prompt for reading the openings of a picture's house (S4, plan-import.md §6.14).

Second call of a pictures-only read: the sheet reading already gave the shell (boxes in
metres); this call lists only the windows, glass doors and the entrance where the picture shows
them, on those boxes. Kept separate so the first reading stays on the masses and roofs.
Changing the wording or structure = bump SHELL_OPENINGS_PROMPT_VERSION.
"""

import json
from typing import Any

from app.modules.ai.structured import AIImage, AIMessage, AITask, StructuredRequest
from app.modules.building.specification import Shell
from app.modules.plan_import.domain.sheet import ShellOpeningsReading

SHELL_OPENINGS_PROMPT_VERSION = "shell-openings@1"
OUTPUT_NAME = "shell_openings"
OUTPUT_DESCRIPTION = "Every window, glass door and the entrance door, on the boxes of the house."


def shell_openings_system_prompt() -> str:
    return "\n".join(
        [
            "You read where the windows and doors of a house are, from pictures of it (often",
            "a sheet of front, rear, left, right, aerial and perspective views).",
            "The house is already known as boxes (its shell): each box has a key, a position",
            "x_m (along the front, from the house's left end as seen from the street), y_m",
            "(back from the front), width_m, depth_m, storeys and base_storey.",
            "List EVERY opening you see on every facade view, storey by storey:",
            "- volume: the key of the box whose wall it is in; facade: front, rear, left or",
            "  right (left/right as seen when facing the front);",
            "- storey: 0 = ground, 1 = the floor above, ...;",
            "- center: the opening's middle along that box's facade as seen from OUTSIDE that",
            "  facade, 0 = its left end, 1 = its right end (on the rear facade seen from",
            "  behind, left and right are swapped compared with the front view);",
            "- width_m, height_m: estimated (a door is ~0.9 x 2.1 m, a storey ~3 m);",
            "- kind: window, glass_door (glass down to the floor) or entrance (the front door,",
            "  one only).",
            "Two windows side by side with only a post between them are one entry of their",
            "total width. Count carefully on each view: every window you see is one entry.",
            "Leave out garage doors, dormers and windows in the roof. Use only the box keys",
            "given. Answer with one JSON object only.",
        ]
    )


def build_shell_openings_request(
    image: AIImage, shell: Shell, *, max_tokens: int
) -> StructuredRequest:
    boxes = [
        {
            "key": v.key,
            "x_m": v.x_m,
            "y_m": v.y_m,
            "width_m": v.width_m,
            "depth_m": v.depth_m,
            "storeys": v.storeys,
            "base_storey": v.base_storey,
            "garage": v.garage,
        }
        for v in shell.volumes
    ]
    user = (
        "The house's boxes:\n"
        + json.dumps(boxes, ensure_ascii=False)
        + f"\nList its openings as the {OUTPUT_NAME} JSON object."
    )
    return StructuredRequest(
        task=AITask.READ_SHELL_OPENINGS,
        prompt_version=SHELL_OPENINGS_PROMPT_VERSION,
        system=shell_openings_system_prompt(),
        messages=(AIMessage(role="user", content=user, images=(image,)),),
        output_name=OUTPUT_NAME,
        output_description=OUTPUT_DESCRIPTION,
        output_schema=shell_openings_output_schema(),
        max_tokens=max_tokens,
    )


def build_shell_openings_repair_request(
    image: AIImage, shell: Shell, *, previous_output: str, issues: list[str], max_tokens: int
) -> StructuredRequest:
    first = build_shell_openings_request(image, shell, max_tokens=max_tokens)
    feedback = "\n".join(
        [
            "Your previous answer did not validate:",
            *[f"- {issue}" for issue in issues[:20]],
            "Answer again with one corrected JSON object.",
        ]
    )
    return StructuredRequest(
        task=AITask.READ_SHELL_OPENINGS,
        prompt_version=SHELL_OPENINGS_PROMPT_VERSION,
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


def shell_openings_output_schema() -> dict[str, Any]:
    return ShellOpeningsReading.model_json_schema(mode="validation")
