"""N4 step 4: the AI compares BuildAI's 3D house with the picture and corrects the composition
(ai/plan_reading.check_composition, plan-import.md §6.11). Scripted provider, no paid calls."""

import asyncio

import pytest

from app.modules.ai.plan_reading import PlanReadingError, check_composition
from app.modules.ai.prompts.composition_check import COMPOSITION_CHECK_PROMPT_VERSION
from app.modules.ai.structured import AIImage, AITask
from app.modules.building.specification import Composition, OpeningPattern
from tests.ai.helpers import ScriptedAIProvider

PNG = AIImage(media_type="image/png", data=bytes([0x89]) + b"PNG fake")
CURRENT = Composition.model_validate({"faces": [{"skin": "white_plaster"}]})
CORRECTED = {
    "differences": ["The upper floor is fully glazed toward the front in the picture."],
    "composition": {
        "faces": [
            {"skin": "white_plaster"},
            {"facades": ["front"], "storeys": "upper", "openings": "glass_wall"},
        ],
        "roof_edge": {"overhang_m": 1.2, "fascia": "dark_metal"},
    },
}


def test_the_corrected_composition_comes_back_validated() -> None:
    provider = ScriptedAIProvider(CORRECTED)
    check, _ = asyncio.run(
        check_composition(provider, PNG, PNG, CURRENT, max_tokens=4000, max_repairs=1)
    )
    assert check.composition.faces[1].openings == OpeningPattern.GLASS_WALL
    assert check.differences
    (request,) = provider.requests
    assert request.task == AITask.CHECK_COMPOSITION
    assert request.prompt_version == COMPOSITION_CHECK_PROMPT_VERSION
    assert len(request.messages[0].images) == 2  # the picture and our 3D house
    assert "white_plaster" in request.messages[0].content  # the current composition is sent


def test_an_invalid_answer_gets_one_repair_then_fails() -> None:
    bad = {"differences": [], "composition": {"upper": [{"facade": "front", "offset_m": 9}]}}
    provider = ScriptedAIProvider(bad, CORRECTED)
    check, _ = asyncio.run(
        check_composition(provider, PNG, PNG, CURRENT, max_tokens=4000, max_repairs=1)
    )
    assert check.composition.roof_edge is not None
    with pytest.raises(PlanReadingError):
        asyncio.run(
            check_composition(
                ScriptedAIProvider(bad, bad), PNG, PNG, CURRENT, max_tokens=4000, max_repairs=1
            )
        )
