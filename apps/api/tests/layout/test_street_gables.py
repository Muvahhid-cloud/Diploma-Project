"""A garage with its gable to the street beside a taller house (3d-engine.md §16.27 6e)."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.modules.building.elements import Roof, Window
from app.modules.building.specification import BuildingSpecification, Shell
from app.modules.building.validation import errors, validate_model
from app.modules.layout.engine import generate_layout
from app.modules.layout.street_gables import with_street_gables
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")


def _shell(storeys: int = 2, ridge: str = "across_street", **more: Any) -> dict[str, Any]:
    return {
        "volumes": [
            {"key": "main", "x_m": 0, "y_m": 0, "width_m": 11, "depth_m": 9, "storeys": storeys,
             "roof": {"type": "gable", "ridge": "along_street", "pitch_deg": 35}},
            {"key": "garage", "x_m": 11, "y_m": 1, "width_m": 5, "depth_m": 7, "garage": True,
             "roof": {"type": "gable", "ridge": ridge, "pitch_deg": 40}},
        ],
        **more,
    }  # fmt: skip


def _gables(shell: Shell) -> list[tuple[str, str]]:
    return [(g.volume, g.facade.value) for g in shell.gables]


def test_the_ridge_runs_to_the_house_and_the_front_gets_the_gable() -> None:
    raw = Shell.model_validate(_shell())
    turned = with_street_gables(raw)
    assert turned.volumes[1].roof.ridge == "along_street"
    assert _gables(turned) == [("garage", "front")]
    assert with_street_gables(turned) == turned  # settled: nothing changes twice


@pytest.mark.parametrize("raw", [_shell(storeys=1), _shell(ridge="along_street")])
def test_other_garages_keep_their_roof(raw: dict[str, Any]) -> None:
    shell = Shell.model_validate(raw)
    assert with_street_gables(shell) is shell


def test_a_gable_the_reading_has_is_kept() -> None:
    own = {"volume": "garage", "facade": "front", "width_m": 3, "pitch_deg": 45}
    turned = with_street_gables(Shell.model_validate(_shell(gables=[own])))
    assert [g.width_m for g in turned.gables] == [3]


def test_the_built_garage_shows_a_gable_of_its_roofs_slope() -> None:
    path = DATA / "fixtures/shells/02-house-and-garage.spec.json"
    raw = json.loads(path.read_text("utf-8")) | {"shell": _shell()}
    spec = BuildingSpecification.model_validate(raw)
    result = generate_layout(
        spec, PROFILE, id_namespace=uuid.UUID(int=3), material_ids=material_ids(DATA)
    )
    assert errors(validate_model(result.model)) == []
    roofs = {e.semantic_key: e for e in result.model.elements if isinstance(e, Roof)}
    front, garage = roofs["roof:gable:garage:south"], roofs["roof:shell:garage"]
    assert (garage.properties.ridge_axis, front.properties.ridge_axis) == ("x", "y")
    assert front.properties.pitch_deg == garage.properties.pitch_deg == 40
    assert not any("keeps its ridge" in w.message for w in result.warnings)


def test_a_window_marked_beside_the_peak_goes_under_it() -> None:
    def build(center: float) -> list[Window]:
        shown = {"volume": "garage", "facade": "front", "center": center, "width_m": 0.6,
                 "height_m": 0.9, "sill_m": 3.3}  # fmt: skip
        path = DATA / "fixtures/shells/02-house-and-garage.spec.json"
        raw = json.loads(path.read_text("utf-8")) | {"shell": _shell(openings=[shown])}
        spec = BuildingSpecification.model_validate(raw)
        model = generate_layout(spec, PROFILE, id_namespace=uuid.UUID(int=3)).model
        assert errors(validate_model(model)) == []
        return [e for e in model.elements if isinstance(e, Window) and e.properties.gable_end]

    near, middle = build(0.41), build(0.5)
    assert len(near) == len(middle) == 1
    assert near[0].position.x == pytest.approx(middle[0].position.x, abs=0.05)


def test_a_front_gable_keeps_its_eaves_inside_the_corner_of_the_house() -> None:
    wide = {"volume": "main", "facade": "front", "center": 0.8, "width_m": 6}
    path = DATA / "fixtures/shells/02-house-and-garage.spec.json"
    raw = json.loads(path.read_text("utf-8")) | {"shell": _shell(gables=[wide])}
    raw["shell"]["volumes"][0]["roof"]["overhang_m"] = 0.6
    spec = BuildingSpecification.model_validate(raw)
    model = generate_layout(spec, PROFILE, id_namespace=uuid.UUID(int=3)).model
    assert errors(validate_model(model)) == []
    roof = next(e for e in model.elements if e.semantic_key == "roof:gable:main:south")
    assert isinstance(roof, Roof)
    right = roof.position.x + max(p.x for p in roof.properties.outline)
    assert 10 < right < 11.15  # the outer face of the side wall
