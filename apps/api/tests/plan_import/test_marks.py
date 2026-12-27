"""Sizes measured from marks on the pictures (decision 26, plan-import.md §6.17): marks drawn
from a known house give that house back, whatever sizes the reading guessed."""

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.modules.building.specification import Shell
from app.modules.plan_import.domain.marks import (
    Measured,
    PictureMarks,
    measure_shell,
    on_sheet,
)
from app.modules.plan_import.domain.reading import Box

F2F, SLAB, WALL, ASPECT = 3.0, 0.2, 2.8, 16 / 9
#: Metres per image height and the left/ground position of each view's panel.
PANELS = {"front": (30.0, 0.02, 0.45), "rear": (27.0, 0.52, 0.45), "left": (33.0, 0.02, 0.95),
          "right": (25.0, 0.52, 0.95)}  # fmt: skip


def shell(**main: Any) -> dict[str, Any]:
    return {
        "volumes": [
            {"key": "main", "x_m": 0, "y_m": 0, "width_m": 9, "depth_m": 9, "storeys": 2,
             "roof": {"type": "gable", "ridge": "along_street", "pitch_deg": 25}, **main},
            {"key": "garage", "x_m": 9, "y_m": 2, "width_m": 4, "depth_m": 6, "garage": True,
             "roof": {"type": "flat"}},
        ]
    }  # fmt: skip


#: The real house: main 12 x 8 m, garage 5 x 6 m set back 1.5 m; roof rise 4 m.
TRUE = {"main": ((0, 12), (0, 8), 5.8, 9.8), "garage": ((12, 17), (1.5, 7.5), 2.8, 3.2)}


def mark(facade: str, true: dict[str, Any] = TRUE, **more: Any) -> dict[str, Any]:
    k, left, ground = PANELS[facade]
    x1 = max(t[0][1] for t in true.values())
    y1 = max(t[1][1] for t in true.values())

    def across(x: float) -> float:
        return left + x / k / ASPECT

    boxes = []
    for key, (xs, ys, eaves, top) in true.items():
        a, b = {"front": xs, "rear": (x1 - xs[1], x1 - xs[0]), "right": ys,
                "left": (y1 - ys[1], y1 - ys[0])}[facade]  # fmt: skip
        boxes.append({"volume": key, "x0": across(a), "x1": across(b),
                      "eaves_y": ground - eaves / k, "top_y": ground - top / k})  # fmt: skip
    return {"facade": facade, "ground_y": ground, "boxes": boxes, **more}


def measure(raw: dict[str, Any], *views: dict[str, Any]) -> Measured:
    return measure_shell(
        Shell.model_validate(raw),
        PictureMarks.model_validate({"views": list(views)}),
        aspect=ASPECT,
        storey_height=F2F,
        slab=SLAB,
    )


def boxes(m: Measured) -> dict[str, tuple[float, ...]]:
    return {v.key: (v.x_m, v.y_m, v.width_m, v.depth_m) for v in m.shell.volumes}


def test_marks_on_all_views_give_the_real_sizes() -> None:
    m = measure(shell(), *(mark(f) for f in PANELS))
    got = boxes(m)
    assert got["main"] == pytest.approx((0, 0, 12, 8), abs=0.02)
    assert got["garage"] == pytest.approx((12, 1.5, 5, 6), abs=0.02)
    # The gable ends face left and right: 3.75 m rise over 4 m.
    assert m.shell.volumes[0].roof.pitch_deg == pytest.approx(43.2, abs=0.3)
    assert "12.0 x 8.0 m (read by eye: 9.0 x 9.0 m)" in m.notes[0]


@pytest.mark.parametrize("facade", ["front", "rear"])
def test_an_axis_no_view_shows_keeps_the_readings_proportions(facade: str) -> None:
    got = boxes(measure(shell(), mark(facade)))
    assert got["main"][2] == pytest.approx(12, abs=0.02)
    # Widths were read a third (main) and a quarter (garage) too small: depths grow alike.
    assert got["main"][3] == pytest.approx(9 * (12 / 9 + 5 / 4) / 2, abs=0.05)
    assert got["garage"][0] == pytest.approx(12, abs=0.02)


def test_parts_the_user_placed_keep_their_sizes_and_still_get_their_openings() -> None:
    window = {"kind": "window", "x0": 0.05, "x1": 0.07, "y0": 0.3, "y1": 0.34}
    m = measure_shell(
        Shell.model_validate(shell()),
        PictureMarks.model_validate(
            {"views": [mark("front", openings=[window]), mark("left")], "placed": True}
        ),
        aspect=ASPECT,
        storey_height=F2F,
        slab=SLAB,
    )
    assert boxes(m) == {"main": (0, 0, 9, 9), "garage": (9, 2, 4, 6)}
    assert [o.volume for o in m.shell.openings] == ["main"]
    assert not any("measured on" in n for n in m.notes)


