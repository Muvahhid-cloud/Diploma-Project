"""Several floor plans of one house become one house (docs/recognizer.md)."""

import io
import uuid
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image
from shapely.geometry import LineString, Polygon
from shapely.geometry import box as shapely_box

from app.modules.building.elements import Door, Railing, Roof, Room, Slab, Stair, Wall
from app.modules.building.geometry import railing_line, stair_region, to_absolute, wall_frame
from app.modules.building.validation import validate_model
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.plan_import import service
from app.modules.plan_import.adapters.image import PlanImage
from app.modules.plan_import.domain.fit import FitConfig, _on_lines
from app.modules.plan_import.domain.own_reading import one_scale, plan_of, reading_of, wall_config
from app.modules.plan_import.domain.reading import Box
from app.modules.plan_import.domain.sheet import ImportReading, SheetPlan
from app.modules.plan_import.domain.stack import PlanShape, line_up, outline_of
from app.modules.plan_import.schemas import ImportOptions
from evals.recognizer import plans

PROJECT: Any = SimpleNamespace(id=uuid.UUID(int=21), rules_profile_id="generic-residential@1")


def _storey(house: Any, level: uuid.UUID) -> np.ndarray:
    """The names of a storey's pixels at 50 pixels a metre (the program draws each at its own)."""
    named = plans.plan_picture(house, level, 1)[1]
    parts = np.asarray(named).astype(int)
    ys, xs = np.nonzero((parts > 0) & (parts < 6))  # the house, without its terraces
    ends = [
        p
        for e in house.elements
        if isinstance(e, Wall) and e.level_id == level and e.properties.wall_kind == "exterior"
        for p in wall_frame(e).footprint()
    ]
    long = max(max(p[i] for p in ends) - min(p[i] for p in ends) for i in (0, 1))
    k = 50 * long / max(np.ptp(ys) + 1, np.ptp(xs) + 1)
    size = (round(named.width * k), round(named.height * k))
    parts = np.asarray(named.resize(size, Image.Resampling.NEAREST)).astype(int)
    return np.where(parts < 7, parts, 0)


def _page(seed: int) -> tuple[ImportReading, PlanImage, Any] | None:
    """The two storeys of a drawn house side by side on a page, read without a mistake."""
    house = plans.random_plan_house(seed)
    if house is None or len(house.levels) != 2:
        return None
    parts = [_storey(house, level.id) for level in house.levels]
    high, wide = max(p.shape[0] for p in parts), sum(p.shape[1] for p in parts)
    out, x = [], 0
    for n, p in enumerate(parts, 1):
        full = np.zeros((high, p.shape[1]), int)
        full[: p.shape[0]] = p
        crop = Box(x0=x / wide, y0=0, x1=(x + p.shape[1]) / wide, y1=1)
        out.append(plan_of(full, None, view=f"V{n}", crop=crop))
        x += p.shape[1]
    png = io.BytesIO()
    Image.new("RGB", (wide, high), "white").save(png, "PNG")
    reading = reading_of(one_scale(out, {}), {"V1": 0, "V2": 1})
    return reading, PlanImage(png.getvalue(), wide, high), house


@pytest.fixture(scope="module")
def pages() -> list[tuple[ImportReading, PlanImage, Any]]:
    found = [p for seed in (900002, 900005, 900011, 900020) if (p := _page(seed)) is not None]
    assert len(found) == 4  # houses with a lower part beside the upper storey
    return found


def _built(reading: ImportReading, image: PlanImage, plan: str | None = None) -> Any:
    options = ImportOptions(plan=plan)
    return service._from_reading(reading, image, options, PROJECT, "t", "own")


