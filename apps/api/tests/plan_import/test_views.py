"""Six-view sheet of a model (S5, plan_import/domain/views.py): the PNG the AI compares with the
user's FRONT / REAR / LEFT / RIGHT / TOP / PERSPECTIVE picture. Checked on the reference shells
(data/fixtures/shells) by pixels: size, determinism, proportions, roof colour, silhouettes."""

import io
import json
import math
import uuid
from functools import cache
from pathlib import Path

import pytest
from PIL import Image

from app.modules.building.elements import Roof, Wall
from app.modules.building.geometry import to_absolute, wall_frame
from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification
from app.modules.layout.engine import generate_layout
from app.modules.plan_import.domain import views
from app.modules.plan_import.domain.views import render_sheet
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
PROFILE = rules_profile(DATA, "generic-residential@1")
MATERIALS = material_ids(DATA)
SHELLS = sorted((DATA / "fixtures/shells").glob("*.spec.json"))
COLORS: dict[str, str] = {
    m["id"]: m["color"]
    for m in json.loads((DATA / "materials/library.json").read_text("utf-8"))["materials"]
}
W, H = 1344, 756
PW, PH = W // 3, H // 2
GROUND_ROW = math.ceil(PH * views.GROUND_LINE - 0.5)
BACKGROUND = {views.SKY, views.GROUND, views.LAWN, views.GUTTER}
FRONT, REAR, LEFT, RIGHT, TOP, PERSPECTIVE = range(6)


@cache
def _model(name: str) -> BuildingModel:
    path = next(p for p in SHELLS if p.name.startswith(name))
    spec = BuildingSpecification.model_validate(json.loads(path.read_text("utf-8")))
    return generate_layout(
        spec, PROFILE, id_namespace=uuid.UUID(int=7), material_ids=MATERIALS
    ).model


@cache
def _sheet(name: str) -> Image.Image:
    return Image.open(io.BytesIO(render_sheet(_model(name), COLORS))).convert("RGB")


