"""A real AI reading of "Narrow townhouse on a 7 m wide plot, 3 storeys, 140 m², …" (2026-12-11).

It used to fail (LAYOUT_INFEASIBLE: the deepened fallback footprints ignored the plot width). It
now lays out within the plot; it is larger than asked, and the warning says why."""

import json
import uuid
from pathlib import Path

from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout.engine import generate_layout
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
SPEC = BuildingSpecification.model_validate(
    json.loads((Path(__file__).parent / "ai-spec-townhouse-7m.json").read_text("utf-8"))
)


def test_townhouse_on_a_7m_plot_lays_out_and_explains_its_size() -> None:
    result = generate_layout(
        SPEC, PROFILE, id_namespace=uuid.UUID(int=7), seed=1, material_ids=material_ids(DATA)
    )
    model = result.model
    assert errors(validate_model(model, material_ids=material_ids(DATA))) == []
    assert check_model(model, PROFILE) == []
    xs = [
        p.x + e.position.x for e in model.elements if e.type == "slab" for p in e.properties.outline
    ]
    assert max(xs) - min(xs) <= 7.0 + 1e-6
    (gfa,) = [w for w in result.warnings if w.code == "LAYOUT_GFA_DEVIATION"]
    assert "on a plot 7.0 m wide" in gfa.message


def _layout(**config: object):  # type: ignore[no-untyped-def]
    from app.modules.layout.config import DEFAULT_CONFIG

    return generate_layout(
        SPEC,
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=1,
        material_ids=material_ids(DATA),
        config=DEFAULT_CONFIG.model_copy(update=config),
    )


def test_a_stacked_half_turn_core_brings_the_townhouse_close_to_its_size() -> None:
    """layout@1.17.0 (§16.20): 163 m² with half-turn stairs, against 189 m² with straight
    flights, and the kitchen keeps the street facade the user asked for."""
    from app.modules.building.elements import Stair
    from app.modules.building.enums import StairType

    on, off = _layout(), _layout(half_turn_core=False)
    stairs = [e for e in on.model.elements if isinstance(e, Stair)]
    assert len(stairs) == 2 and all(s.properties.stair_type == StairType.HALF_TURN for s in stairs)
    assert all(
        s.properties.stair_type == StairType.STRAIGHT
        for s in off.model.elements
        if isinstance(s, Stair)
    )
    gfa = {name: r.metrics.gross_floor_area_m2 for name, r in (("on", on), ("off", off))}
    assert gfa["on"] < 170 < gfa["off"]
    assert not [w for w in on.warnings if w.code == "ROOM_FACADE_UNMET"]
    issues = validate_model(on.model, material_ids=material_ids(DATA))
    assert [i for i in issues if i.severity == "error"] == []
    assert not [i for i in issues if i.code in ("ROOM_UNREACHABLE", "ROOM_NOT_ON_SLAB")]


def test_an_odd_number_of_risers_still_arrives_at_the_corridor() -> None:
    """Regression (2026-12-15, a GPT-6 Luna reading of the townhouse prompt): 2.8 m storeys
    need 15 risers; split 8 + 7, the second flight arrived one tread short, inside the top
    floor's stair void (LAYOUT_INVALID: STAIR_ACCESS_INVALID). Half turns now take an even
    number of risers (16 x 175 mm)."""
    from app.modules.building.elements import Stair

    raw = SPEC.model_dump(mode="json")
    raw["targets"]["floor_to_floor_height_m"] = 2.8
    result = generate_layout(
        BuildingSpecification.model_validate(raw),
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=1,
        material_ids=material_ids(DATA),
    )
    stairs = [e for e in result.model.elements if isinstance(e, Stair)]
    assert stairs and all(s.properties.risers % 2 == 0 for s in stairs)
    issues = validate_model(result.model, material_ids=material_ids(DATA))
    assert [i for i in issues if i.severity == "error"] == []
    assert check_model(result.model, PROFILE) == []
