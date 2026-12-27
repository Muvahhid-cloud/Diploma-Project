"""Shell-first building (spec 1.6.0 `shell`, S1, docs/3d-engine.md §16.27).

The shell's volumes become storey outlines, exterior walls, slabs and one roof per volume;
roof bands hang on the walls; the inside here is one open room per storey with a stair (the
rooms have their own tests: test_interior.py).
Every reference shell (data/fixtures/shells) builds a valid, reachable, rules-clean model with
nothing skipped; a shell that cannot be built is refused with the reason."""

import json
import math
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import Door, Roof, Room, Stair, Wall, Window
from app.modules.building.enums import DoorKind, RelationshipKind, RoofType, RoomType, WallKind
from app.modules.building.geometry import gable_end, roof_underside, to_absolute
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.operations import MoveOpening, OperationRejected
from app.modules.building.operations.apply import apply_operation
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import errors, validate_model
from app.modules.layout import shell
from app.modules.layout.engine import LayoutError, LayoutResult, generate_layout
from app.modules.rules.model_checks import check_model
from app.modules.rules.spec_checks import check_spec
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SHELLS = sorted((DATA / "fixtures/shells").glob("*.spec.json"))
NS = uuid.UUID(int=7)


@pytest.fixture(scope="module", autouse=True)
def open_floors() -> Iterator[None]:
    """These tests are about the outside: built without planning the rooms."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(shell, "_with_rooms", shell._assemble)
        yield


def _raw(name: str) -> dict[str, Any]:
    path = next(p for p in SHELLS if p.name.startswith(name))
    raw: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return raw


def _build(raw: dict[str, Any]) -> LayoutResult:
    spec = BuildingSpecification.model_validate(raw)
    return generate_layout(spec, PROFILE, id_namespace=NS, material_ids=MATERIALS)


def _by_key(model: BuildingModel, key: str) -> Any:
    return next(el for el in model.elements if el.semantic_key == key)


def _roofs(model: BuildingModel) -> list[Roof]:
    return [el for el in model.elements if isinstance(el, Roof)]


def _outline(roof: Roof) -> ShapelyPolygon:
    return ShapelyPolygon(to_absolute(roof.properties.outline, roof.position, roof.rotation))


def _supports(model: BuildingModel, target: Any) -> list[Wall]:
    return [
        w
        for w in model.elements
        if isinstance(w, Wall)
        and any(
            r.kind == RelationshipKind.SUPPORTS and r.target_id == target.id
            for r in w.relationships
        )
    ]


@pytest.mark.parametrize("path", SHELLS, ids=[p.name.split(".")[0] for p in SHELLS])
def test_reference_shells_build_valid_reachable_clean_models(path: Path) -> None:
    raw = json.loads(path.read_text("utf-8"))
    spec = BuildingSpecification.model_validate(raw)
    assert [
        i for i in check_spec(spec, PROFILE, floor_structure_m=0.3) if i.severity == "error"
    ] == []
    result = _build(raw)
    issues = validate_model(result.model, material_ids=MATERIALS)
    assert errors(issues) == []
    assert [i.code for i in issues if i.code in ("ROOM_UNREACHABLE", "NO_ENTRANCE")] == []
    assert check_model(result.model, PROFILE) == []
    # Every reference shell is built exactly as asked: nothing skipped or changed.
    assert result.warnings == []
    assert result.notes[0].startswith("Built shell-first (shell@7)")
    assert len(result.model.levels) == spec.targets.storeys


@pytest.mark.parametrize("path", SHELLS, ids=[p.name.split(".")[0] for p in SHELLS])
def test_shells_are_deterministic(path: Path) -> None:
    raw = json.loads(path.read_text("utf-8"))
    a, b = _build(raw), _build(raw)
    assert a.model.model_dump_json() == b.model.model_dump_json()
    other = generate_layout(
        BuildingSpecification.model_validate(raw),
        PROFILE,
        id_namespace=uuid.UUID(int=8),
        material_ids=MATERIALS,
    )
    assert {e.semantic_key for e in other.model.elements} == {
        e.semantic_key for e in a.model.elements
    }
    assert {e.id for e in other.model.elements}.isdisjoint({e.id for e in a.model.elements})


@pytest.mark.parametrize("path", SHELLS, ids=[p.name.split(".")[0] for p in SHELLS])
def test_every_exterior_wall_carries_one_slab_or_roof(path: Path) -> None:
    model = _build(json.loads(path.read_text("utf-8"))).model
    for w in model.elements:
        if not isinstance(w, Wall) or w.properties.wall_kind != WallKind.EXTERIOR:
            continue
        carried = [r for r in w.relationships if r.kind == RelationshipKind.SUPPORTS]
        assert len(carried) == 1, w.semantic_key
    # Every roof but a band bears on walls (a porch roof on its posts); bands hang on walls.
    posts = {
        r.target_id
        for c in model.elements
        if c.type == "column"
        for r in c.relationships
        if r.kind == RelationshipKind.SUPPORTS
    }
    for roof in _roofs(model):
        borne = bool(_supports(model, roof)) or roof.id in posts
        assert borne == (roof.properties.role is None), roof.semantic_key


def test_volumes_become_storey_outlines_of_their_size() -> None:
    model = _build(_raw("02")).model
    ground = _by_key(model, "slab:ground")
    outline = ShapelyPolygon(
        to_absolute(ground.properties.outline, ground.position, ground.rotation)
    )
    half = 0.15  # exterior wall faces
    # main 12 x 9 m and the garage 6 x 7 m beside it, at the outer wall faces
    assert outline.area == pytest.approx(
        (12 + 6 + 2 * half) * (7 + 2 * half) + (12 + 2 * half) * 2, abs=0.05
    )
    upper = _by_key(model, "slab:L1")
    upper_shape = ShapelyPolygon(
        to_absolute(upper.properties.outline, upper.position, upper.rotation)
    )
    assert upper_shape.bounds == pytest.approx((-half, -half, 12 + half, 9 + half))


def test_a_hipped_garage_against_the_house_keeps_its_hips_with_a_gable_end() -> None:
    result = _build(_raw("02"))
    garage = _by_key(result.model, "roof:shell:garage")
    assert garage.properties.roof_type == RoofType.HIP
    assert garage.properties.gable_end == "W"  # the house is west of the garage
    assert garage.properties.ridge_axis == "x"  # the ridge runs to the house wall
    # No overhang against the house: the roof meets the wall's axis there.
    assert _outline(garage).bounds[0] == pytest.approx(12.0)
    main = _by_key(result.model, "roof:shell:main")
    assert main.properties.roof_type == RoofType.HIP and main.properties.gable_end is None


def test_the_garage_has_its_door_on_the_street_and_a_door_into_the_house() -> None:
    model = _build(_raw("02")).model
    doors = [el for el in model.elements if isinstance(el, Door)]
    kinds = sorted(d.properties.door_kind for d in doors)
    assert kinds == sorted([DoorKind.ENTRANCE, DoorKind.GARAGE, DoorKind.INTERIOR])
    garage_door = next(d for d in doors if d.properties.door_kind == DoorKind.GARAGE)
    host = next(
        w
        for w in model.elements
        if isinstance(w, Wall)
        and any(r.target_id == w.id for r in garage_door.relationships if r.kind == "hosted_by")
    )
    assert host.semantic_key.startswith("wall:shell:L0:garage:south")
    rooms = {r.semantic_key: r for r in model.elements if isinstance(r, Room)}
    assert rooms["room:shell:garage"].properties.room_type == RoomType.GARAGE
    inner = next(d for d in doors if d.properties.door_kind == DoorKind.INTERIOR)
    joined = {r.target_id for r in inner.relationships if r.kind == "connects"}
    assert joined == {rooms["room:shell:garage"].id, rooms["room:shell:L0"].id}


def test_a_wing_roof_runs_into_the_main_roof_at_a_join() -> None:
    model = _build(_raw("03")).model
    wing = _by_key(model, "roof:shell:wing")
    main = _by_key(model, "roof:shell:main")
    assert wing.properties.ridge_axis == "y" and main.properties.ridge_axis == "x"
    # The wing's south side is a join: it runs past the main's north wall (y = 8) into the
    # main roof, and stays under it.
    _, south, _, _ = _outline(wing).bounds
    assert south < 8.0 - 0.5
    assert (
        _outline(main)
        .buffer(0.01)
        .contains(_outline(wing).intersection(_outline(main).buffer(0.01)))
    )


def test_a_set_back_upper_storey_leaves_a_roof_over_the_strip_below() -> None:
    model = _build(_raw("04")).model
    lower = _by_key(model, "roof:shell:ground")
    x0, _, x1, _ = _outline(lower).bounds
    # The ground box is 14 m wide, the upper one 9 m: the lower roof covers 9..14 only and
    # meets the upper storey's wall at its axis (x = 9).
    assert (x0, x1) == pytest.approx((9.0, 14.15))
    assert lower.properties.parapet_height > 0
    upper = _by_key(model, "roof:shell:upper")
    assert upper.dimensions.overhang == pytest.approx(0.6)
    assert upper.properties.parapet_height == 0


def test_a_cantilevered_storey_stands_on_its_slab_beyond_the_storey_below() -> None:
    model = _build(_raw("05")).model
    ground = _by_key(model, "slab:ground")
    upper = _by_key(model, "slab:L1")
    g = ShapelyPolygon(to_absolute(ground.properties.outline, ground.position, ground.rotation))
    u = ShapelyPolygon(to_absolute(upper.properties.outline, upper.position, upper.rotation))
    assert u.bounds[1] == pytest.approx(g.bounds[1] - 2.0)  # 2 m over the street side
    roof = _by_key(model, "roof:shell:upper")
    assert roof.properties.roof_type == RoofType.SHED and roof.properties.high_side == "S"


def test_roof_bands_hang_on_the_walls_where_the_storey_above_continues() -> None:
    result = _build(_raw("01"))
    bands = [r for r in _roofs(result.model) if r.properties.role == "band"]
    assert {b.semantic_key for b in bands} == {
        "roof:band:main:L0:south",
        "roof:band:main:L0:east",
        "roof:band:main:L0:west",
    }
    level_height = result.model.levels[0].height
    for band in bands:
        assert band.properties.roof_type == RoofType.SHED
        # Its high edge just above the next floor, rising toward the wall.
        top = band.position.z + math.tan(math.radians(band.properties.pitch_deg)) * 0.8
        assert top == pytest.approx(level_height + 0.05, abs=0.01)
    front = _by_key(result.model, "roof:band:main:L0:south")
    assert front.properties.high_side == "N"
    # The street band closes the corners over the side bands.
    fx0, _, fx1, _ = _outline(front).bounds
    assert (fx0, fx1) == pytest.approx((-0.15 - 0.8, 11.15 + 0.8))


def test_a_band_without_a_storey_above_is_reported_not_built() -> None:
    raw = _raw("06")
    raw["shell"]["bands"] = [{"volume": "main", "storey": 0}]
    result = _build(raw)
    assert not [r for r in _roofs(result.model) if r.properties.role == "band"]
    assert [w.code for w in result.warnings] == ["LAYOUT_SHELL_PART_SKIPPED"]
    assert result.warnings[0].path == "/shell/bands/0"


def test_a_hip_against_walls_on_two_sides_is_built_flat_and_reported() -> None:
    raw = _raw("02")
    # A one-storey box in the corner between two two-storey boxes.
    raw["shell"]["volumes"] = [
        {"key": "a", "x_m": 0, "y_m": 0, "width_m": 8, "depth_m": 10, "storeys": 2,
         "roof": {"type": "flat"}},
        {"key": "b", "x_m": 8, "y_m": 5, "width_m": 6, "depth_m": 5, "storeys": 2,
         "roof": {"type": "flat"}},
        {"key": "c", "x_m": 8, "y_m": 0, "width_m": 6, "depth_m": 5, "storeys": 1,
         "roof": {"type": "hip"}},
    ]  # fmt: skip
    raw["features"] = {}
    result = _build(raw)
    roof = _by_key(result.model, "roof:shell:c")
    assert roof.properties.roof_type == RoofType.FLAT
    assert [(w.code, w.path) for w in result.warnings] == [
        ("LAYOUT_SHELL_PART_SKIPPED", "/shell/volumes/2/roof")
    ]
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []


def test_flat_roofs_of_one_height_that_touch_become_one_roof() -> None:
    raw = _raw("06")
    for v in raw["shell"]["volumes"]:
        v["roof"] = {"type": "flat"}
    model = _build(raw).model
    roofs = _roofs(model)
    assert [r.semantic_key for r in roofs] == ["roof:shell:main"]
    assert _outline(roofs[0]).area == pytest.approx((12.3 * 9.3) + 4 * 5.3, abs=0.05)


def test_two_storey_shells_get_a_stair_through_a_slab_opening() -> None:
    model = _build(_raw("01")).model
    stairs = [el for el in model.elements if isinstance(el, Stair)]
    assert len(stairs) == 1
    upper = _by_key(model, "slab:L1")
    assert len(upper.properties.holes) == 1
    rooms = [r for r in model.elements if isinstance(r, Room)]
    assert sorted(r.semantic_key for r in rooms) == ["room:shell:L0", "room:shell:L1"]


@pytest.mark.parametrize(
    ("volumes", "message"),
    [
        (
            [
                {"key": "a", "x_m": 0, "y_m": 0, "width_m": 10, "depth_m": 8},
                {"key": "b", "x_m": 6, "y_m": 0, "width_m": 6, "depth_m": 6},
            ],
            "overlap",
        ),
        (
            [
                {"key": "a", "x_m": 0, "y_m": 0, "width_m": 10, "depth_m": 8},
                {"key": "b", "x_m": 14, "y_m": 0, "width_m": 6, "depth_m": 6},
            ],
            "do not join",
        ),
        (
            [
                {"key": "a", "x_m": 0, "y_m": 0, "width_m": 12, "depth_m": 4},
                {"key": "b", "x_m": 0, "y_m": 8, "width_m": 12, "depth_m": 4},
                {"key": "c", "x_m": 0, "y_m": 4, "width_m": 4, "depth_m": 4},
                {"key": "d", "x_m": 8, "y_m": 4, "width_m": 4, "depth_m": 4},
            ],
            "courtyard",
        ),
    ],
)
def test_shells_that_cannot_be_built_are_refused_with_the_reason(
    volumes: list[dict[str, Any]], message: str
) -> None:
    raw = _raw("06")
    raw["shell"] = {"volumes": [{**v, "roof": {"type": "flat"}} for v in volumes]}
    with pytest.raises(LayoutError) as exc:
        _build(raw)
    assert exc.value.code == "LAYOUT_INFEASIBLE"
    assert any(i.code == "LAYOUT_SHELL_INVALID" and message in i.message for i in exc.value.issues)


def test_spec_rejects_unknown_volumes_and_three_storey_overruns() -> None:
    raw = _raw("01")
    raw["shell"]["bands"][0]["volume"] = "nope"
    with pytest.raises(ValueError, match="unknown shell volume"):
        BuildingSpecification.model_validate(raw)
    raw = _raw("01")
    raw["shell"]["volumes"][0]["base_storey"] = 2
    with pytest.raises(ValueError, match="third storey"):
        BuildingSpecification.model_validate(raw)


def test_tier_two_checks_the_shell_storeys_against_the_targets() -> None:
    raw = _raw("01")
    raw["targets"]["storeys"] = 3
    spec = BuildingSpecification.model_validate(raw)
    codes = [(i.code, i.path) for i in check_spec(spec, PROFILE, floor_structure_m=0.3)]
    assert ("SPEC_SHELL_STOREYS", "/targets/storeys") in codes


def test_parts_a_shell_does_not_use_yet_are_reported() -> None:
    raw = _raw("06")
    raw["features"] = {"terrace": {"depth_m": 3.0}}
    result = _build(raw)
    assert [(w.code, w.path) for w in result.warnings] == [
        ("LAYOUT_SHELL_PART_SKIPPED", "/features/terrace")
    ]


def test_hip_roof_underside_rises_from_three_eaves_with_a_gable_end() -> None:
    model = _build(_raw("02")).model
    roof = _by_key(model, "roof:shell:garage")
    x0, y0, x1, y1 = _outline(roof).bounds
    mid_y = (y0 + y1) / 2
    # At the gable end (west, against the house) the underside is at the ridge height; at
    # the hipped east end it is back down at the eaves.
    base = roof.position.z - roof.dimensions.thickness
    ridge = base + math.tan(math.radians(roof.properties.pitch_deg)) * (y1 - y0) / 2
    assert roof_underside(roof, (x0 + 0.001, mid_y)) == pytest.approx(ridge, abs=0.01)
    assert roof_underside(roof, (x1, mid_y)) == pytest.approx(base, abs=1e-6)


def _codes(model: BuildingModel) -> list[str]:
    return [i.code for i in validate_model(model, material_ids=MATERIALS)]


def test_geometric_checks_catch_bad_bands_and_gable_ends() -> None:
    model = _build(_raw("01")).model
    band = _by_key(model, "roof:band:main:L0:south")
    wall = next(w for w in model.elements if isinstance(w, Wall))
    moved = band.model_copy(
        update={"position": band.position.model_copy(update={"y": band.position.y - 1.0})}
    )
    supported = wall.model_copy(
        update={
            "relationships": [
                *wall.relationships,
                type(wall.relationships[0])(kind=RelationshipKind.SUPPORTS, target_id=band.id),
            ]
        }
    )

    def swap(*els: Any) -> BuildingModel:
        by_id = {e.id: e for e in els}
        return model.model_copy(update={"elements": [by_id.get(e.id, e) for e in model.elements]})

    assert "ROOF_BAND_INVALID" in _codes(swap(moved))  # no longer on the wall's face
    assert "ROOF_BAND_INVALID" in _codes(swap(supported))  # bands have no supports
    main = _by_key(model, "roof:shell:main")
    gabled = main.model_copy(
        update={"properties": main.properties.model_copy(update={"gable_end": "E"})}
    )
    assert "ROOF_GEOMETRY_INVALID" in _codes(swap(gabled))  # only hips have a gable end


def test_a_stair_that_no_wall_takes_stands_free_and_the_floor_splits_around_it() -> None:
    raw = _raw("06")
    raw["targets"]["storeys"] = 2
    raw["shell"] = {
        "volumes": [
            {"key": "base", "x_m": 0, "y_m": 0, "width_m": 14, "depth_m": 11, "storeys": 1,
             "roof": {"type": "flat"}},
            {"key": "top", "x_m": 3, "y_m": 2, "width_m": 8, "depth_m": 7, "storeys": 1,
             "base_storey": 1, "roof": {"type": "hip"}},
        ]
    }  # fmt: skip
    result = _build(raw)
    assert result.warnings == []
    stairs = [el for el in result.model.elements if isinstance(el, Stair)]
    assert len(stairs) == 1
    rooms = sorted(r.semantic_key for r in result.model.elements if isinstance(r, Room))
    assert rooms == ["room:shell:L0", "room:shell:L1:east", "room:shell:L1:west"]
    issues = validate_model(result.model, material_ids=MATERIALS)
    assert errors(issues) == [] and "ROOM_UNREACHABLE" not in [i.code for i in issues]


def test_edges_closer_than_a_wall_are_aligned_and_reported() -> None:
    raw = _raw("02")
    raw["shell"]["volumes"][1]["y_m"] = 0.12  # the garage 12 cm behind the house front
    result = _build(raw)
    garage = _by_key(result.model, "room:shell:garage")
    assert garage.position.y == pytest.approx(0.0)
    assert any("aligned" in n and "garage" in n for n in result.notes)


_ROOFS = ["flat", "gable", "hip", "shed"]


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(rng=st.randoms(use_true_random=False))
def test_random_shells_build_valid_models_or_say_why(rng: Any) -> None:
    """Invariant: a main box with one or two more boxes beside it, behind it, on top of it
    (set back or cantilevered) or a garage, any roofs, with or without a roof band, builds a
    valid model with no unreachable room — or is refused with LAYOUT_INFEASIBLE and a
    reason. Never an invalid model, never a crash."""
    storeys = rng.choice([1, 2, 2, 3])
    w, d = round(rng.uniform(7, 15), 2), round(rng.uniform(7, 12), 2)
    volumes: list[dict[str, Any]] = [
        {"key": "main", "x_m": 0, "y_m": 0, "width_m": w, "depth_m": d, "storeys": storeys,
         "roof": {"type": rng.choice(_ROOFS)}}
    ]  # fmt: skip
    for k in range(rng.choice([1, 2])):
        kind = rng.choice(["side", "rear", "stack", "garage"])
        sw, sd = round(rng.uniform(3, 7), 2), round(rng.uniform(3, 7), 2)
        right = rng.random() < 0.5
        if kind == "side":
            v = {"x_m": w if right else -sw, "y_m": round(rng.uniform(-2, d - 2), 2),
                 "storeys": rng.randint(1, storeys)}  # fmt: skip
        elif kind == "garage":
            v = {"x_m": w if right else -sw, "y_m": 0, "storeys": 1, "garage": True}
        elif kind == "rear":
            v = {"x_m": round(rng.uniform(-2, w - 2), 2), "y_m": d,
                 "storeys": rng.randint(1, storeys)}  # fmt: skip
        elif storeys > 1:
            base = rng.randint(1, storeys - 1)
            v = {"x_m": round(rng.uniform(-1, w / 2), 2), "y_m": round(rng.uniform(-2, d / 2), 2),
                 "storeys": storeys - base, "base_storey": base}  # fmt: skip
            if rng.random() < 0.5:
                volumes[0]["storeys"] = base
        else:
            continue
        volumes.append({**v, "key": f"v{k}", "width_m": sw, "depth_m": sd,
                        "roof": {"type": rng.choice(_ROOFS)}})  # fmt: skip
    total = max(v.get("base_storey", 0) + v["storeys"] for v in volumes)
    raw = _raw("06")
    raw["targets"]["storeys"] = total
    raw["shell"] = {"volumes": volumes}
    if total > 1 and rng.random() < 0.5:
        raw["shell"]["bands"] = [{"volume": "main", "storey": 0}]
    if rng.random() < 0.5:  # low eaves with dormers of both kinds, where they fit
        volumes[0]["roof"] |= {"eaves_m": round(rng.uniform(0, 1.5), 2),
                               "pitch_deg": rng.randint(25, 50)}  # fmt: skip
    raw["shell"]["gables"] = [
        {"volume": "main", "facade": rng.choice(["front", "rear", "left", "right"]),
         "type": rng.choice(["gable", "shed"]), "center": round(rng.random(), 2),
         "width_m": round(rng.uniform(1.5, 6), 2)} for _ in range(rng.choice([0, 1, 2]))
    ]  # fmt: skip
    if any(v.get("garage") for v in volumes):
        raw["features"] = {"garage": {"cars": 1}}
    try:
        result = _build(raw)
    except LayoutError as exc:
        assert exc.code == "LAYOUT_INFEASIBLE", [i.message for i in exc.issues]
        assert exc.issues and all(i.code == "LAYOUT_SHELL_INVALID" for i in exc.issues)
        return
    issues: list[Issue] = validate_model(result.model, material_ids=MATERIALS)
    assert errors(issues) == []
    assert "ROOM_UNREACHABLE" not in [i.code for i in issues]
    # Rules findings (a garage box below the profile's minimum area) are reported to the user
    # by the pipeline like any other; the reference shells above have none.


def test_cross_gables_rise_from_their_facade_into_the_main_roof() -> None:
    model = _build(_raw("07")).model
    front = _by_key(model, "roof:gable:main:south")
    main = _by_key(model, "roof:shell:main")
    assert front.properties.roof_type == RoofType.GABLE
    assert front.properties.ridge_axis == "y"  # its ridge runs back from the facade
    assert front.properties.gable_material_id == "cladding_timber"
    assert front.dimensions.overhang == main.dimensions.overhang
    # The facade wall under the gable carries it (not the main roof) and it runs into the
    # main roof, under its slope.
    carriers = _supports(model, front)
    assert carriers and all(w.semantic_key.startswith("wall:shell:L1:main:south") for w in carriers)
    assert _outline(main).contains(_outline(front).intersection(_outline(main)))
    assert "roof:gable:main:north" in {e.semantic_key for e in model.elements}


def test_a_chimney_stands_outside_its_facade_up_past_the_roof() -> None:
    model = _build(_raw("07")).model
    chimney = _by_key(model, "chimney:shell:main:west")
    assert chimney.position.x < 0  # outside the left (west) wall
    ridge = max(
        r.position.z + math.tan(math.radians(r.properties.pitch_deg)) * 5 for r in _roofs(model)
    )
    assert chimney.dimensions.height > ridge


def test_a_cross_gable_on_a_flat_roof_is_reported_not_built() -> None:
    raw = _raw("04")
    raw["shell"]["gables"] = [{"volume": "upper", "facade": "front", "width_m": 3}]
    result = _build(raw)
    assert not any(e.semantic_key.startswith("roof:gable") for e in result.model.elements)
    assert [(w.code, w.path) for w in result.warnings] == [
        ("LAYOUT_SHELL_PART_SKIPPED", "/shell/gables/0")
    ]


def test_an_integrated_garage_box_has_house_storeys_above_it() -> None:
    raw = _raw("02")
    raw["shell"]["volumes"][1].update({"storeys": 2, "depth_m": 9, "roof": {"type": "hip"}})
    result = _build(raw)
    model = result.model
    assert errors(validate_model(model, material_ids=MATERIALS)) == []
    garage = _by_key(model, "room:shell:garage")
    assert garage.properties.room_type == RoomType.GARAGE
    upper = model.levels[1].id
    windows_over_garage = [
        w
        for w in model.elements
        if w.type == "window"
        and w.level_id == upper
        and any(":garage:" in (h.semantic_key or "") for h in model.elements
                if h.type == "wall" and any(r.target_id == h.id for r in w.relationships))
    ]  # fmt: skip
    assert windows_over_garage  # the rooms above the garage get windows


def test_face_colours_and_the_base_course_are_built() -> None:
    raw = _raw("01")
    raw["design"] = {"facade_color": "#8a9a7b"}
    raw["shell"]["faces"] = [
        {"skin": "timber_cladding"},
        {"facades": ["rear"], "storeys": "upper", "color": "#d8cfb8"},
    ]
    raw["shell"]["plinth"] = {"height_m": 0.6, "skin": "stone"}
    model = _build(raw).model
    walls = [
        w for w in model.elements if isinstance(w, Wall) and w.properties.wall_kind == "exterior"
    ]
    front = next(w for w in walls if w.semantic_key == "wall:shell:L1:main:south")
    rear = next(w for w in walls if w.semantic_key == "wall:shell:L1:main:north")
    assert front.properties.finish_right_color == "#8a9a7b"  # the house's colour on siding
    assert rear.properties.finish_right_color == "#d8cfb8"  # the face's own colour wins
    ground = [w for w in walls if w.semantic_key.startswith("wall:shell:L0:")]
    assert ground and all(w.properties.plinth_height == pytest.approx(0.6) for w in ground)


def _hosted(model: BuildingModel, kind: str, wall_prefix: str) -> list[Any]:
    walls = {e.id: e for e in model.elements if isinstance(e, Wall)}
    out = []
    for e in model.elements:
        if e.type != kind:
            continue
        host = next((walls[r.target_id] for r in e.relationships if r.target_id in walls), None)
        if host is not None and host.semantic_key.startswith(wall_prefix):
            out.append((host, e))
    return out


def test_windows_and_the_entrance_sit_where_the_picture_shows_them() -> None:
    raw = _raw("01")
    raw["shell"]["openings"] = [
        {"volume": "main", "facade": "front", "storey": 1, "center": 0.2, "width_m": 1.2},
        {"volume": "main", "facade": "front", "storey": 1, "center": 0.8, "width_m": 2.4,
         "height_m": 1.2},
        {"volume": "main", "facade": "rear", "storey": 0, "center": 0.5, "width_m": 2.4,
         "kind": "glass_door"},
        {"volume": "main", "facade": "front", "storey": 0, "center": 0.75, "width_m": 1.0,
         "kind": "entrance"},
    ]  # fmt: skip
    result = _build(raw)
    model = result.model
    assert errors(validate_model(model, material_ids=MATERIALS)) == []
    assert not [w for w in result.warnings if w.path.startswith("/shell/openings")]
    # The upper front shows exactly the two listed windows (no even pattern), centred where
    # the picture puts them: 0.2 and 0.8 of the 11 m facade, seen from the street (x grows).
    upper = _hosted(model, "window", "wall:shell:L1:main:south")
    centres = sorted(
        round(w.position.x + h.position.x + w.dimensions.width / 2, 1) for h, w in upper
    )
    assert centres == [2.2, 8.8]
    # The rear glass door reaches the floor; the entrance stands at 0.75 of the front.
    rear = [w for _, w in _hosted(model, "window", "wall:shell:L0:main:north")]
    assert [w.position.z for w in rear] == [0.0]
    ((host, door),) = _hosted(model, "door", "wall:shell:L0:main:south")
    assert host.position.x + door.position.x + door.dimensions.width / 2 == pytest.approx(
        8.25, abs=0.06
    )


def test_a_listed_opening_that_cannot_be_placed_is_reported() -> None:
    raw = _raw("01")
    raw["shell"]["openings"] = [
        {"volume": "main", "facade": "front", "storey": 1, "center": 0.5, "width_m": 1.2},
        {"volume": "main", "facade": "front", "storey": 1, "center": 0.5, "width_m": 1.2},
        {"volume": "main", "facade": "front", "storey": 2, "center": 0.5, "width_m": 1.2},
    ]  # fmt: skip
    result = _build(raw)
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
    skipped = {w.path for w in result.warnings if w.code == "LAYOUT_SHELL_PART_SKIPPED"}
    assert "/shell/openings/2" in skipped  # no third storey
    # The second window at the same spot moves to the nearest free place or is reported.
    assert (
        len(_hosted(result.model, "window", "wall:shell:L1:main:south"))
        + ("/shell/openings/1" in skipped)
        == 2
    )


# --- low eaves, dormers and open gables (spec / BuildingModel 1.7.0) -------------------------


def test_low_eaves_put_the_top_storey_partly_inside_the_roof() -> None:
    model = _build(_raw("08")).model
    main = _by_key(model, "roof:shell:main")
    upper = [w for w in _supports(model, main) if w.semantic_key.startswith("wall:shell:L1")]
    front = [w for w in upper if ":south" in w.semantic_key]
    assert front and all(w.dimensions.height == 0.4 for w in front)
    # The roof bears on the low walls: its underside is 0.4 m above the floor at their face.
    assert roof_underside(main, (1.0, -0.15)) == pytest.approx(0.4, abs=0.002)
    # A gable end is high where the roof leaves room, so it can have windows.
    gable_end = [w for w in upper if ":west" in w.semantic_key]
    high = [w for w in gable_end if w.dimensions.height > 2]
    assert len(high) == 1 and {w.dimensions.height for w in gable_end} == {0.4, 2.8}
    assert _hosted(model, "window", high[0].semantic_key)


def test_dormers_stand_in_openings_of_the_main_roof() -> None:
    model = _build(_raw("08")).model
    main = _by_key(model, "roof:shell:main")
    assert len(main.properties.notches) == 4
    gable, shed = (_by_key(model, f"roof:gable:main:south{n}") for n in ("", ":2"))
    assert (gable.properties.roof_type, shed.properties.roof_type) == (
        RoofType.GABLE,
        RoofType.SHED,
    )
    assert shed.properties.high_side == "N"  # rises from the street toward the ridge
    for dormer in (gable, shed):
        walls = _supports(model, dormer)
        assert {w.dimensions.height for w in walls} == {2.8}
        assert dormer.properties.cheeks.front == "S"
        assert dormer.properties.cheeks.height == pytest.approx(2.4)
        # Its side walls end where the main roof reaches its eaves.
        back = -0.15 + dormer.properties.cheeks.depth
        assert roof_underside(main, (walls[0].position.x, back)) == pytest.approx(2.8, abs=0.01)
    # The lean-to meets the main slope at its high edge and stays below the ridge.
    x, y = _outline(shed).centroid.x, _outline(shed).bounds[3]
    assert roof_underside(shed, (x, y)) == pytest.approx(roof_underside(main, (x, y)), abs=0.03)
    # The part of the main roof below the dormers stays: the opening starts at the facade.
    y0 = main.position.y + min(n.y0 for n in main.properties.notches)
    assert y0 == pytest.approx(-0.15, abs=0.001)


def test_a_full_height_gable_interrupts_the_eaves() -> None:
    model = _build(_raw("07")).model
    main = _by_key(model, "roof:shell:main")
    front = _by_key(model, "roof:gable:main:south")
    assert front.properties.cheeks is None
    notch = min(main.properties.notches, key=lambda n: n.y0)
    assert notch.y0 == 0  # from the eaves' edge
    walls = _supports(model, front)
    assert main.position.x + notch.x0 == pytest.approx(min(w.position.x for w in walls))


def test_the_stair_arrives_where_a_person_can_stand() -> None:
    for name in ("08", "09"):
        model = _build(_raw(name)).model
        main = _by_key(model, "roof:shell:main")
        void = _by_key(model, "slab:L1")
        for hole in void.properties.holes:
            for p in hole:
                at = (void.position.x + p.x, void.position.y + p.y)
                assert roof_underside(main, at) >= PROFILE.stairs.min_headroom_m - 0.02


def test_low_eaves_that_cannot_be_built_become_full_walls_with_the_reason() -> None:
    for change, why in (
        ({"type": "flat", "pitch_deg": None}, "its roof is flat"),
        ({"pitch_deg": 12}, None),
    ):
        raw = _raw("08")
        raw["shell"]["volumes"][0]["roof"].update(change)
        result = _build(raw)
        assert errors(validate_model(result.model, material_ids=MATERIALS)) == []
        if why:
            assert any(why in w.message for w in result.warnings)
    raw = _raw("08")
    raw["shell"]["volumes"][0] |= {"width_m": 8, "depth_m": 4.5}
    raw["shell"]["volumes"][0]["roof"]["pitch_deg"] = 30
    raw["shell"]["gables"] = []
    result = _build(raw)  # no place for the stair under the slopes
    assert {w.dimensions.height for w in result.model.elements if isinstance(w, Wall)} == {2.8}
    assert any("low eaves of main were not built" in w.message for w in result.warnings)


def test_a_lean_to_dormer_without_low_eaves_is_reported() -> None:
    raw = _raw("07")
    raw["shell"]["gables"][0]["type"] = "shed"
    result = _build(raw)
    assert [w.path for w in result.warnings] == ["/shell/gables/0"]
    assert "needs low eaves" in result.warnings[0].message


def test_notches_belong_to_pitched_roofs_and_stay_inside_them() -> None:
    model = _build(_raw("08")).model
    main = _by_key(model, "roof:shell:main")
    bad = main.model_copy(
        update={
            "properties": main.properties.model_copy(
                update={"notches": [main.properties.notches[0].model_copy(update={"x1": 99.0})]}
            )
        }
    )
    broken = model.model_copy(
        update={"elements": [bad if e.id == main.id else e for e in model.elements]}
    )
    assert "ROOF_GEOMETRY_INVALID" in _codes(broken)


# --- a garage that reaches under the house (shell@3) ---


def _garage_under(x: float, y: float, width: float, depth: float, roof: str) -> dict[str, Any]:
    raw = _raw("01")
    flat = roof == "flat"
    raw["shell"] = {
        "volumes": [
            {"key": "main", "x_m": 0, "y_m": 0, "width_m": 11, "depth_m": 10, "storeys": 2,
             "roof": {"type": "hip", "pitch_deg": 25}},
            {"key": "garage", "x_m": x, "y_m": y, "width_m": width, "depth_m": depth,
             "garage": True, "roof": {"type": roof, "pitch_deg": None if flat else 24}},
        ],
        "openings": [
            {"volume": "garage", "facade": "front", "center": 0.5, "width_m": 4.0,
             "kind": "garage_door"},
        ],
    }  # fmt: skip
    return raw


@pytest.mark.parametrize(
    ("x", "y", "width", "depth", "roof"),
    [
        (7, -1.2, 6.5, 7.5, "hip"),  # partly under the house, forward of it: one roof plane
        (7, -1.2, 6.5, 7.5, "gable"),
        (7, 0, 6.5, 6, "hip"),  # flush with the front
        (6, 0, 5, 6, "gable"),  # all under the upper storey: no roof of its own
        (7, -1.2, 6.5, 7.5, "flat"),
        (-2.5, -1.2, 6.5, 7.5, "hip"),  # on the left
    ],
)
def test_a_garage_reaches_under_the_house(
    x: float, y: float, width: float, depth: float, roof: str
) -> None:
    result = _build(_garage_under(x, y, width, depth, roof))
    model = result.model
    assert not any("beside the house" in w.message for w in result.warnings)
    assert errors(validate_model(model, material_ids=MATERIALS)) == []
    rooms = {r.semantic_key: r for r in model.elements if isinstance(r, Room)}
    assert rooms["room:shell:garage"].dimensions.area == pytest.approx(width * depth, abs=0.1)
    doors = [
        d for d in model.elements if isinstance(d, Door) and d.properties.door_kind == "garage"
    ]
    assert [d.dimensions.width for d in doors] == [4.0]  # across the line of the wall above
    inner = [w for w in model.elements if w.semantic_key.startswith("wall:shell:L0:garage:house")]
    assert inner and all(w.properties.wall_kind == WallKind.INTERIOR for w in inner)  # type: ignore[union-attr]
    own = [r for r in _roofs(model) if r.semantic_key.startswith("roof:shell:garage")]
    if x >= 0 and x + width <= 11:
        assert own == []
    else:
        assert own
        eaves = {round(r.position.z, 3) for r in own}
        assert len(eaves) == 1  # its pieces lie in one plane


def test_a_tall_garage_is_built_beside_the_house_and_says_so() -> None:
    raw = _garage_under(7, 0, 6.5, 6, "hip")
    raw["shell"]["volumes"][1]["storeys"] = 2
    raw["shell"]["openings"] = []
    result = _build(raw)
    assert any("garage was built beside the house" in w.message for w in result.warnings)
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    x=st.integers(3, 11),
    y=st.sampled_from([-2.0, -1.2, 0.0, 1.0, 3.0]),
    width=st.integers(3, 7),
    depth=st.integers(5, 8),
    roof=st.sampled_from(["hip", "gable", "flat", "shed"]),
)
def test_a_garage_anywhere_at_the_house_is_valid_or_refused(
    x: int, y: float, width: int, depth: int, roof: str
) -> None:
    try:
        result = _build(_garage_under(x, y, width, depth, roof))
    except LayoutError as exc:
        assert exc.issues  # says why
        return
    assert errors(validate_model(result.model, material_ids=MATERIALS)) == []


def test_shown_shutters_are_built_in_their_colour() -> None:
    raw = _raw("01")
    volume = raw["shell"]["volumes"][0]["key"]
    shown = {"volume": volume, "facade": "rear", "storey": 0, "width_m": 1.2, "height_m": 1.4}
    raw["shell"]["openings"] = [
        {**shown, "center": 0.3, "shutters": "#223344"},
        {**shown, "center": 0.7},
    ]
    model = _build(raw).model
    windows = [e for e in model.elements if isinstance(e, Window) and ":listed:" in e.semantic_key]
    assert sorted(w.properties.shutter_color or "" for w in windows) == ["", "#223344"]


def _gabled(sill: float, width: float = 1.0) -> dict[str, Any]:
    """The first reference shell with one window shown high on a gable end of its main volume."""
    raw = _raw("01")
    main = raw["shell"]["volumes"][0]
    main["roof"] = {"type": "gable", "ridge": "along_street", "pitch_deg": 40}
    raw["shell"]["gables"], raw["shell"]["chimneys"] = [], []
    raw["shell"]["openings"] = [
        {
            "volume": main["key"],
            "facade": "left",
            "storey": main["storeys"] - 1,
            "center": 0.5,
            "width_m": width,
            "height_m": 1.2,
            "sill_m": sill,
        }
    ]
    return raw


def _shown(model: BuildingModel) -> list[Window]:
    return [e for e in model.elements if isinstance(e, Window) and ":listed:" in e.semantic_key]


def test_a_window_above_the_walls_is_built_in_the_gable() -> None:
    model = _build(_gabled(3.0)).model
    (win,) = _shown(model)
    roof = next(e for e in _roofs(model) if e.id == win.relationships[0].target_id)
    end = gable_end(roof, "W")
    assert end is not None and win.properties.gable_end == "W"
    # In the middle, at the height shown, under both slopes.
    assert win.position.x + win.dimensions.width / 2 == pytest.approx(end.length / 2, abs=0.05)
    assert roof.position.z + win.position.z == pytest.approx(3.0, abs=0.05)
    assert win.dimensions.height == pytest.approx(1.2, abs=0.01)
    assert not errors(validate_model(model))


def test_a_window_too_big_for_the_gable_stays_in_the_wall() -> None:
    (win,) = _shown(_build(_gabled(6.0)).model)
    assert win.properties.gable_end is None


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"x": 0.0}, "reaches through the roof"),
        ({"z": -1.0}, "starts below the gable"),
        ({"y": 0.5}, "not placed in the gable's plane"),
    ],
)
def test_a_window_out_of_its_gable_is_an_error(change: dict[str, float], why: str) -> None:
    model = _build(_gabled(3.0)).model
    (win,) = _shown(model)
    moved = win.model_copy(update={"position": win.position.model_copy(update=change)})
    broken = model.model_copy(
        update={"elements": [moved if e.id == win.id else e for e in model.elements]}
    )
    found = [i for i in errors(validate_model(broken)) if i.constraint == "window.in_gable"]
    assert len(found) == 1 and why in found[0].message


def test_a_window_in_a_gable_cannot_be_moved_like_one_in_a_wall() -> None:
    model = _build(_gabled(3.0)).model
    (win,) = _shown(model)
    with pytest.raises(OperationRejected):
        apply_operation(model, MoveOpening(opening_id=win.id, offset_m=1.0))
