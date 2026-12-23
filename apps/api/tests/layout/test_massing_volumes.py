"""Offset volumes (spec 1.3.0 design.massing, layout/massing.py) and the site record.

On the real AI spec of the user's atelier-house prompt: the upper storey cantilevers over a
facade (projecting outward, its floor slab carried out) and is set back on another, every
result valid and rules-clean; a request that would cut through a room is refused with the
reason, never built broken."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.modules.building.design import SiteRecord
from app.modules.building.elements import Room, Slab, Wall
from app.modules.building.enums import SlabKind, WallKind
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import validate_model
from app.modules.generation.fallback import relaxations
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.layout.engine import LayoutError, LayoutResult, generate_layout
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
SPEC = Path(__file__).resolve().parents[1] / "generation" / "ai-spec-atelier-v6.json"
PROFILE = rules_profile(DATA, "generic-residential@1")


def _layout(change: dict[str, Any]) -> LayoutResult:
    raw = json.loads(SPEC.read_text("utf-8"))
    raw["design"].update(change.get("design", {}))
    if "site" in change:
        raw["site"] = {**raw["site"], **change["site"]}
    spec = BuildingSpecification.model_validate(raw)
    for candidate in [spec, *(r.spec for r in relaxations(spec))]:
        try:
            return generate_layout(
                candidate,
                PROFILE,
                id_namespace=uuid.UUID(int=5),
                seed=1,
                material_ids=material_ids(DATA),
                # The massing steps on the eased straight-stair plan they were written for; with
                # layout@1.17.0 the spec lays out as given (half-turn core, 7.4 m wide), where a
                # 2 m set-back would leave a bedroom short of glazing (refused and reported).
                config=DEFAULT_CONFIG.model_copy(update={"half_turn_core": False}),
            )
        except LayoutError:
            continue
    raise AssertionError("no layout")


def _extent(
    result: LayoutResult, level: int, kind: WallKind = WallKind.EXTERIOR
) -> tuple[float, ...]:
    m = result.model
    walls = [
        e
        for e in m.elements
        if isinstance(e, Wall)
        and e.level_id == m.levels[level].id
        and e.properties.wall_kind == kind
    ]
    xs = [p for w in walls for p in (w.position.x,)]
    ys = [w.position.y for w in walls]
    return min(xs), min(ys), max(xs), max(ys)


def _clean(result: LayoutResult) -> None:
    assert [
        i.message
        for i in validate_model(result.model, material_ids=material_ids(DATA))
        if i.severity == "error"
    ] == []
    assert check_model(result.model, PROFILE) == []


@pytest.mark.parametrize("facade", ["front", "rear"])
def test_the_upper_storey_cantilevers(facade: str) -> None:
    result = _layout({"design": {"massing": {"cantilever": {"facade": facade, "depth_m": 1.2}}}})
    _clean(result)
    assert any("cantilevers 1.2 m" in n for n in result.notes)
    g, u = _extent(result, 0), _extent(result, 1)
    if facade == "front":
        assert u[1] == pytest.approx(g[1] - 1.2, abs=1e-3)
    else:
        assert u[3] >= g[3] + 1.2 - 0.2  # the north wall runs from its start corner
    floor = next(
        e
        for e in result.model.elements
        if isinstance(e, Slab) and e.properties.slab_kind == SlabKind.FLOOR
    )
    ground = next(
        e
        for e in result.model.elements
        if isinstance(e, Slab)
        and e.properties.slab_kind == SlabKind.GROUND
        and e.semantic_key == "slab:ground"
    )
    assert floor.dimensions.area > ground.dimensions.area + 5  # the overhang


def test_two_offset_volumes_shrink_the_oversized_upper_rooms() -> None:
    plain = _layout({})
    result = _layout(
        {
            "design": {
                "massing": {
                    "cantilever": {"facade": "front", "depth_m": 1.2},
                    "upper_setback": {"facade": "right", "depth_m": 2.0},
                }
            }
        }
    )
    _clean(result)
    assert len([n for n in result.notes if "storey" in n]) == 2
    upper = result.model.levels[1].id

    def bedrooms(r: LayoutResult) -> float:
        return sum(
            e.dimensions.area
            for e in r.model.elements
            if isinstance(e, Room) and e.level_id == upper and e.properties.room_type == "bedroom"
        )

    assert bedrooms(result) < bedrooms(plain)


def test_a_setback_through_a_room_is_refused_with_the_reason() -> None:
    result = _layout({"design": {"massing": {"upper_setback": {"facade": "left", "depth_m": 2.0}}}})
    _clean(result)
    skipped = [w for w in result.warnings if w.code == "LAYOUT_MASSING_SKIPPED"]
    assert skipped and "was not built" in skipped[0].message


def test_the_site_record_carries_the_landscape() -> None:
    result = _layout(
        {
            "site": {
                "pond": {"side": "rear", "distance_m": 18},
                "trees": 3,
                "parking": True,
                "facade_uplights": True,
            }
        }
    )
    design = result.model.design
    assert design is not None and isinstance(design.site, SiteRecord)
    assert design.site.pond is not None and design.site.pond.distance_m == 18
    assert design.site.trees == 3 and design.site.parking and design.site.facade_uplights


def test_the_users_prompt_end_to_end_as_the_pipeline_lays_it_out() -> None:
    """The final real AI reading (building-generation@6) of the full prompt: the pipeline's
    easing (footprint 5 % looser for a missed wish) yields both offset volumes. Until
    layout@1.17.0 the left set-back was blocked by the bathroom and went to the right; with up
    to 40 alternative plans (massing_alternatives) it is built on the left, as asked."""
    from app.modules.generation.fallback import widenings

    raw = Path(__file__).resolve().parents[1] / "generation" / "ai-spec-atelier-final.json"
    spec = BuildingSpecification.model_validate(json.loads(raw.read_text("utf-8")))
    wider = next(widenings(spec)).spec
    result = generate_layout(
        wider, PROFILE, id_namespace=uuid.UUID(int=5), seed=1, material_ids=material_ids(DATA)
    )
    _clean(result)
    assert any("cantilevers" in n for n in result.notes)
    assert any("set back 1.5 m on the left" in n for n in result.notes)
    assert not [w for w in result.warnings if w.code == "LAYOUT_MASSING_SKIPPED"]
    design = result.model.design
    assert design is not None and design.site is not None and design.site.pond is not None


def test_a_plan_is_chosen_on_which_the_requested_volumes_can_be_built() -> None:
    """Regression (2026-12-12): a real AI reading (building-generation@7) of the atelier prompt
    asked for a 0.8 m front cantilever and a 1.5 m upper set-back. The first-ranked plan had a
    narrow bedroom at each end, so the set-back was refused on both sides; another valid plan
    allows it (layout@1.17.0, `massing_alternatives`)."""
    raw = json.loads((Path(__file__).parent / "ai-spec-atelier-volumes.json").read_text("utf-8"))
    spec = BuildingSpecification.model_validate(raw)

    def run(alternatives: int) -> LayoutResult:
        return generate_layout(
            spec,
            PROFILE,
            id_namespace=uuid.UUID(int=7),
            seed=1,
            material_ids=material_ids(DATA),
            config=DEFAULT_CONFIG.model_copy(update={"massing_alternatives": alternatives}),
        )

    before, after = run(0), run(DEFAULT_CONFIG.massing_alternatives)
    assert [w for w in before.warnings if w.code == "LAYOUT_MASSING_SKIPPED"]
    assert not [w for w in after.warnings if w.code == "LAYOUT_MASSING_SKIPPED"]
    assert any("cantilevers 0.8 m" in n for n in after.notes)
    assert any("set back 1.5 m on the left" in n for n in after.notes)
    assert sum("different plan was chosen" in n for n in after.notes) == 1
    _clean(after)


def test_the_luna_reading_of_the_atelier_gets_both_volumes() -> None:
    """Regression (2026-12-15): GPT-6 Luna's reading (0.8 m rear cantilever, 1.5 m left
    set-back) needed more than 6 alternative plans for the set-back; with 40 both are built.
    Its 0.8 m balcony is below the profile minimum (refused by the spec checks since), so the
    test uses 1.5 m."""
    raw = json.loads((Path(__file__).parent / "ai-spec-atelier-luna.json").read_text("utf-8"))
    raw["features"]["balconies"][0]["depth_m"] = 1.5
    result = generate_layout(
        BuildingSpecification.model_validate(raw),
        PROFILE,
        id_namespace=uuid.UUID(int=7),
        seed=0,
        material_ids=material_ids(DATA),
    )
    assert not [w for w in result.warnings if w.code == "LAYOUT_MASSING_SKIPPED"]
    _clean(result)
