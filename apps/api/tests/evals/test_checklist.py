"""Picture checklists and the fidelity score (S6, evals/checklist.py)."""

import json
from pathlib import Path
from typing import Any

import pytest

from evals.checklist import WEIGHTS, Checklist, Expect, score

PICTURES = Path(__file__).resolve().parents[2] / "evals" / "pictures"


def _facts(**over: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "storeys": 2,
        "footprint_shape": "rectangular",
        "width_m": 11.3,
        "depth_m": 8.8,
        "storey_areas_m2": [99.4, 99.4],
        "offsets": {"front": 0.0, "rear": 0.0, "left": 0.0, "right": -5.0},
        "roofs": [
            {
                "type": "gable",
                "pitch_deg": 35.0,
                "ridge": "along_street",
                "level": 1,
                "plan_area_m2": 120.0,
                "overhang_m": 0.5,
                "band": False,
                "gable_end": False,
                "key": "roof:shell:main",
            },
            {
                "type": "shed",
                "pitch_deg": 20.0,
                "ridge": "along_street",
                "level": 0,
                "plan_area_m2": 9.0,
                "overhang_m": 0.0,
                "band": True,
                "gable_end": False,
                "key": "roof:band:main:L0:south",
            },
        ],
        "main_roof": "gable",
        "roof_types": ["gable"],
        "roof_volumes": 1,
        "roof_bands": ["front"],
        "garage": False,
        "garage_doors": 0,
        "garage_door_facades": [],
        "garage_under_upper": False,
        "entrance_facades": ["front"],
        "porch": False,
        "balconies": 0,
        "covered_balconies": 0,
        "chimney": False,
        "plinth": False,
        "skins": {"front": ["exterior_wall", "stone"], "rear": ["exterior_wall"]},
        "skins_by_storey": {"0": {"front": ["stone"]}, "1": {"front": ["exterior_wall"]}},
        "windows": {"front": 6, "rear": 4},
        "windows_by_storey": {"0": {"front": 3}, "1": {"front": 3}},
        "floor_glass": [0],
        "ribbon_windows": 0,
        "glazing_ratio": {"front": 0.2},
    }
    facts.update(over)
    return facts


def test_a_house_that_matches_every_item_scores_100() -> None:
    expect = Expect(
        storeys=2,
        main_roof=["gable"],
        main_ridge="along_street",
        roof_bands=["front"],
        garage=False,
        offsets={"right": "setback", "front": "flush"},
        skins=[{"facade": "front", "storey": 0, "any_of": ["stone"]}],
        floor_glass=[0],
        windows_min={"front": 4},
        width_m={"value": 11.0},
    )
    result = score(_facts(), True, expect)
    assert result.score == 100.0
    assert result.missed == []


def test_misses_cost_their_weight_and_say_what_was_measured() -> None:
    expect = Expect(storeys=2, main_roof=["hip"], roof_bands=["front", "rear"])
    result = score(_facts(), True, expect)
    total = (
        WEIGHTS["importable"]
        + WEIGHTS["storeys"]
        + WEIGHTS["main_roof"]
        + 2 * WEIGHTS["roof_bands"]
    )
    assert result.total == total
    assert result.earned == total - WEIGHTS["main_roof"] - WEIGHTS["roof_bands"]
    missed = {m.id: m for m in result.missed}
    assert set(missed) == {"main_roof", "roof_band:rear"}
    assert missed["main_roof"].measured == "gable"


def test_nothing_built_misses_every_listed_item() -> None:
    result = score(None, False, Expect(storeys=2, garage=True))
    assert result.score == 0.0
    assert {m.id for m in result.missed} == {"importable", "storeys", "garage"}


def test_unlisted_items_are_not_scored() -> None:
    result = score(_facts(), True, Expect())
    assert [i.id for i in result.items] == ["importable"]


def test_size_tolerance_is_relative() -> None:
    near = score(_facts(width_m=12.5), True, Expect(width_m={"value": 11.0}))
    far = score(_facts(width_m=13.5), True, Expect(width_m={"value": 11.0}))
    assert near.score == 100.0 and far.score < 100.0


@pytest.mark.parametrize(
    "path",
    sorted(p for p in PICTURES.glob("*.json") if not p.name.endswith(".trace.json")),
    ids=lambda p: p.stem,
)
def test_every_checklist_in_the_set_is_valid(path: Path) -> None:
    Checklist.model_validate(json.loads(path.read_text("utf-8")))