def test_a_hidden_box_moves_with_the_wall_it_touches() -> None:
    only_main = {"main": TRUE["main"]}
    got = boxes(measure(shell(), mark("front", only_main)))
    assert got["garage"][0] == pytest.approx(12, abs=0.02)
    assert got["garage"][2] == pytest.approx(4 * 12 / 9, abs=0.05)


def test_low_eaves_are_measured_with_the_dormer_wall_as_ruler() -> None:
    raw = shell(roof={"type": "gable", "ridge": "along_street", "pitch_deg": 40, "eaves_m": 1.0})
    raw["volumes"] = raw["volumes"][:1]
    raw["gables"] = [{"volume": "main", "facade": "front", "center": 0.5, "width_m": 3}]
    k, left, ground = PANELS["front"]
    true = {"main": ((0, 12), (0, 8), 3.5, 9.0)}
    gable = {"volume": "main", "x0": left + 2 / k / ASPECT, "x1": left + 7 / k / ASPECT,
             "eaves_y": ground - 5.8 / k, "top_y": ground - 8.05 / k}  # fmt: skip
    m = measure(raw, mark("front", true, gables=[gable]))
    v, g = m.shell.volumes[0], m.shell.gables[0]
    assert v.width_m == pytest.approx(12, abs=0.02)
    assert v.roof.eaves_m == pytest.approx(0.5, abs=0.02)
    assert g.width_m == pytest.approx(5, abs=0.02)
    assert g.center == pytest.approx(4.5 / 12, abs=0.002)
    assert g.pitch_deg == pytest.approx(38.7, abs=0.3)


def test_openings_land_on_the_right_box_storey_and_side() -> None:
    k, left, ground = PANELS["rear"]

    def at(x0: float, x1: float, z0: float, z1: float, kind: str = "window") -> dict[str, Any]:
        return {"kind": kind, "x0": left + x0 / k / ASPECT, "x1": left + x1 / k / ASPECT,
                "y0": ground - z1 / k, "y1": ground - z0 / k}  # fmt: skip

    # The rear shows the garage at the left (0-5 m), the main box from 5 to 17 m.
    marks = mark("rear", openings=[at(6, 8, 3.9, 5.2), at(10, 13, 0, 2.2, "glass_door"),
                                   at(1, 2, 1, 2), at(1, 4, 0, 2.2, "garage_door")])  # fmt: skip
    found = measure(shell(), marks).shell.openings
    assert [(o.volume, o.storey, o.kind) for o in found] == [
        ("main", 1, "window"),
        ("main", 0, "glass_door"),
        ("garage", 0, "window"),
    ]
    assert found[0].center == pytest.approx(2 / 12, abs=0.002)
    assert (found[0].width_m, found[0].height_m, found[0].sill_m) == pytest.approx(
        (2.0, 1.3, 0.9), abs=0.02
    )


def test_an_angled_view_gives_openings_but_never_sizes() -> None:
    k, left, ground = PANELS["front"]
    window = {"kind": "window", "volume": "main", "x0": left + 1 / k / ASPECT,
              "x1": left + 4 / k / ASPECT, "y0": ground - 2 / k, "y1": ground - 1 / k}  # fmt: skip
    m = measure(shell(), mark("front", straight=False, openings=[window]))
    assert boxes(m)["main"] == (0, 0, 9, 9)
    assert m.shell.openings[0].width_m == pytest.approx(3 / 12 * 9, abs=0.02)


def test_an_unbelievable_view_is_left_out_with_the_reason() -> None:
    marks = mark("front")
    for b in marks["boxes"]:  # eaves marked almost on the ground
        b["eaves_y"] = marks["ground_y"] - 0.02
    m = measure(shell(), marks)
    assert boxes(m)["main"] == (0, 0, 9, 9)
    assert any("not measured" in n for n in m.notes)


def test_a_bad_mark_is_left_out_not_the_view() -> None:
    bad = {"kind": "window", "x0": 0.4, "x1": 0.3, "y0": 0, "y1": 1}
    good = {"kind": "window", "x0": 0.1, "x1": 0.2, "y0": 0.2, "y1": 0.3}
    marks = mark("front", openings=[bad, good])
    marks["boxes"].append({"volume": "x", "x0": 0.2})
    view = PictureMarks.model_validate({"views": [marks]}).views[0]
    assert len(view.boxes) == 2 and len(view.openings) == 1


