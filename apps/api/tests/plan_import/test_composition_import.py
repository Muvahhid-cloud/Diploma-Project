"""The look of a render applied to an imported plan (N4 step 2, layout/compose.py).

A scripted sheet reading (no AI call) of a plan + render, with the composition the sheet prompt
asks for: concrete with an oak upper skin, glass walls toward the garden, a floating flat roof.
Before N4 a render only coloured the house."""

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.modules.building.elements import Roof, Wall, Window
from app.modules.building.enums import WallKind
from app.modules.building.specification import Composition, FacadeSide
from app.modules.layout.compose import in_model_frame
from app.modules.plan_import.adapters.image import PlanImage
from app.modules.plan_import.domain.sheet import ImportReading
from app.modules.plan_import.schemas import ImportOptions
from app.modules.plan_import.service import _from_reading

FIXTURE = Path(__file__).parent / "fixtures" / "ai-reading-composite-sheet.json"
COMPOSITION = {
    "upper": [{"facade": "front", "offset_m": 1.2}],
    "faces": [
        {"skin": "exposed_concrete"},
        {"storeys": "upper", "skin": "light_oak_cladding"},
        {"facades": ["rear"], "openings": "glass_wall"},
    ],
    "roof_edge": {"overhang_m": 1.0, "fascia": "dark_metal"},
}


def _import(composition: dict[str, Any] | None, *, unbuildable: bool = False) -> Any:
    d = json.loads(FIXTURE.read_text("utf-8"))
    if unbuildable:  # the living area drawn over the stair, a bedroom and the corridor
        living = d["plans"][0]["reading"]["rooms"][0]
        living["box"] |= {"x1": 0.56, "y1": 0.52}
    d["sheet"]["building"]["roof_type"] = "flat"
    d["sheet"]["building"]["composition"] = composition
    # Only id and rules_profile_id are read.
    project: Any = SimpleNamespace(id=uuid.UUID(int=11), rules_profile_id="generic-residential@1")
    return _from_reading(
        ImportReading.model_validate(d),
        PlanImage(b"", 1024, 1024),
        ImportOptions(),
        project,
        "t",
        "scripted",
    )


def test_the_drawn_plan_is_built_itself_with_the_look() -> None:
    """Until 2026-12-25 an open stretch beside a door was taken for a 2-3 m wide door on this
    sheet, so its plan was refused and another one was designed instead."""
    styled = _import(COMPOSITION)
    assert styled.can_import
    names = [e.name for e in styled.model.elements if e.type == "room"]
    assert {"Living / dining area", "Living room", "Corridor"} <= set(names)
    assert names.count("Bedroom") == 3 and names.count("Bathroom") == 2
    applied = " ".join(styled.sheet.applied)
    assert "could not be built as a valid house" not in applied
    assert "Facade skins as the picture shows" in applied


def test_a_plan_that_cannot_be_built_is_designed_with_its_rooms_and_the_look() -> None:
    """Regression (2026-12-16, the user's concept sheet): a drawn plan whose geometry does not
    make a valid house (overlapping and unreachable rooms) blocked the import. Now BuildAI
    designs a house with the plan's rooms
    and the picture's look, and the review says so."""
    styled = _import(COMPOSITION, unbuildable=True)
    assert styled.can_import
    m = styled.model
    assert len(m.levels) == 2
    names = {e.name for e in m.elements if e.type == "room"}
    assert {"Living / dining area", "Living room", "Kitchen"} <= names
    skins = {
        w.properties.finish_right_id
        for w in m.elements
        if isinstance(w, Wall) and w.properties.wall_kind == WallKind.EXTERIOR
    }
    assert {"concrete", "cladding_oak_light"} <= skins
    guarded = [w for w in m.elements if isinstance(w, Window) and w.properties.guard == "glass"]
    assert guarded  # glass walls upstairs, to the floor behind a glass guard
    roof = next(e for e in m.elements if isinstance(e, Roof) and e.semantic_key == "roof:main")
    assert roof.dimensions.overhang == 1.0 and roof.properties.parapet_height == 0.0
    assert roof.properties.fascia_material_id == "metal_black"
    applied = " ".join(styled.sheet.applied)
    assert "The drawn plan could not be built as a valid house" in applied
    assert "built as a design composition" in applied


def test_without_a_composition_no_render_look_is_applied() -> None:
    plain = _import(None)
    assert not any("render:" in a or "a design composition" in a for a in plain.sheet.applied)


def test_facades_turn_with_the_entrance() -> None:
    comp = Composition.model_validate(
        {
            "upper": [{"facade": "front", "offset_m": 1.0}],
            "faces": [{"facades": ["left"], "openings": "glass_wall"}],
        }
    )
    assert in_model_frame(comp, "south") == comp
    north = in_model_frame(comp, "north")  # entrance on the model's north side
    assert north.upper[0].facade == FacadeSide.REAR
    assert north.faces[0].facades == [FacadeSide.RIGHT]  # its left is the model's east
    east = in_model_frame(comp, "east")
    assert east.upper[0].facade == FacadeSide.RIGHT
    assert east.faces[0].facades == [FacadeSide.FRONT]  # its left is the model's south
