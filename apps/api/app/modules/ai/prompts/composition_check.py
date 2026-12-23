"""Prompt for comparing the built house with the uploaded picture (N4 step 4, plan-import.md
§6.11). Changing its wording or structure = bump COMPOSITION_CHECK_PROMPT_VERSION."""

import json
from typing import Any

from app.modules.ai.structured import AIImage, AIMessage, AITask, StructuredRequest
from app.modules.building.specification import Composition
from app.modules.plan_import.domain.compare import CompositionCheck

COMPOSITION_CHECK_PROMPT_VERSION = "composition-check@3"  # @3: gables as projections
# @2: roofs per volume
OUTPUT_NAME = "composition_check"
OUTPUT_DESCRIPTION = "The differences seen and the corrected design composition."


def composition_check_system_prompt() -> str:
    return "\n".join(
        [
            "You compare a building in a picture with a 3D model of it that BuildAI built, and"
            " correct the model's design composition so the 3D house looks like the picture.",
            "Image 1 is the picture (the target). Image 2 is BuildAI's 3D house, seen from the"
            " front-left corner (the entrance side is the front).",
            "You only change the composition: main {width_m, depth_m}; upper [{facade, offset_m}]"
            " (> 0 the upper storey sticks out beyond the storey below, < 0 it sits back);"
            " faces [{facades, storeys: all|ground|upper, skin, openings}] (later entries win;"
            " skins: white_plaster, graphite_concrete_panels, exposed_concrete,"
            " light_oak_cladding, timber_cladding, brick, dark_metal, stone; openings:"
            " glass_wall, ribbon, punched, solid); roof_edge {overhang_m, fascia}; roofs"
            " [{volume: main|wing|garage, type: flat|gable|hip|shed, pitch_deg, ridge:"
            " along_street|across_street, covering}] (a garage against the house: flat, gable"
            " or shed); plinth {height_m, skin, facades} (a base band); gable_skin;"
            " projections [{facade, place, width_m, depth_m, storeys, roof, pitch_deg,"
            " covering}] (a stretch of a facade brought forward with its own roof).",
            "Facades are front/rear/left/right as seen from the entrance. Sizes in metres.",
            "Compare the roofs first: every gable the picture shows facing a facade that the"
            " 3D house lacks is a projection on that facade (storeys all, roof gable, its place"
            " and width, depth 0.6-1.0 when nearly flush); add one entry per missing gable.",
            "Keep what already matches. Fix what differs and the composition can express"
            " (materials of each face and storey, which faces are glass, the offsets, the roof"
            " edge, each volume's roof type, slope and ridge direction). Things it cannot"
            " express (furniture, landscaping, camera, lighting, exact"
            " window positions) are only listed in `differences`.",
            "Answer with one JSON object only.",
        ]
    )


def build_composition_check_request(
    target: AIImage, ours: AIImage, current: Composition, *, max_tokens: int
) -> StructuredRequest:
    user = (
        "Image 1: the picture. Image 2: BuildAI's 3D house. Its current composition:\n"
        + json.dumps(current.model_dump(mode="json"), ensure_ascii=False)
        + f"\nAnswer with the {OUTPUT_NAME} JSON object."
    )
    return StructuredRequest(
        task=AITask.CHECK_COMPOSITION,
        prompt_version=COMPOSITION_CHECK_PROMPT_VERSION,
        system=composition_check_system_prompt(),
        messages=(AIMessage(role="user", content=user, images=(target, ours)),),
        output_name=OUTPUT_NAME,
        output_description=OUTPUT_DESCRIPTION,
        output_schema=composition_check_output_schema(),
        max_tokens=max_tokens,
    )


def build_composition_check_repair_request(
    target: AIImage,
    ours: AIImage,
    current: Composition,
    *,
    previous_output: str,
    issues: list[str],
    max_tokens: int,
) -> StructuredRequest:
    first = build_composition_check_request(target, ours, current, max_tokens=max_tokens)
    feedback = "\n".join(
        [
            "Your previous answer did not validate:",
            *[f"- {issue}" for issue in issues[:20]],
            "Answer again with one corrected JSON object.",
        ]
    )
    return StructuredRequest(
        task=AITask.CHECK_COMPOSITION,
        prompt_version=COMPOSITION_CHECK_PROMPT_VERSION,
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


def composition_check_output_schema() -> dict[str, Any]:
    return CompositionCheck.model_json_schema(mode="validation")