def test_marks_on_the_0_1000_grid_mean_the_same_as_fractions() -> None:
    def grid(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: grid(v) for k, v in node.items()}
        if isinstance(node, list):
            return [grid(v) for v in node]
        return node * 1000 if isinstance(node, float) else node

    assert boxes(measure(shell(), grid(mark("front")))) == boxes(measure(shell(), mark("front")))


def test_marks_that_are_all_unusable_are_an_error_not_an_empty_view() -> None:
    marks = mark("front")
    for b in marks["boxes"]:
        b["x0"], b["x1"] = b["x1"], b["x0"]
    with pytest.raises(ValueError, match="none of the boxes"):
        PictureMarks.model_validate({"views": [marks]})


def test_one_wrong_eaves_line_is_outvoted_by_the_other_views() -> None:
    """Regression (picture 11): the front's eaves were marked at the porch roof, a storey low."""
    views = [mark(f) for f in PANELS]
    k, _, ground = PANELS["front"]
    for b in views[0]["boxes"]:
        b["eaves_y"] = ground - 2.9 / k
    assert boxes(measure(shell(), *views))["main"] == pytest.approx((0, 0, 12, 8), abs=0.3)


def test_doors_help_to_find_a_roof_that_comes_down_low() -> None:
    """Picture 01: read as two full storeys, but the eaves are at the ground storey's ceiling
    and the upper windows stand above them in dormers."""
    raw = shell()
    raw["volumes"] = raw["volumes"][:1]
    k, left, ground = PANELS["front"]

    def at(x0: float, x1: float, z0: float, z1: float, kind: str) -> dict[str, Any]:
        return {"kind": kind, "x0": left + x0 / k / ASPECT, "x1": left + x1 / k / ASPECT,
                "y0": ground - z1 / k, "y1": ground - z0 / k}  # fmt: skip

    true = {"main": ((0, 12), (0, 8), 3.4, 8.0)}
    parts = [at(1, 2, 0, 2.2, "entrance"), at(4, 6, 0, 2.2, "glass_door"),
             at(8, 10, 0, 2.2, "garage_door"), at(4, 6, 4, 5.3, "window")]  # fmt: skip
    m = measure(raw, mark("front", true, openings=parts))
    v = m.shell.volumes[0]
    assert v.width_m == pytest.approx(12, abs=0.05)
    assert v.roof.eaves_m == pytest.approx(0.4, abs=0.03)
    assert any("partly inside the roof" in n for n in m.notes)


def test_a_box_partly_hidden_on_one_side_keeps_its_full_size() -> None:
    rear = mark("rear")
    rear["boxes"][0]["x1"] = (rear["boxes"][0]["x0"] + rear["boxes"][0]["x1"]) / 2
    assert boxes(measure(shell(), mark("front"), rear))["main"][2] == pytest.approx(12, abs=0.05)


def test_marks_on_a_cropped_view_are_placed_on_the_sheet() -> None:
    view = PictureMarks.model_validate({"views": [mark("front")]}).views[0]
    moved = on_sheet(view, Box(x0=0.5, y0=0.5, x1=1, y1=0.75))
    assert moved.ground_y == pytest.approx(0.5 + 0.45 / 4)
    assert moved.boxes[0].x0 == pytest.approx(0.5 + view.boxes[0].x0 / 2)


@settings(max_examples=150, deadline=None)
@given(rng=st.randoms(use_true_random=False))
def test_any_marks_give_a_valid_shell_without_overlaps(rng: Any) -> None:
    def view(facade: str) -> dict[str, Any]:
        def span() -> dict[str, Any]:
            a = rng.uniform(0, 0.98)
            b = rng.uniform(a + 0.01, 1)
            top, eaves = sorted((rng.random(), rng.random()))
            return {"x0": a, "x1": b, "eaves_y": eaves, "top_y": top}

        return {"facade": facade, "straight": rng.random() < 0.9, "ground_y": rng.random(),
                "boxes": [{"volume": k, **span()} for k in ("main", "garage", "nobody")],
                "gables": [{"volume": "main", **span()}]}  # fmt: skip

    raw = shell()
    raw["gables"] = [{"volume": "main", "facade": "front", "width_m": 3}]
    m = measure(raw, *(view(f) for f in PANELS))
    a, b = m.shell.volumes
    assert min(a.width_m, a.depth_m, b.width_m, b.depth_m) >= 0.6
    dx = min(a.x_m + a.width_m, b.x_m + b.width_m) - max(a.x_m, b.x_m)
    dy = min(a.y_m + a.depth_m, b.y_m + b.depth_m) - max(a.y_m, b.y_m)
    assert dx < 0.02 or dy < 0.02


