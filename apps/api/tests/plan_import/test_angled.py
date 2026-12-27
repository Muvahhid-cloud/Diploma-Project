"""Walls at an angle, unseen sides and the scan summary (plan-import.md §6.18)."""

from typing import Any

import pytest

from app.modules.building.specification import Shell
from app.modules.plan_import.domain.angled import (
    AngledMarks,
    WallMark,
    believable,
    loose_openings,
    named_by_place,
    on_sheet,
    regrouped,
    wall_openings,
)
from app.modules.plan_import.domain.hidden import complete_hidden_sides
from app.modules.plan_import.domain.marks import PictureMarks, measure_shell
from app.modules.plan_import.domain.scan import scan_lines, scan_sides

EYE = 1.6
FOCAL = 1.0


def _seen(along: float, up: float, *, height: float, length: float) -> tuple[float, float]:
    """Where a camera sees a point of a wall that runs away to the right (30 degrees)."""
    x = -3.0 + along * length * 0.866
    z = 12.0 + along * length * 0.5
    return round(0.5 + FOCAL * x / z, 5), round(0.6 - FOCAL * (up * height - EYE) / z, 5)


def _wall(
    windows: list[tuple[float, float, float, float]],
    *,
    height: float = 5.7,
    length: float = 10.0,
    **over: Any,
) -> WallMark:
    """A wall as a camera sees it; windows as (along0, along1, up0, up1) shares of the wall."""

    def at(a: float, u: float) -> tuple[float, float]:
        return _seen(a, u, height=height, length=length)

    openings = []
    for a0, a1, u0, u1 in windows:
        middle = (a0 + a1) / 2
        openings.append(
            {
                "kind": "window",
                "x0": at(a0, 0)[0],
                "x1": at(a1, 0)[0],
                "y0": at(middle, u1)[1],
                "y1": at(middle, u0)[1],
            }
        )
    (lx, lt), (rx, rt) = at(0, 1), at(1, 1)
    data = {
        "volume": "main",
        "facade": "right",
        "left_x": lx,
        "left_top_y": lt,
        "left_bottom_y": at(0, 0)[1],
        "right_x": rx,
        "right_top_y": rt,
        "right_bottom_y": at(1, 0)[1],
        "openings": openings,
    }
    return WallMark.model_validate({**data, **over})


def _shell(**over: Any) -> Shell:
    volumes = [
        {
            "key": "main",
            "x_m": 0,
            "y_m": 0,
            "width_m": 10,
            "depth_m": 10,
            "storeys": 2,
            "roof": {"type": "gable", "ridge": "along_street"},
        }
    ]
    return Shell.model_validate({"volumes": volumes, **over})


def _garage(shell: Shell) -> Shell:
    garage = {
        "key": "garage",
        "x_m": 10,
        "y_m": 0,
        "width_m": 4,
        "depth_m": 6,
        "storeys": 1,
        "garage": True,
        "roof": {"type": "flat"},
    }
    return Shell.model_validate(
        {**shell.model_dump(), "volumes": [*shell.model_dump()["volumes"], garage]}
    )


FRONT = [
    {
        "volume": "main",
        "facade": "front",
        "storey": storey,
        "center": center,
        "width_m": 1.2,
        "height_m": 1.5,
        "sill_m": 0.8,
    }
    for storey in (0, 1)
    for center in (0.2, 0.5, 0.8)
]


# --- straightening ---


def test_an_angled_wall_gives_windows_their_true_places() -> None:
    wall = _wall([(0.2, 0.32, 0.15, 0.4), (0.7, 0.82, 0.65, 0.9)])
    assert believable(wall, 5.7)
    # The wall runs from 12 m to 17 m away: half its drawn width is not its middle (12 / 29).
    assert wall.along((wall.left_x + wall.right_x) / 2) == pytest.approx(12 / 29, abs=0.002)
    low, high = wall_openings(
        wall, _shell().volumes[0], length=10.0, height_m=5.7, storey_height=3.0
    )
    assert (low.storey, high.storey) == (0, 1)
    assert low.center == pytest.approx(0.26, abs=0.01)
    assert high.center == pytest.approx(0.76, abs=0.01)
    assert low.width_m == pytest.approx(1.2, abs=0.05)
    assert low.height_m == pytest.approx(0.25 * 5.7, abs=0.06)


def test_edges_of_two_different_walls_are_not_believed() -> None:
    good = _wall([])
    # The near edge of a low garage joined to the far, tall edge of the house.
    mixed = good.model_copy(update={"left_top_y": good.left_bottom_y - good.left_height * 0.4})
    assert believable(good, 5.7)
    assert not believable(mixed, 5.7)


def test_windows_of_an_unbelievable_wall_keep_storey_and_box() -> None:
    """Two rows marked on a one-storey garage: the upper ones are the house's."""
    wall = _wall(
        [(0.2, 0.3, 0.15, 0.4), (0.7, 0.8, 0.15, 0.4), (0.7, 0.8, 0.65, 0.9)], volume="garage"
    )
    found = loose_openings(wall, _garage(_shell()).volumes, storey_height=3.0)
    assert [(o.volume, o.storey) for o in found] == [("garage", 0), ("main", 0), ("main", 1)]


def test_side_walls_are_named_by_where_they_stand() -> None:
    front = _wall([], facade="front", left_x=0.1, right_x=0.5)
    side = _wall([], facade="left", left_x=0.5, right_x=0.8)
    named = named_by_place(AngledMarks(walls=[front, side]))
    assert [w.facade for w in named.walls] == ["front", "right"]
    from_garden = named_by_place(
        AngledMarks(walls=[front.model_copy(update={"facade": "rear"}), side])
    )
    assert from_garden.walls[1].facade == "left"
    titled = named_by_place(AngledMarks(walls=[side]), "right")
    assert titled.walls[0].facade == "right"