def test_two_plans_become_one_house(pages: list[tuple[ImportReading, PlanImage, Any]]) -> None:
    stairs = 0
    for reading, image, _ in pages:
        again = ImportReading.model_validate_json(reading.model_dump_json())
        result = _built(again, image)
        model = result.model
        assert result.can_import, result.issues
        assert len(model.levels) == 2, result.sheet.applied
        for level, plan in zip(model.levels, reading.plans, strict=True):
            rooms = [e for e in model.elements if isinstance(e, Room) and e.level_id == level.id]
            assert abs(len(rooms) - len(plan.reading.rooms)) <= 1
        upper = model.levels[1].id
        assert any(isinstance(e, Slab) and e.level_id == upper for e in model.elements)
        assert any(isinstance(e, Roof) and e.level_id == upper for e in model.elements)
        kinds = {
            e.properties.door_kind
            for e in model.elements
            if isinstance(e, Door) and e.level_id == upper
        }
        assert not kinds & {"entrance", "garage"}  # nobody walks out of an upper front door
        stairs += sum(isinstance(e, Stair) for e in model.elements)
    assert stairs == len(pages)


def test_the_floors_stand_on_each_other(pages: list[tuple[ImportReading, PlanImage, Any]]) -> None:
    for reading, image, _ in pages:
        model = _built(reading, image).model
        shapes = [
            outline_of(
                [
                    to_absolute(e.properties.boundary, e.position, e.rotation)
                    for e in model.elements
                    if isinstance(e, Room) and e.level_id == level.id
                ]
            )
            for level in model.levels
        ]
        assert shapes[0] is not None and shapes[1] is not None
        assert shapes[1].difference(shapes[0]).area < 0.1 * shapes[1].area


def test_an_upper_plan_can_still_be_built_alone(
    pages: list[tuple[ImportReading, PlanImage, Any]],
) -> None:
    reading, image, _ = pages[0]
    assert len(_built(reading, image, "V2").model.levels) == 1
    assert len(_built(reading, image, "V1").model.levels) == 2


def test_the_same_page_gives_the_same_house(
    pages: list[tuple[ImportReading, PlanImage, Any]],
) -> None:
    reading, image, _ = pages[1]
    assert _built(reading, image).model == _built(reading, image).model


def test_the_stair_opening_is_over_the_stair(
    pages: list[tuple[ImportReading, PlanImage, Any]],
) -> None:
    for reading, image, _ in pages:
        model = _built(reading, image).model
        for stair in (e for e in model.elements if isinstance(e, Stair)):
            slab = next(
                e
                for e in model.elements
                if isinstance(e, Slab) and e.level_id == stair.properties.to_level_id
            )
            [hole] = slab.properties.holes
            opening = Polygon(to_absolute(hole, slab.position, slab.rotation))
            assert opening.symmetric_difference(Polygon(stair_region(stair))).area < 0.02


# --- laying one plan over the other -------------------------------------------------------------

L_SHAPE = Polygon([(0, 0), (12, 0), (12, 6), (8, 6), (8, 10), (0, 10)])


def test_facades_and_stair_decide_where_the_upper_plan_stands() -> None:
    upper = PlanShape(shapely_box(3, 2, 11, 12), ((5, 4, 7, 7),))
    assert line_up(upper, PlanShape(L_SHAPE, ((2, 2, 4, 5),))) == pytest.approx((-3, -2))


def test_the_page_decides_between_equal_places() -> None:
    """A small upper floor could stand on either end of a long house."""
    long, small = PlanShape(shapely_box(0, 0, 20, 6)), PlanShape(shapely_box(0, 0, 8, 6))
    assert line_up(small, long, (12, None))[0] == pytest.approx(12)
    assert line_up(small, long, (0, None))[0] == pytest.approx(0)


def test_walls_move_onto_facades_but_never_past_each_other() -> None:
    cfg = FitConfig()
    assert _on_lines({0.1: 0.2, 0.9: 9.7}, [0.0, 10.0], cfg) == {0.1: 0.0, 0.9: 10.0}
    assert _on_lines({0.1: 0.0, 0.2: 0.35}, [0.3], cfg) == {0.1: 0.0, 0.2: 0.3}
    assert _on_lines({0.1: 1.0, 0.2: 1.6}, [1.4], cfg) == {0.1: 1.0, 0.2: 1.4}
    assert _on_lines({0.1: 3.0}, [4.0], cfg) == {0.1: 3.0}  # too far: another wall