# --- a garage under the house, the porch's gable, blank walls (§6.21) ---


def _under(door: float, *, own_roof: bool = True) -> dict[str, Any]:
    """The front of a 12 m house whose garage runs from x = 8 to 14, its door from `door`."""
    true = {
        "main": ((0, 12), (0, 8), 5.8, 9.8),
        "garage": ((8, 14), (0, 6), 2.8, 4.0 if own_roof else 9.8),
    }
    m = mark("front", true)
    if not own_roof:
        m["boxes"][1]["eaves_y"] = m["boxes"][0]["eaves_y"]
    k, left, ground = PANELS["front"]
    m["openings"] = [
        {"kind": "garage_door", "volume": "garage", "x0": left + door / k / ASPECT,
         "x1": left + (door + 4) / k / ASPECT, "y0": ground - 2.3 / k, "y1": ground}
    ]  # fmt: skip
    return m


def test_a_garage_whose_door_starts_inside_the_house_front_reaches_under_it() -> None:
    m = measure(shell(), _under(9.0))
    x, y, width, _ = boxes(m)["garage"]
    assert (x, x + width) == pytest.approx((8, 14), abs=0.1)
    assert y < boxes(m)["main"][1]  # its own roof shows below the windows: it stands forward
    door = next(o for o in m.shell.openings if o.kind == "garage_door")
    assert x + door.center * width == pytest.approx(11, abs=0.1)
    assert door.width_m == pytest.approx(4, abs=0.1)
    flush = measure(shell(), _under(9.0, own_roof=False))
    assert boxes(flush)["garage"][1] == boxes(flush)["main"][1]


def test_a_garage_beside_the_house_stays_beside_it() -> None:
    m = measure(shell(), mark("front"))
    main, garage = boxes(m)["main"], boxes(m)["garage"]
    assert garage[0] == pytest.approx(main[0] + main[2], abs=0.05)


def test_a_gable_below_the_eaves_is_the_porchs() -> None:
    k, left, ground = PANELS["front"]
    raw = {**shell(), "gables": [{"volume": "main", "facade": "front", "width_m": 3}]}

    def gable(eaves: float, top: float) -> dict[str, Any]:
        return {"volume": "main", "x0": left + 4 / k / ASPECT, "x1": left + 7 / k / ASPECT,
                "eaves_y": ground - eaves / k, "top_y": ground - top / k}  # fmt: skip

    assert measure(raw, mark("front", gables=[gable(3.0, 4.2)])).shell.gables == []
    assert len(measure(raw, mark("front", gables=[gable(5.8, 7.5)])).shell.gables) == 1


def test_walls_seen_straight_without_windows_stay_blank() -> None:
    window = {"kind": "window", "x0": 0.05, "x1": 0.07, "y0": 0.3, "y1": 0.34}
    seen = measure(shell(), mark("front", openings=[window])).shell
    solid = [f for f in seen.faces if f.openings == "solid"]
    assert [f.facades for f in solid] == [["front"]]


def test_marked_shutters_reach_the_house_in_one_colour() -> None:
    window = {"kind": "window", "x0": 0.05, "x1": 0.07, "y0": 0.3, "y1": 0.34}
    plain = {**window, "x0": 0.1, "x1": 0.12, "shutters": None}  # null costs no window
    view = mark("front", openings=[{**window, "shutters": True}, plain])
    seen = measure(shell(), {**view, "shutter_color": "#223344"}).shell
    assert [o.shutters for o in seen.openings] == ["#223344", None]
    # No colour, or one that is none: dark, as most shutters are.
    unnamed = measure(shell(), {**view, "shutter_color": "shiny"}).shell
    assert unnamed.openings[0].shutters == "#2b2d30"


@pytest.mark.parametrize(("front", "left"), [(True, ["front"]), (False, ["front", "left"])])
def test_a_narrow_roof_only_the_first_read_saw_is_left_out(front: bool, left: list[str]) -> None:
    raw = shell()
    raw["bands"] = [{"volume": "main", "facades": ["front", "left"], "depth_m": 1.2}]
    views = (mark("front", skirt_roof=front), mark("left", skirt_roof=False))
    # Marks that find no such roof anywhere do not overrule the first read.
    assert [f.value for f in measure(raw, *views).shell.bands[0].facades] == left


# --- a house raised off the ground (§6.23) ---