def test_marks_are_read_on_the_grid_and_moved_to_the_sheet() -> None:
    raw = _wall([(0.2, 0.3, 0.2, 0.4)]).model_dump()
    grid = {k: v * 1000 if isinstance(v, float) else v for k, v in raw.items()}
    grid["openings"] = [
        {k: v * 1000 if isinstance(v, float) else v for k, v in o.items()} for o in raw["openings"]
    ]
    marks = AngledMarks.model_validate({"walls": [grid, {"volume": "main"}]})
    assert len(marks.walls) == 1  # the unusable wall is left out
    moved = on_sheet(marks, (0.5, 0.0, 1.0, 0.5)).walls[0]
    assert moved.left_x == pytest.approx(0.5 + raw["left_x"] / 2, abs=1e-4)
    assert moved.openings[0].y0 == pytest.approx(raw["openings"][0]["y0"] / 2, abs=1e-4)


def test_an_angled_view_adds_the_windows_of_a_side_no_other_view_shows() -> None:
    marks = PictureMarks(angled=[AngledMarks(walls=[_wall([(0.2, 0.32, 0.15, 0.4)])])])
    done = measure_shell(_shell(), marks, aspect=1.0, storey_height=3.0, slab=0.3)
    assert [(o.facade, o.storey) for o in done.shell.openings] == [("right", 0)]
    assert done.shell.volumes == _shell().volumes  # sizes never come from an angled view


# --- corrected by the user (§6.19) ---


def test_edges_the_user_checked_are_believed() -> None:
    good = _wall([])
    odd = good.model_copy(update={"left_top_y": good.left_bottom_y - good.left_height * 0.4})
    assert not believable(odd, 5.7)
    assert believable(odd.model_copy(update={"checked": True}), 5.7)


def test_windows_go_to_the_wall_they_lie_on_after_a_correction() -> None:
    wall = _wall([(0.1, 0.2, 0.2, 0.4), (0.8, 0.9, 0.2, 0.4)])
    middle = (wall.left_x + wall.right_x) / 2
    other = wall.model_copy(update={"volume": "garage", "left_x": middle, "openings": []})
    untouched = AngledMarks(walls=[wall, other])
    assert regrouped(untouched) == untouched  # nothing was corrected
    moved = wall.model_copy(update={"right_x": middle, "checked": True})
    walls = regrouped(AngledMarks(walls=[moved, other])).walls
    assert [len(w.openings) for w in walls] == [1, 1]


def test_the_ai_is_never_asked_whether_its_marks_are_checked() -> None:
    from app.modules.plan_import.domain.marks import marks_schema
    from app.modules.plan_import.domain.marks_base import grid_schema

    assert "checked" not in str(marks_schema()) + str(grid_schema(AngledMarks))


# --- unseen sides ---


def test_unseen_sides_match_the_seen_one() -> None:
    done = complete_hidden_sides(_shell(openings=FRONT), {"front"})
    assert [s.value for s in done.guessed] == ["rear", "left", "right"]
    by = {s: [o for o in done.shell.openings if o.facade == s] for s in ("rear", "left", "right")}
    assert len(by["rear"]) == 6  # the front's rhythm
    assert len(by["left"]) == len(by["right"]) == 4  # fewer on the sides
    assert {o.height_m for o in by["left"]} == {1.5}
    assert [o.storey for o in by["rear"] if o.kind == "glass_door"] == [0]  # to the garden
    centers = [{o.center for o in by["left"] if o.storey == s} for s in (0, 1)]
    assert centers[0] == centers[1]  # above each other
    assert "Not seen on the pictures" in done.notes[0]


def test_seen_sides_and_read_patterns_are_left_alone() -> None:
    blank_side = complete_hidden_sides(_shell(openings=FRONT), {"front", "left", "right", "rear"})
    assert blank_side.guessed == []
    glazed = _shell(openings=FRONT, faces=[{"facades": ["rear"], "openings": "glass_wall"}])
    assert "rear" not in complete_hidden_sides(glazed, {"front"}).guessed
    assert complete_hidden_sides(_shell(), {"front"}).guessed == []  # nothing to copy from


def test_no_window_is_guessed_behind_a_garage() -> None:
    done = complete_hidden_sides(_garage(_shell(openings=FRONT)), {"front"})
    right = [o for o in done.shell.openings if o.facade == "right"]
    ground = [o for o in right if o.storey == 0]
    assert all(o.volume == "main" for o in right)  # the garage's own wall stays blank
    assert all(o.center > 0.6 for o in ground)  # behind the garage's 6 m


# --- the scan ---


def test_the_scan_tells_seen_from_guessed() -> None:
    marks = PictureMarks.model_validate(
        {
            "views": [{"facade": "front", "ground_y": 0.9, "boxes": [], "openings": []}],
            "angled": [{"walls": [_wall([(0.2, 0.3, 0.2, 0.4)]).model_dump()]}],
        }
    )
    done = complete_hidden_sides(_shell(openings=FRONT), marks.facades)
    sides = {s.facade: s.basis for s in scan_sides(done.shell, marks, done.guessed)}
    assert sides == {"front": "measured", "right": "angled", "left": "guessed", "rear": "guessed"}
    assert [line.kind for line in scan_lines(marks)] == ["wall", "opening"]
    assert scan_lines(None) == []