# --- one scale ----------------------------------------------------------------------------------


def test_plans_of_a_page_share_one_scale(
    pages: list[tuple[ImportReading, PlanImage, Any]],
) -> None:
    a, b = pages[0][0].plans
    wrong = [a.model_copy(update={"width_m": 10.0}), b.model_copy(update={"width_m": 19.0})]

    def page(p: SheetPlan) -> float:
        assert p.width_m is not None
        return p.width_m / (p.crop.x1 - p.crop.x0)

    guessed = one_scale(wrong, {})
    assert page(guessed[0]) == pytest.approx(page(guessed[1]))
    sure = one_scale(wrong, {"V1": 5})  # room areas are written on the first plan
    assert sure[0].width_m == pytest.approx(10.0)
    assert page(sure[1]) == pytest.approx(page(sure[0]))


def test_a_lower_part_without_a_storey_above_gets_its_own_roof(
    pages: list[tuple[ImportReading, PlanImage, Any]],
) -> None:
    for reading, image, _ in pages:
        result = _built(reading, image)
        assert not any("no walls to bear on" in a for a in result.sheet.applied)
        roofs = [e for e in result.model.elements if isinstance(e, Roof)]
        carried = {
            r.target_id
            for e in result.model.elements
            if isinstance(e, Wall)
            for r in e.relationships
            if r.kind == "supports"
        }
        assert all(r.id in carried for r in roofs)


# --- the stair and its opening ------------------------------------------------------------------


def test_open_sides_of_the_stair_opening_get_a_railing(
    pages: list[tuple[ImportReading, PlanImage, Any]],
) -> None:
    seen = 0
    for reading, image, _ in pages:
        model = _built(reading, image).model
        [stair] = [e for e in model.elements if isinstance(e, Stair)]
        upper = stair.properties.to_level_id
        c = stair_region(stair)
        hole = Polygon(c)
        rails = [e for e in model.elements if isinstance(e, Railing) and e.level_id == upper]
        walls = [
            Polygon(wall_frame(e).footprint()).buffer(0.13)
            for e in model.elements
            if isinstance(e, Wall) and e.level_id == upper
        ]
        lines = [LineString(railing_line(e)) for e in rails]
        assert all(line.intersection(hole).length < 0.01 for line in lines)
        if stair.dimensions.landing_depth is None:
            come = LineString([c[1], c[2]])
        else:
            side = LineString([c[3], c[0]])
            come = LineString([c[3], side.interpolate(stair.dimensions.width).coords[0]])
        assert all(line.intersection(come.buffer(0.05)).length < 0.1 for line in lines)
        open_ = hole.boundary.difference(come.buffer(0.01))
        for closed in [*walls, *(line.buffer(0.05) for line in lines)]:
            open_ = open_.difference(closed)
        parts = getattr(open_, "geoms", [open_])
        assert all(part.length < 0.3 for part in parts)  # nowhere to fall down
        seen += len(rails)
    assert seen


def _drawn(hall: float, *, hole: bool = False) -> np.ndarray:
    """A 10 x 8 m storey at 50 pixels a metre: a stair hall `hall` m wide and 4 m long between
    two rooms. With `hole`, some of the stair is mistaken for a terrace."""
    k = 50
    parts = np.zeros((10 * k, 12 * k), int)

    def put(x0: float, y0: float, x1: float, y1: float, name: int) -> None:
        parts[
            round((y0 + 1) * k) : round((y1 + 1) * k), round((x0 + 1) * k) : round((x1 + 1) * k)
        ] = name

    a, b, t = 4.0, 4.0 + hall, 0.12
    put(0, 0, 10, 8, 2)
    put(0.3, 0.3, a - t, 7.7, 1)
    put(b + t, 0.3, 9.7, 7.7, 1)
    put(a, 0.3, b, 4.3, 1)
    put(a, 4.3 + t, b, 7.7, 1)
    put(a - t, 3.3, a, 4.2, 4)
    put(b, 5.2, b + t, 6.1, 4)
    put(a - t, 5.2, a, 6.1, 4)
    put(1.5, 0, 3, 0.3, 3)
    put(7, 0, 8.5, 0.3, 3)
    put(1.5, 7.7, 2.4, 8, 4)
    put(a, 0.6, b, 3.0, 5)
    if hole:
        put(a + 0.3, 1.0, b - 0.3, 2.0, 6)
    return parts


