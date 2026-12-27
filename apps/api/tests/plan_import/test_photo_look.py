"""The roof and the colours of the house from the photo on the page (docs/recognizer.md)."""

from typing import Any

import numpy as np
import pytest

from app.modules.building.elements import Roof, Wall
from app.modules.building.enums import RoofType
from app.modules.plan_import import service
from app.modules.plan_import.adapters.recognizer import ROOF_VIEW, _house_view
from app.modules.plan_import.domain.photo_look import (
    PHOTO_PARTS,
    ROOF_KINDS,
    PhotoSeen,
    look_of,
    pictures_on,
    roof_kind,
    shows_a_house,
    top_edge,
)
from app.modules.plan_import.domain.plan_page import SHEET_PARTS
from app.modules.plan_import.schemas import ImportOptions
from evals.recognizer.render import CLASSES
from tests.plan_import.test_stack import PROJECT, _page

SKY, WALL, ROOF, GROUND = (PHOTO_PARTS.index(p) for p in ("sky", "wall", "roof", "ground"))


def _photo(shares: dict[RoofType, float], *, slope: int, thick: int) -> PhotoSeen:
    """A house 400 wide on a photo of 640 x 400, its roof `thick`, its top edge rising to the
    middle by `slope`."""
    parts = np.full((400, 640), SKY)
    parts[340:] = GROUND
    colors = np.zeros((400, 640, 3), np.float32)
    for x in range(120, 520):
        top = 120 - round(slope * (1 - abs(x - 320) / 200))
        parts[top:340, x] = WALL
        parts[top : top + thick, x] = ROOF
    colors[parts == WALL] = (0.8, 0.6, 0.4)
    colors[parts == ROOF] = (0.2, 0.2, 0.4)
    left = dict(shares)
    roof = tuple(left.pop(k, 0.0) for k in ROOF_KINDS)
    return PhotoSeen(parts, colors, roof)


def test_the_names_are_those_the_model_was_taught() -> None:
    assert tuple(CLASSES) == PHOTO_PARTS


def test_the_photos_give_the_roof_and_the_colours() -> None:
    hip = _photo({RoofType.HIP: 0.8, RoofType.GABLE: 0.2}, slope=80, thick=60)
    unsure = _photo({RoofType.HIP: 0.4, RoofType.GABLE: 0.6}, slope=80, thick=60)
    look = look_of([hip, unsure])  # together 1.2 to 0.8
    assert look is not None
    assert (look.roof, look.roof_color, look.wall_color) == (RoofType.HIP, "#333366", "#cc9966")


def test_a_level_top_edge_without_a_roof_under_it_is_a_flat_roof() -> None:
    gable = {RoofType.GABLE: 0.9, RoofType.HIP: 0.1}
    flat = _photo(gable, slope=0, thick=12)
    level, thick = top_edge(flat.parts)
    assert level == 1.0 and thick < 0.1
    assert roof_kind(flat) == {RoofType.FLAT: 1.0}
    look = look_of([flat])
    assert look is not None and look.roof == RoofType.FLAT and look.roof_color is None
    # A gable seen from its long side is level too, but shows its roof.
    assert max(roof_kind(_photo(gable, slope=0, thick=80)).items(), key=lambda v: v[1])[0] == (
        RoofType.GABLE
    )
    # A low hip looks the same as a flat roof: there the model is believed.
    low = _photo({RoofType.HIP: 0.9, RoofType.GABLE: 0.1}, slope=0, thick=12)
    assert roof_kind(low)[RoofType.HIP] == pytest.approx(0.9)


def test_a_photo_of_a_room_says_nothing() -> None:
    room = np.full((400, 640), WALL)
    room[300:] = PHOTO_PARTS.index("object")
    assert not shows_a_house(room)
    assert look_of([PhotoSeen(room, np.zeros((400, 640, 3), np.float32), (0.2,) * 5)]) is None


def test_photos_are_found_beside_the_plans() -> None:
    page = np.zeros((300, 200), int)
    picture = SHEET_PARTS.index("picture")
    page[10:110, 10:190] = picture  # the photo
    page[150:210, 10:90] = picture  # a coloured plan the page reader takes for a picture
    page[250:255, 100:110] = picture  # an icon
    assert len(pictures_on(page)) == 2
    plan = (0.0, 0.45, 0.5, 0.75)
    assert pictures_on(page, [plan]) == [pytest.approx((0.05, 10 / 300, 0.95, 110 / 300))]


def test_the_roof_model_looks_at_the_house_only() -> None:
    shares = np.zeros((len(PHOTO_PARTS), 400, 640), np.float32)
    shares[SKY] = 1
    shares[:, 100:300, 200:500] = 0
    shares[WALL, 100:300, 200:500] = 1
    view = _house_view(shares, np.ones((400, 640, 3), np.float32))
    assert view.shape == (18, *ROOF_VIEW)
    house = view[WALL] > 0.5
    assert house.mean() > 0.5  # it fills the look
    assert not view[:, 0].any() or not view[:, :, 0].any()  # empty edges, not stretched


@pytest.mark.parametrize("roof", [RoofType.GABLE, RoofType.HIP, RoofType.SHED, RoofType.FLAT])
def test_two_floors_get_the_roof_and_colour_of_the_photo(roof: RoofType) -> None:
    page = _page(900002)
    assert page is not None
    reading, image, _ = page
    facts: dict[str, Any] = {"roof_type": roof, "facade_color": "#d4d2cc", "roof_color": "#353332"}
    building = reading.sheet.building.model_copy(update=facts)
    sheet = reading.sheet.model_copy(update={"building": building})
    reading = reading.model_copy(update={"sheet": sheet})
    result = service._from_reading(reading, image, ImportOptions(), PROJECT, "t", "own")
    assert result.can_import, result.issues
    model = result.model
    assert model is not None and len(model.levels) == 2  # the colour must not part the floors
    assert model.design is not None and model.design.facade_color is not None
    assert model.design.facade_color.hex == "#d4d2cc"
    roofs = [e for e in model.elements if isinstance(e, Roof)]
    assert roofs and {r.properties.roof_type for r in roofs} == {roof}
    outside = [
        e for e in model.elements if isinstance(e, Wall) and e.properties.wall_kind == "exterior"
    ]
    assert {w.properties.finish_right_color for w in outside} == {"#d4d2cc"}
