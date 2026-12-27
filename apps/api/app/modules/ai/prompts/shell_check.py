"""Prompt for comparing the built shell with the uploaded picture (S5, plan-import.md §6.13).

Image 1 is the user's picture (often a sheet of front / rear / left / right / aerial /
perspective views), image 2 BuildAI's house rendered the same way (`plan_import/domain/views.py`).
The AI rates how close the house is and answers a corrected shell — intent in metres (decision
25), never geometry: the house is rebuilt from it by the deterministic shell builder.
Changing the wording or structure = bump SHELL_CHECK_PROMPT_VERSION.
"""

import json
from typing import Any

from app.modules.ai.structured import AIImage, AIMessage, AITask, StructuredRequest
from app.modules.building.enums import RoofType
from app.modules.building.specification import RoofCovering, Shell
from app.modules.plan_import.domain.compare import ShellCheck

SHELL_CHECK_PROMPT_VERSION = "shell-check@4"  # @4: low eaves, dormers
# @3: openings
# @2: faces[].color, plinth
OUTPUT_NAME = "shell_check"
OUTPUT_DESCRIPTION = "How close the 3D house is, what differs, and the corrected shell."


def shell_check_system_prompt() -> str:
    roofs = ", ".join(t.value for t in RoofType)
    coverings = ", ".join(c.value for c in RoofCovering)
    return "\n".join(
        [
            "You compare a house in a picture with BuildAI's 3D model of it and correct the",
            "model's shell so the 3D house looks like the picture.",
            "Image 1 is the picture (the target). Image 2 is BuildAI's house drawn as a sheet",
            "of views: FRONT, REAR, LEFT, RIGHT, TOP (AERIAL) and PERSPECTIVE (front-left).",
            "Compare view by view, the aerial view for the roofs first: the boxes (masses),",
            "their storeys, sizes and positions, each box's roof (type, ridge direction,",
            "steepness), cross gables, roof bands, chimneys, the garage, skins of each face,",
            "and the window pattern (punched, ribbon, glass_wall, solid).",
            "",
            "The shell (all you may change; sizes in metres, wall axes):",
            "- Frame: front = the entrance/street side; x_m runs along the front from the",
            "  house's left end as seen from the street, y_m back from the frontmost wall.",
            "- volumes [{key, x_m, y_m, width_m, depth_m, storeys, base_storey, garage,",
            f"  roof {{type: {roofs}; pitch_deg; ridge: along_street|across_street;",
            f"  high_side; overhang_m; eaves_m; covering: {coverings}}}}}]: one box per mass;",
            "  eaves_m: null = the roof starts above the top storey's windows; 0.3-1.0 when it",
            "  comes down to about the ground storey's ceiling and the upper windows are in",
            "  dormers or gables (that storey still counts in storeys);",
            "  boxes on one storey touch but never overlap; a shallow forward bay is a box",
            "  0.6-2 m deep; an upper box that sits back or overhangs has base_storey 1; a",
            "  garage under the upper storey is a garage box with storeys 2.",
            "- bands [{volume, facades, storey, depth_m}]: skirt roofs between the storeys.",
            "- faces [{volume, facades, storeys: all|ground|upper, skin, openings, color}]",
            "  (later win; color = the face's colour as seen, '#rrggbb' - fix every colour that",
            "  differs, e.g. sage-green siding, a beige render;",
            "  skins: white_plaster, graphite_concrete_panels, exposed_concrete,",
            "  light_oak_cladding, timber_cladding (boards or lap siding of any colour), brick,",
            "  dark_metal, stone).",
            "- plinth {height_m, skin, facades}: a stone or brick base course (wainscot).",
            "- gables [{volume, facade, type: gable|shed (a dormer with one gentle slope, only",
            "  with eaves_m), center 0-1 from the facade's left as seen from",
            "  outside, width_m, pitch_deg, skin}]: cross gables and dormers rising from a facade.",
            "- chimneys [{volume, facade, center, skin}]; entrance: the front-door box key.",
            "- openings [{volume, facade, storey, center, width_m, height_m, kind: window|",
            "  glass_door|entrance}]: every window and door where the picture shows it (center",
            "  0-1 along the box's facade from its left as seen from outside); fix count,",
            "  position and size of each so the facades match.",
            "",
            "match: 0-10, how closely image 2 already looks like image 1 (10 = the same house;",
            "judge the masses and roofs most, then materials, then windows).",
            "differences: what differs, most visible first, one short sentence each.",
            "shell: the current shell with every difference the shell can express fixed; keep",
            "what already matches (same keys). Things it cannot express (half-timbering,",
            "trim, landscaping, window mullions) are only listed in differences.",
            "A sloped roof, even a low one, is never flat. Answer with one JSON object only.",
        ]
    )


def build_shell_check_request(
    target: AIImage, ours: AIImage, current: Shell, *, max_tokens: int
) -> StructuredRequest:
    user = (
        "Image 1: the picture. Image 2: BuildAI's house. Its current shell:\n"
        + json.dumps(current.model_dump(mode="json", exclude_defaults=True), ensure_ascii=False)
        + f"\nAnswer with the {OUTPUT_NAME} JSON object."
    )
    return StructuredRequest(
        task=AITask.CHECK_SHELL,
        prompt_version=SHELL_CHECK_PROMPT_VERSION,
        system=shell_check_system_prompt(),
        messages=(AIMessage(role="user", content=user, images=(target, ours)),),
        output_name=OUTPUT_NAME,
        output_description=OUTPUT_DESCRIPTION,
        output_schema=shell_check_output_schema(),
        max_tokens=max_tokens,
    )


def build_shell_check_repair_request(
    target: AIImage,
    ours: AIImage,
    current: Shell,
    *,
    previous_output: str,
    issues: list[str],
    max_tokens: int,
) -> StructuredRequest:
    first = build_shell_check_request(target, ours, current, max_tokens=max_tokens)
    feedback = "\n".join(
        [
            "Your previous answer did not validate:",
            *[f"- {issue}" for issue in issues[:20]],
            "Answer again with one corrected JSON object.",
        ]
    )
    return StructuredRequest(
        task=AITask.CHECK_SHELL,
        prompt_version=SHELL_CHECK_PROMPT_VERSION,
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


def shell_check_output_schema() -> dict[str, Any]:
    return ShellCheck.model_json_schema(mode="validation")