def _two_floors(parts: np.ndarray) -> Any:
    high, wide = parts.shape
    plans_ = [
        plan_of(parts, None, view=f"V{n + 1}", crop=Box(x0=n / 2, y0=0, x1=(n + 1) / 2, y1=1))
        for n in (0, 1)
    ]
    plans_ = [p.model_copy(update={"width_m": wide / 50}) for p in plans_]
    png = io.BytesIO()
    Image.new("RGB", (2 * wide, high), "white").save(png, "PNG")
    reading = reading_of(plans_, {"V1": 0, "V2": 1})
    return _built(reading, PlanImage(png.getvalue(), 2 * wide, high))


def test_a_stair_drawn_narrow_is_built_narrow_and_named() -> None:
    result = _two_floors(_drawn(1.72))
    [stair] = [e for e in result.model.elements if isinstance(e, Stair)]
    assert 0.7 <= stair.dimensions.width < 0.9
    assert any("m wide, as there is room" in a for a in result.sheet.applied)
    assert "RULE_STAIR_WIDTH" in {i.code for i in result.issues}


def test_a_stair_with_room_keeps_the_usual_width() -> None:
    result = _two_floors(_drawn(2.2))
    [stair] = [e for e in result.model.elements if isinstance(e, Stair)]
    assert stair.dimensions.width >= 0.9


def test_stripes_taken_for_a_terrace_cut_nothing_out_of_the_house() -> None:
    whole, holed = (_two_floors(_drawn(2.2, hole=h)).model for h in (False, True))
    areas = [
        sum(
            Polygon([(q.x, q.y) for q in e.properties.boundary]).area
            for e in m.elements
            if isinstance(e, Room)
        )
        for m in (whole, holed)
    ]
    assert areas[1] == pytest.approx(areas[0], abs=0.3)
    assert any(isinstance(e, Stair) for e in holed.elements)


# --- size and walls of a plan -------------------------------------------------------------------


def test_outer_walls_are_as_thick_as_drawn() -> None:
    plan = plan_of(_drawn(2.2), None, view="V1", crop=Box(x0=0, y0=0, x1=1, y1=1))
    plan = plan.model_copy(update={"width_m": 12.0})
    assert plan.outer_wall is not None
    assert plan.outer_wall * 12 == pytest.approx(0.3, abs=0.03)
    thick = plan.model_copy(update={"outer_wall": 0.42 / 12})
    assert wall_config([thick], 0.2, 0.6, DEFAULT_CONFIG).exterior_wall_thickness == 0.42
    for odd in (0.1, 0.7):  # outside the rules' range: a mistake
        wrong = plan.model_copy(update={"outer_wall": odd / 12})
        assert wall_config([wrong], 0.2, 0.6, DEFAULT_CONFIG) == DEFAULT_CONFIG


def test_a_plan_that_fails_at_its_size_is_tried_a_little_larger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = plan_of(_drawn(2.2), None, view="V1", crop=Box(x0=0, y0=0, x1=1, y1=1))
    plan = plan.model_copy(update={"width_m": 12.0})
    image = PlanImage(b"", 600, 500)
    right = validate_model
    calls: list[int] = []

    def fails_once(model: Any, **more: Any) -> Any:
        calls.append(1)
        return [SimpleNamespace(severity="error")] if len(calls) == 1 else right(model, **more)

    assert service._fitted_plan(plan, image, None, PROJECT, DEFAULT_CONFIG)[2].width_m == 12.0
    monkeypatch.setattr(service, "validate_model", fails_once)
    used = service._fitted_plan(plan, image, None, PROJECT, DEFAULT_CONFIG)[2]
    assert used.width_m == pytest.approx(12.36)
