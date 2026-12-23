"""Spec 1.3.0 requests built by the engine: shed roof, facade zones, frame finish, room
glazing and own entrances (layout/treatments.py, layout/build.py).

Regression (2026-12-11) on a real AI reading (building-generation@6) of the user's
"modern minimalist two-story house with a ground-floor atelier" prompt."""

import json
import uuid
from pathlib import Path

from app.modules.building.elements import Door, Roof, Wall, Window
from app.modules.building.enums import DoorKind, RoofType, WallKind
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import validate_model
from app.modules.generation.fallback import relaxations
from app.modules.layout.engine import LayoutError, LayoutResult, generate_layout
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
SPEC = Path(__file__).resolve().parents[1] / "generation" / "ai-spec-atelier-v6.json"
PROFILE = rules_profile(DATA, "generic-residential@1")


def _spec() -> BuildingSpecification:
    return BuildingSpecification.model_validate(json.loads(SPEC.read_text("utf-8")))


def _layout() -> LayoutResult:
    """As the generation pipeline does it for an AI spec: the spec, else its first easing."""
    spec = _spec()
    for candidate in [spec, *(r.spec for r in relaxations(spec))]:
        try:
            return generate_layout(
                candidate,
                PROFILE,
                id_namespace=uuid.UUID(int=5),
                seed=1,
                material_ids=material_ids(DATA),
            )
        except LayoutError:
            continue
    raise AssertionError("no layout")


def test_the_ai_spec_reads_the_prompt() -> None:
    spec = _spec()
    assert spec.style.roof.type == RoofType.SHED and spec.style.roof.overhang_m == 0.2
    assert spec.design.frame_finish == "black"
    assert [z.finish for z in spec.design.facade_finishes][:2] == [
        "white_plaster",
        "graphite_concrete_panels",
    ]
    atelier = next(r for r in spec.rooms if r.key == "atelier")
    assert atelier.own_entrance and atelier.glazing == "shopfront" and atelier.faces == "front"


def test_everything_requested_is_built_valid_and_rules_clean() -> None:
    result = _layout()
    model = result.model
    assert [
        i.message
        for i in validate_model(model, material_ids=material_ids(DATA))
        if i.severity == "error"
    ] == []
    assert check_model(model, PROFILE) == []
    assert [w.code for w in result.warnings if w.code == "LAYOUT_TREATMENT_SKIPPED"] == []
    (roof,) = [e for e in model.elements if isinstance(e, Roof)]
    assert roof.properties.roof_type == RoofType.SHED
    assert roof.properties.high_side == "N"  # rising toward the pond (rear, emphasised windows)
    assert roof.dimensions.overhang == 0.2
    entrances = [
        e
        for e in model.elements
        if isinstance(e, Door) and e.properties.door_kind == DoorKind.ENTRANCE
    ]
    assert len(entrances) == 2  # the house and the atelier
    windows = [e for e in model.elements if isinstance(e, Window)]
    assert any("shopfront" in w.semantic_key and w.position.z == 0 for w in windows)
    ribbons = [w for w in windows if "ribbon" in w.semantic_key]
    assert len(ribbons) >= 2 and len({(w.position.z, w.dimensions.height) for w in ribbons}) == 1
    assert {w.properties.frame_material_id for w in windows} == {"window_frame_black"}
    finishes = {
        e.properties.finish_right_id
        for e in model.elements
        if isinstance(e, Wall) and e.properties.wall_kind == WallKind.EXTERIOR
    }
    assert {"exterior_wall", "concrete_panel_graphite", "cladding_oak_light"} <= finishes


def test_specs_without_the_new_requests_are_untouched() -> None:
    spec = _spec()
    plain = spec.model_copy(
        update={
            "rooms": [
                r.model_copy(update={"glazing": None, "own_entrance": False}) for r in spec.rooms
            ],
            "design": spec.design.model_copy(update={"frame_finish": None, "facade_finishes": []}),
        }
    )
    for candidate in [plain, *(r.spec for r in relaxations(plain))]:
        try:
            result = generate_layout(candidate, PROFILE, id_namespace=uuid.UUID(int=5), seed=1)
        except LayoutError:
            continue
        assert not any("glazing" in n or "entrance from outside" in n for n in result.notes)
        return
    raise AssertionError("no layout")


COTTAGE = Path(__file__).parent / "ai-spec-cottage-80.json"


def test_porch_fireplace_and_roof_covering_on_a_cottage() -> None:
    """A real AI reading of "small one-storey cottage … fireplace, a covered porch at the
    front, gable roof" with the 1.3.0 fields set as the @6 prompt asks for them."""
    from app.modules.building.elements import Chimney, Column

    raw = json.loads(COTTAGE.read_text("utf-8"))
    raw["features"]["porch"] = {"depth_m": 2.0}
    raw["style"]["roof"]["covering"] = "tiles_terracotta"
    for r in raw["rooms"]:
        if r["type"] in ("living", "open_kitchen_living"):
            r["fireplace"] = True
    spec = BuildingSpecification.model_validate(raw)
    result = generate_layout(
        spec, PROFILE, id_namespace=uuid.UUID(int=7), seed=1, material_ids=material_ids(DATA)
    )
    model = result.model
    assert [
        i.message
        for i in validate_model(model, material_ids=material_ids(DATA))
        if i.severity == "error"
    ] == []
    assert check_model(model, PROFILE) == []
    assert [w for w in result.warnings if w.code == "LAYOUT_TREATMENT_SKIPPED"] == []
    posts = [e for e in model.elements if isinstance(e, Column)]
    assert len(posts) == 2
    porch_roof = next(
        e for e in model.elements if isinstance(e, Roof) and e.semantic_key == "roof:porch"
    )
    assert all(any(r.target_id == porch_roof.id for r in p.relationships) for p in posts)
    (chimney,) = [e for e in model.elements if isinstance(e, Chimney)]
    main = next(e for e in model.elements if isinstance(e, Roof) and e.semantic_key == "roof:main")
    assert main.material_id == "roof_terracotta"
    assert chimney.dimensions.height > main.position.z + 1.0  # above the ridge region