def _raised(up: float) -> list[dict[str, Any]]:
    """The views of the real house standing `up` m above the ground, its door at the floor."""
    views = []
    for facade in ("front", "rear"):
        k, left, floor = PANELS[facade]
        m = mark(facade)
        m["ground_y"] = floor + up / k
        a = left + 5 / k / ASPECT
        kind = "entrance" if facade == "front" else "window"
        foot = floor if facade == "front" else floor - 0.9 / k
        m["openings"] = [{"kind": kind, "volume": "main", "x0": a, "x1": a + 1 / k / ASPECT,
                          "y0": floor - 2.2 / k, "y1": foot}]  # fmt: skip
        views.append(m)
    return views


def test_a_front_door_high_above_the_ground_raises_the_house() -> None:
    m = measure(shell(), *_raised(1.5))
    assert m.shell.raised_m == pytest.approx(1.5, abs=0.05)
    assert boxes(m)["main"][2] == pytest.approx(12, abs=0.1)  # sizes are not stretched
    assert any("1.5 m above the ground" in n for n in m.notes)


def test_a_front_step_is_not_a_raised_house() -> None:
    assert measure(shell(), *_raised(0.4)).shell.raised_m is None


def test_the_garage_is_measured_with_the_raised_house() -> None:
    m = measure(shell(), *_raised(1.5))
    x, _, width, _ = boxes(m)["garage"]
    assert (x, width) == pytest.approx((12, 5), abs=0.1)


# --- garage roofs (§6.24) ---


def _gabled_garage(ridge: str) -> dict[str, Any]:
    raw = shell()
    raw["volumes"][1]["roof"] = {"type": "gable", "ridge": ridge, "pitch_deg": 35}
    return raw


def test_a_street_gabled_garage_beside_the_house_is_measured_over_its_depth() -> None:
    """Garage 5 x 6 m, its ridge 3 m above the eaves at the side: 3 m over half the depth."""
    true = {**TRUE, "garage": ((12, 17), (1.5, 7.5), 2.8, 5.8)}
    m = measure(_gabled_garage("across_street"), *(mark(f, true) for f in PANELS))
    garage = m.shell.volumes[1]
    assert garage.roof.ridge == "along_street"
    assert garage.roof.pitch_deg == pytest.approx(42.5, abs=1)  # atan(2.75 / 3)
    assert [(g.volume, g.facade.value) for g in m.shell.gables] == [("garage", "front")]


def test_a_part_with_the_wrong_name_does_not_give_the_garage_its_roof() -> None:
    true = {**TRUE, "garage": ((12, 17), (1.5, 7.5), 2.8, 5.8)}
    good = measure(_gabled_garage("along_street"), mark("front", true))
    rear = mark("rear", true)
    main, garage = rear["boxes"]
    garage["eaves_y"], garage["top_y"] = main["eaves_y"], main["top_y"]  # the house, named garage
    mixed = measure(_gabled_garage("along_street"), mark("front", true), rear)
    assert mixed.shell.volumes[1].roof.pitch_deg == pytest.approx(
        good.shell.volumes[1].roof.pitch_deg, abs=0.5
    )


# --- the garage's width (§6.25) ---


def _with_door(m: dict[str, Any], a: float, b: float) -> dict[str, Any]:
    k, left, ground = PANELS["front"]
    door = {"kind": "garage_door", "volume": "garage", "x0": left + a / k / ASPECT,
            "x1": left + b / k / ASPECT, "y0": ground - 2.2 / k, "y1": ground}  # fmt: skip
    return {**m, "openings": [door]}


@pytest.mark.parametrize(("roof", "ends"), [("gable", (12, 5)), ("flat", (13, 4))])
def test_a_house_marked_out_to_its_eaves_does_not_eat_the_garage(
    roof: str, ends: tuple[float, float]
) -> None:
    """The house is marked 1 m past its corner. Only a roof with eaves explains that."""
    m = mark("front", {**TRUE, "main": ((0, 13), (0, 8), 5.8, 9.8)})
    # `mark` leaves the garage at x = 12: its wall is where the house really ends.
    x, _, width, _ = boxes(measure(shell(roof={"type": roof}), m))["garage"]
    assert (x, width) == pytest.approx(ends, abs=0.15)


def test_a_garage_half_hidden_from_behind_is_as_wide_as_its_door_needs() -> None:
    front = _with_door(mark("front"), 12.5, 16.5)  # 4 m of door in a 5 m garage
    # From behind only 3 m of it shows beside the house, at its free end.
    rear = mark(
        "rear", {"main": ((0, 14), (0, 8), 5.8, 9.8), "garage": ((14, 17), *TRUE["garage"][1:])}
    )
    seen = boxes(measure(shell(), front, rear))
    assert 4.7 <= seen["garage"][2] <= 5.1
    assert seen["main"][2] == pytest.approx(12, abs=0.3)