def _panel(img: Image.Image, index: int) -> Image.Image:
    x, y = (index % 3) * PW, (index // 3) * PH
    return img.crop((x + 3, y + 3, x + PW - 3, y + PH - 3))  # inside the gutters


def _house_rows(panel: Image.Image, below: int) -> dict[int, list[int]]:
    """Columns of house (non-background) pixels per row, rows above `below` only (no label)."""
    px = panel.load()
    assert px is not None
    rows: dict[int, list[int]] = {}
    for j in range(min(below, panel.height)):
        cols = [i for i in range(panel.width) if px[i, j] not in BACKGROUND]
        if cols:
            rows[j] = cols
    return rows


def _has_shade_of(panel: Image.Image, hex_color: str, minimum: int = 50) -> bool:
    """True when at least `minimum` pixels are the colour, lit or shaded (a multiple of it)."""
    c = views._rgb(hex_color)
    count = 0
    data = panel.tobytes()
    for o in range(0, len(data), 3):
        p = (data[o], data[o + 1], data[o + 2])
        k = p[0] / c[0]
        if views.AMBIENT - 0.02 <= k <= 1.0 and all(abs(p[i] - c[i] * k) <= 3 for i in range(3)):
            count += 1
    return count >= minimum


def test_sheet_is_a_png_of_the_requested_size() -> None:
    img = _sheet("01")
    assert img.size == (W, H)
    small = Image.open(io.BytesIO(render_sheet(_model("01"), COLORS, width=672, height=378)))
    assert small.format == "PNG"
    assert small.size == (672, 378)


def test_same_model_and_colours_give_the_same_bytes() -> None:
    model = _model("07")
    assert render_sheet(model, COLORS) == render_sheet(model, COLORS)


def test_unknown_materials_are_drawn_grey() -> None:
    img = Image.open(io.BytesIO(render_sheet(_model("01"), {}))).convert("RGB")
    assert _has_shade_of(_panel(img, FRONT), views.GREY, minimum=1000)


@pytest.mark.parametrize("path", SHELLS, ids=[p.name.split(".")[0] for p in SHELLS])
def test_every_panel_shows_the_house(path: Path) -> None:
    img = _sheet(path.name[:2])
    for index in range(6):
        below = GROUND_ROW - 3 if index < TOP else int(PH * (1 - views.LABEL_SPACE))
        rows = _house_rows(_panel(img, index), below)
        assert sum(len(c) for c in rows.values()) > 2000, index


def test_gable_house_front_has_the_model_proportions_and_the_roof_colour() -> None:
    model = _model("01")
    # Expected size of the front view, measured on the model: the widest roof or wall along x,
    # and the ridge of the main gable above the ground.
    xs: list[float] = []
    for el in model.elements:
        if isinstance(el, Roof):
            xs += [p[0] for p in to_absolute(el.properties.outline, el.position, el.rotation)]
        elif isinstance(el, Wall):
            xs += [p[0] for p in wall_frame(el).footprint()]
    main = next(el for el in model.elements if isinstance(el, Roof) and el.properties.role is None)
    outline = to_absolute(main.properties.outline, main.position, main.rotation)
    depth = max(p[1] for p in outline) - min(p[1] for p in outline)
    level = {lv.id: lv.elevation for lv in model.levels}[main.level_id]  # type: ignore[index]
    ridge = level + main.position.z + depth / 2 * math.tan(math.radians(main.properties.pitch_deg))
    expected = ridge / (max(xs) - min(xs))

    front = _panel(_sheet("01"), FRONT)
    rows = _house_rows(front, GROUND_ROW - 3)
    top = min(rows)
    left = min(min(c) for c in rows.values())
    right = max(max(c) for c in rows.values())
    measured = (GROUND_ROW - 3 - top) / (right - left + 1)
    assert measured == pytest.approx(expected, rel=0.08)

    roof = COLORS[main.material_id or ""]
    assert _has_shade_of(front, roof)
    assert _has_shade_of(_panel(_sheet("01"), TOP), roof, minimum=5000)
    # the gable triangle: the side views narrow to the ridge
    side = _house_rows(_panel(_sheet("01"), LEFT), GROUND_ROW - 3)
    first = min(side)
    assert len(side[first + 2]) < 0.2 * len(side[GROUND_ROW - 30])


def _width(rows: dict[int, list[int]], j: int) -> int:
    cols = rows.get(j, [])
    return max(cols) - min(cols) + 1 if cols else 0


def test_cantilever_upper_storey_is_wider_than_the_ground_storey_from_the_side() -> None:
    # 05: the upper volume is 10 m deep and starts at y = 0, the ground volume 8 m from y = 2:
    # the upper storey projects 2 m over the front, seen from both sides.
    for index in (LEFT, RIGHT):
        rows = _house_rows(_panel(_sheet("05"), index), GROUND_ROW - 3)
        top = min(rows)
        lower = GROUND_ROW - 3 - round(0.2 * (GROUND_ROW - 3 - top))
        upper = GROUND_ROW - 3 - round(0.55 * (GROUND_ROW - 3 - top))
        assert _width(rows, upper) > 1.15 * _width(rows, lower), index
    # from the front both storeys are equally wide
    front = _house_rows(_panel(_sheet("05"), FRONT), GROUND_ROW - 3)
    top = min(front)
    lower = GROUND_ROW - 3 - round(0.2 * (GROUND_ROW - 3 - top))
    upper = GROUND_ROW - 3 - round(0.55 * (GROUND_ROW - 3 - top))
    assert _width(front, upper) == pytest.approx(_width(front, lower), rel=0.05)


def test_elevations_share_one_scale() -> None:
    # 01 is 11 m wide and 8.5 m deep (walls): the front silhouette is wider than the side one
    # by about that ratio (roofs and bands add the same overhang to both).
    img = _sheet("01")
    widths = []
    for index in (FRONT, LEFT):
        rows = _house_rows(_panel(img, index), GROUND_ROW - 3)
        widths.append(_width(rows, GROUND_ROW - 10))
    assert widths[0] / widths[1] == pytest.approx(11.3 / 8.8, rel=0.05)
