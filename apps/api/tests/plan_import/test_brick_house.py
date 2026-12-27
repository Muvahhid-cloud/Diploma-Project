"""Regression on a real AI reading (2026-11-16): a single-storey Russian brick house, two renders
and a plan with written areas and overall dimensions 15 210 x 12 110 mm (docs/plan-import.md
§6.5). The user wanted the 3D house to look like the renders."""

import uuid
from pathlib import Path

from shapely.geometry import Polygon
from shapely.ops import unary_union

from app.modules.building.elements import Door, Furniture, Roof, Room, Slab, Wall, Window
from app.modules.building.enums import DoorKind, RoofType, SlabKind, WallKind
from app.modules.building.geometry import to_absolute
from app.modules.building.model import BuildingModel
from app.modules.building.validation import validate_model
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.plan_import.adapters.image import PlanImage, crop_aspect
from app.modules.plan_import.domain.build import BuildOptions, build_model
from app.modules.plan_import.domain.complete import CompleteOptions, complete_building
from app.modules.plan_import.domain.elevations import (
    appearance,
    build_hints,
    nearest,
    roof_covering,
)
from app.modules.plan_import.domain.fit import FitResult, apply_room_types, fit_reading
from app.modules.plan_import.domain.recognize import RecognizeConfig, recognize
from app.modules.plan_import.domain.sheet import ImportReading
from app.modules.rules.model_checks import check_model
from app.shared.data_files import material_ids, material_palette, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
NS = uuid.UUID("5f8c8e2a-3b1d-4a77-9e0b-1f2a3b4c5d6e")
PROFILE = rules_profile(DATA, "generic-residential@1")
IMAGE = PlanImage(b"", 462, 1024)


def _reading() -> ImportReading:
    path = Path(__file__).parent / "fixtures" / "ai-reading-brick-house.json"
    return ImportReading.model_validate_json(path.read_text("utf-8"))


def _fit() -> FitResult:
    plan = _reading().plans[0]
    c = plan.crop
    return fit_reading(plan.reading, aspect=crop_aspect(IMAGE, (c.x0, c.y0, c.x1, c.y1)))


def _house() -> tuple[BuildingModel, list[str]]:
    reading = _reading()
    plan = reading.plans[0]
    fit = _fit()
    recognized = recognize(fit.drawing, RecognizeConfig(empty_gaps_are_doors=False))
    apply_room_types(recognized, fit.room_types)
    hints = build_hints(reading.sheet, plan.view, plan.reading)
    look, _ = appearance(reading.sheet, material_palette(DATA), DEFAULT_CONFIG)
    base = build_model(
        recognized, BuildOptions(id_namespace=NS, roof_type=RoofType.HIP, with_roof=False)
    )
    done = complete_building(
        base,
        CompleteOptions(
            id_namespace=NS,
            storeys=hints.storeys,
            roof_type=RoofType.HIP,
            windows=hints.windows,
            facade_material_id=look.facade_material_id,
            facade_finish_id=look.facade_finish_id,
            facade_color=look.facade_color,
            roof_material_id=look.roof_material_id,
            frame_material_id=look.frame_material_id,
        ),
        PROFILE,
    )
    return done.model, [*fit.notes, *done.notes]


def test_the_written_overall_dimensions_set_the_scale() -> None:
    walls = list(_fit().drawing.segments)
    xs = [v for s in walls for v in (s.x0, s.x1)]
    ys = [v for s in walls for v in (s.y0, s.y1)]
    # Outer faces of the outermost walls = the written 15.21 x 12.11 m (to the 5 cm grid).
    assert abs((max(xs) - min(xs)) - 15.21) < 0.1
    assert abs((max(ys) - min(ys)) - 12.11) < 0.1


def test_the_porch_recess_stays_outdoors_and_the_vestibule_gets_the_front_door() -> None:
    model, _ = _house()
    rooms = {e.id: e for e in model.elements if isinstance(e, Room)}
    entrances = [
        e
        for e in model.elements
        if isinstance(e, Door) and e.properties.door_kind == DoorKind.ENTRANCE
    ]
    connected = {
        rooms[r.target_id].name
        for d in entrances
        for r in d.relationships
        if r.kind == "connects" and r.target_id in rooms
    }
    assert "Тамбур" in connected


def test_the_house_looks_like_its_renders() -> None:
    model, notes = _house()
    errors = [
        i.message
        for i in validate_model(model, material_ids=material_ids(DATA))
        if i.severity == "error"
    ]
    assert errors == []
    assert check_model(model, PROFILE) == [] or all(
        i.severity != "error" for i in check_model(model, PROFILE)
    )
    els = model.elements
    exterior = [
        e for e in els if isinstance(e, Wall) and e.properties.wall_kind == WallKind.EXTERIOR
    ]
    assert all(
        w.properties.finish_right_id == "brick" and w.properties.finish_right_color == "#e3a552"
        for w in exterior
    )
    assert model.design is not None and model.design.facade_color is not None
    assert model.design.facade_color.hex == "#e3a552"
    (roof,) = [e for e in els if isinstance(e, Roof)]  # one roof over the whole house
    assert roof.properties.roof_type == RoofType.HIP and roof.material_id == "roof_brown"
    assert all(
        w.properties.frame_material_id == "window_frame_brown" for w in els if isinstance(w, Window)
    )
    terraces = [
        e
        for e in els
        if isinstance(e, Slab)
        and e.properties.slab_kind == SlabKind.GROUND
        and e.semantic_key != "slab:ground"
    ]
    assert terraces  # the recesses under the roof
    ground = next(e for e in els if isinstance(e, Slab) and e.semantic_key == "slab:ground")
    outlines = [
        Polygon(to_absolute(s.properties.outline, s.position, s.rotation))
        for s in [ground, *terraces]
    ]
    covered = unary_union(outlines)
    assert (
        abs(covered.area - covered.envelope.area) < 0.5
    )  # house + terraces = the roof's rectangle
    assert any(isinstance(e, Furniture) for e in els)
    assert any("One roof covers the whole house" in n for n in notes)


def test_colours_choose_the_closest_library_material() -> None:
    palette = material_palette(DATA)
    assert nearest(palette, "roofing", "#3a1f1e", ("roof", "roof_brown", "roof_terracotta")) == (
        "roof_brown"
    )
    assert nearest(palette, "roofing", "#b35a3a", ("roof", "roof_brown", "roof_terracotta")) == (
        "roof_terracotta"
    )
    assert nearest(palette, "frames", "#fafafa") == "window_frame_white"


def test_a_grey_or_metal_roof_never_becomes_red_tiles() -> None:
    palette = material_palette(DATA)
    assert roof_covering(palette, "#c7cdd0", "standing-seam metal") == "roof_metal_seam_light"
    assert roof_covering(palette, "#33363a", "Metal, standing seam") == "roof_metal_seam"
    assert roof_covering(palette, "#c7cdd0", None) == "roof"
    assert roof_covering(palette, "#b35a3a", "Clay tiles") == "roof_terracotta"
