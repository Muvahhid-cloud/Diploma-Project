import io
from typing import Any

import pytest
from ezdxf.filemanagement import new as new_dxf

from app.modules.plan_import.adapters.dxf import DxfReadError, layer_hint, read_dxf
from app.modules.plan_import.domain.recognize import ImportedPlan, recognize
from tests.plan_import.drawings import sample_house
from tests.plan_import.drawings import to_dxf as _dxf


def _shape(plan: ImportedPlan) -> tuple[Any, Any, Any]:
    """Walls, openings and rooms independent of where the plan sits."""
    x0 = min(min(w.start[0], w.end[0]) for w in plan.walls)
    y0 = min(min(w.start[1], w.end[1]) for w in plan.walls)

    def rel(p: tuple[float, float]) -> tuple[float, float]:
        return (round(p[0] - x0, 3), round(p[1] - y0, 3))

    walls = sorted((rel(w.start), rel(w.end), w.thickness, w.exterior) for w in plan.walls)
    by_key = {w.key: (rel(w.start), rel(w.end)) for w in plan.walls}
    openings = sorted(
        (by_key[o.wall_key], o.kind, o.offset, o.width, o.hinge) for o in plan.openings
    )
    rooms = sorted((r.name, r.room_type) for r in plan.rooms)
    return walls, openings, rooms


def test_dxf_in_millimetres_far_from_the_origin_gives_the_same_plan() -> None:
    direct = recognize(sample_house())
    result = read_dxf(_dxf(sample_house()))
    assert result.unit == "mm" and result.notes == []
    plan = recognize(result.drawing)
    assert _shape(plan) == _shape(direct)
    assert plan.warnings == []
    # Moved to the origin: the outer face corner is at (0, 0), the wall axes at 0.15 m.
    assert min(min(w.start[0], w.end[0]) for w in plan.walls) == pytest.approx(0.15)


def test_unitless_file_is_read_as_millimetres_and_says_so() -> None:
    result = read_dxf(_dxf(sample_house(), units=0))
    assert result.unit == "mm"
    assert result.notes and "does not state its units" in result.notes[0]
    assert _shape(recognize(result.drawing)) == _shape(recognize(sample_house()))


def test_metres_and_unit_override() -> None:
    in_m = read_dxf(_dxf(sample_house(), units=6, scale=1.0))
    assert in_m.unit == "m"
    forced = read_dxf(_dxf(sample_house(), units=0, scale=1.0), unit="m")
    assert forced.unit == "m" and forced.notes == []
    assert _shape(recognize(forced.drawing)) == _shape(recognize(sample_house()))


def test_door_blocks_are_exploded_on_their_reference_layer() -> None:
    plan = recognize(read_dxf(_dxf(sample_house(), door_block=True)).drawing)
    assert sorted(o.kind for o in plan.openings) == ["door", "door", "window", "window"]
    assert "OPENING_WITHOUT_SYMBOL" not in {w.code for w in plan.warnings}


def test_a_window_layer_marks_windows_drawn_as_two_lines() -> None:
    doc = new_dxf("R2018")
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    wall = {"layer": "Стены"}  # Russian layer names are understood too
    # A 6 x 4 m box with 0.3 m walls; the south wall has a 1.2 m gap at x 2..3.2.
    for y, x0, x1 in ((-0.15, -0.15, 6.15), (0.15, 0.15, 5.85)):
        msp.add_line((x0, y), (2.0, y), dxfattribs=wall)
        msp.add_line((3.2, y), (x1, y), dxfattribs=wall)
    msp.add_line((-0.15, 4.15), (6.15, 4.15), dxfattribs=wall)
    msp.add_line((0.15, 3.85), (5.85, 3.85), dxfattribs=wall)
    for x, y0, y1 in (
        (-0.15, -0.15, 4.15),
        (0.15, 0.15, 3.85),
        (5.85, 0.15, 3.85),
        (6.15, -0.15, 4.15),
    ):
        msp.add_line((x, y0), (x, y1), dxfattribs=wall)
    # The window: only its two face lines, on a window layer.
    for y in (-0.15, 0.15):
        msp.add_line((2.0, y), (3.2, y), dxfattribs={"layer": "Окна"})
    msp.add_text("Kitchen", dxfattribs={"layer": "TEXT", "insert": (3.0, 2.0)})
    out = io.StringIO()
    doc.write(out)
    plan = recognize(read_dxf(out.getvalue().encode()).drawing)
    assert [(o.kind, o.width) for o in plan.openings] == [("window", 1.2)]


def test_layer_hints() -> None:
    assert layer_hint("A-WALL") == "wall"
    assert layer_hint("A-GLAZ") == "window"
    assert layer_hint("A-DOOR-SWING") == "door"
    assert layer_hint("A-FURN") == "other"
    assert layer_hint("Двери") == "door"
    assert layer_hint("0") is None


def test_not_a_dxf_file() -> None:
    with pytest.raises(DxfReadError):
        read_dxf(b"%PDF-1.7 definitely not a drawing")


def test_empty_drawing() -> None:
    doc = new_dxf("R2018")
    out = io.StringIO()
    doc.write(out)
    with pytest.raises(DxfReadError, match="no lines"):
        read_dxf(out.getvalue().encode())
