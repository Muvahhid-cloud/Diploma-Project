"""Facts measured on built models (evals/fidelity_facts.py, roadmap S6).

Every reference shell (data/fixtures/shells) is laid out and measured; the expected facts are
read from the shell specs, never from the measurement itself."""

import json
import uuid
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.modules.building.migrations import load_model_json
from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification, FacadeFinish
from app.modules.layout.config import LayoutConfig
from app.modules.layout.engine import generate_layout
from app.shared.data_files import material_ids, rules_profile
from evals.fidelity_facts import HouseFacts, measure_house

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SHELLS = sorted((DATA / "fixtures/shells").glob("*.spec.json"))
NS = uuid.UUID(int=7)


@cache
def _facts(name: str) -> HouseFacts:
    path = next(p for p in SHELLS if p.name.startswith(name))
    raw: dict[str, Any] = json.loads(path.read_text("utf-8"))
    spec = BuildingSpecification.model_validate(raw)
    model = generate_layout(spec, PROFILE, id_namespace=NS, material_ids=MATERIALS).model
    return measure_house(model)


def _generated_house() -> BuildingModel:
    return load_model_json((DATA / "fixtures/generated-house.model.json").read_text("utf-8"))


def test_gable_house_with_bands_and_stone_ground_floor() -> None:
    f = _facts("01")
    assert f.storeys == 2
    assert f.footprint_shape == "rectangular"
    # 11 x 8.5 m on wall axes; the ground slab reaches the outer faces (0.3 m walls).
    assert f.width_m == pytest.approx(11.3, abs=0.01)
    assert f.depth_m == pytest.approx(8.8, abs=0.01)
    assert f.main_roof == "gable"
    assert f.roof_volumes == 1
    assert f.roof_bands == ["front", "left", "right"]
    main = next(r for r in f.roofs if not r.band)
    assert main.ridge == "along_street"
    assert main.pitch_deg == pytest.approx(35)
    assert [r.band for r in f.roofs] == [False, True, True, True]  # bands sort last
    stone = LayoutConfig().facade_zone_finishes[FacadeFinish.STONE]
    assert stone in f.skins_by_storey["0"]["front"]
    assert stone not in f.skins_by_storey["1"]["front"]
    assert all(v == pytest.approx(0) for v in f.offsets.values())


def test_hipped_house_with_garage() -> None:
    f = _facts("02")
    assert f.garage
    assert f.garage_doors == 1
    assert f.garage_door_facades == ["front"]
    assert not f.garage_under_upper  # the garage is a one-storey volume beside the house
    assert f.main_roof == "hip"
    assert f.roof_types == ["hip"]
    assert f.roof_volumes == 2
    assert any(r.gable_end for r in f.roofs)
    # measure_footprint leaves the garage out: the house itself is a rectangle.
    assert f.footprint_shape == "rectangular"
    assert f.width_m == pytest.approx(18.3, abs=0.01)
    assert f.offsets["right"] == pytest.approx(-6.0, abs=0.01)


def test_l_shaped_wings() -> None:
    f = _facts("03")
    assert f.footprint_shape == "l_shape"
    assert f.roof_volumes == 2
    assert sorted(r.ridge or "" for r in f.roofs) == ["across_street", "along_street"]


def test_upper_setback_and_glass_wall() -> None:
    f = _facts("04")
    assert f.offsets["right"] == pytest.approx(-5.0, abs=0.01)
    assert f.offsets["front"] == pytest.approx(0.0, abs=0.01)
    assert 0 in f.floor_glass
    assert f.main_roof == "flat"
    assert f.storey_areas_m2[1] < f.storey_areas_m2[0]
    assert f.glazing_ratio["rear"] > f.glazing_ratio["front"]
    timber = LayoutConfig().facade_zone_finishes[FacadeFinish.TIMBER_CLADDING]
    assert all(f.skins_by_storey["1"][side] == [timber] for side in f.skins_by_storey["1"])


def test_cantilever_with_ribbon_windows() -> None:
    f = _facts("05")
    assert f.offsets["front"] == pytest.approx(2.0, abs=0.01)
    assert f.offsets["rear"] == pytest.approx(0.0, abs=0.01)
    # The ground volume lies entirely under the upper storey: it carries no roof of its own.
    assert f.main_roof == "shed"
    assert f.roof_volumes == 1
    assert f.ribbon_windows > 0
    assert f.storey_areas_m2[1] > f.storey_areas_m2[0]


def test_bungalow_with_lean_to() -> None:
    f = _facts("06")
    assert f.storeys == 1
    assert f.offsets == {}
    assert f.roof_volumes == 2
    assert f.roof_types == ["gable", "shed"]
    assert f.main_roof == "gable"
    assert len(f.storey_areas_m2) == 1


def test_generated_house_fixture() -> None:
    f = measure_house(_generated_house())
    assert f.storeys == 2
    assert f.garage
    assert f.garage_door_facades == ["front"]
    assert f.entrance_facades == ["front"]
    assert f.balconies == 1
    assert sum(f.windows.values()) == sum(
        n for by in f.windows_by_storey.values() for n in by.values()
    )


@pytest.mark.parametrize("name", ["01", "02", "03", "04", "05", "06"])
def test_every_shell_has_a_front_entrance_and_windows(name: str) -> None:
    f = _facts(name)
    assert f.entrance_facades == ["front"]
    assert set(f.windows) == {"front", "rear", "left", "right"}
    assert all(0 < r < 1 for r in f.glazing_ratio.values())
    assert len(f.storey_areas_m2) == f.storeys


def test_to_dict_is_json_and_rounded() -> None:
    for facts in [_facts("01"), _facts("05"), measure_house(_generated_house())]:
        doc = facts.to_dict()
        again = json.loads(json.dumps(doc))
        assert again == doc
        assert set(doc) == set(HouseFacts.__dataclass_fields__)
        assert all(round(a, 2) == a for a in doc["storey_areas_m2"])
        assert all(round(r["plan_area_m2"], 2) == r["plan_area_m2"] for r in doc["roofs"])
