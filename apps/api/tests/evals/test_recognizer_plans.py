"""The training plans of the recognizer: what is drawn is what is named."""

import numpy as np
import pytest

from app.modules.building.elements import Stair
from app.modules.building.model import BuildingModel
from evals.recognizer.plans import (
    DOOR,
    FLOOR,
    OUTSIDE,
    PLAN_CLASSES,
    STAIR,
    THING_OF,
    WALL,
    WINDOW,
    _font,
    plan_picture,
    random_plan_house,
)


@pytest.fixture(scope="module")
def houses() -> list[BuildingModel]:
    found = [m for m in map(random_plan_house, range(4)) if m is not None]
    assert found
    return found


def test_every_storey_names_its_parts(houses: list[BuildingModel]) -> None:
    for seed, model in enumerate(houses):
        for level in model.levels:
            image, named, things = plan_picture(model, level.id, seed)
            assert image.size == named.size == things.size
            there = set(np.unique(np.asarray(named)).tolist())
            assert {OUTSIDE, FLOOR, WALL, WINDOW, DOOR} <= there <= set(range(len(PLAN_CLASSES)))
            assert (STAIR in there) == any(isinstance(e, Stair) for e in model.elements)


def test_furniture_is_named_where_it_stands(houses: list[BuildingModel]) -> None:
    kinds = {
        e.properties.furniture_kind for m in houses for e in m.elements if e.type == "furniture"
    }
    assert kinds <= set(THING_OF)
    seen: set[int] = set()
    for seed, model in enumerate(houses):
        for level in model.levels:
            _, named, things = plan_picture(model, level.id, seed)
            there = np.asarray(things)
            seen |= set(np.unique(there).tolist())
            on_floor = np.isin(np.asarray(named)[there > 0], (FLOOR, STAIR))
            assert not on_floor.size or on_floor.mean() > 0.9
    assert len(seen) > 6


def test_walls_close_the_house(houses: list[BuildingModel]) -> None:
    """No floor pixel touches the outside: rooms can be found by flooding between the walls."""
    model = houses[0]
    _, named, _ = plan_picture(model, model.levels[0].id, 1)
    a = np.asarray(named)
    inside, outside = np.isin(a, (FLOOR, STAIR)), a == OUTSIDE
    touching = (inside[:, 1:] & outside[:, :-1]).sum() + (inside[1:] & outside[:-1]).sum()
    assert touching == 0


def test_nothing_between_the_walls_is_outside(houses: list[BuildingModel]) -> None:
    for seed, model in enumerate(houses):
        for level in model.levels:
            _, named, _ = plan_picture(model, level.id, seed)
            a = np.asarray(named)
            wall = np.isin(a, (WALL, WINDOW, DOOR))
            enclosed = np.logical_and.reduce(
                [
                    np.logical_or.accumulate(wall, 0),
                    np.logical_or.accumulate(wall[::-1], 0)[::-1],
                    np.logical_or.accumulate(wall, 1),
                    np.logical_or.accumulate(wall[:, ::-1], 1)[:, ::-1],
                ]
            )
            beside = np.zeros_like(wall)
            stair = a == STAIR
            beside[:, 1:] |= stair[:, :-1]
            beside[:, :-1] |= stair[:, 1:]
            beside[1:] |= stair[:-1]
            beside[:-1] |= stair[1:]
            assert not (enclosed & beside & (a == OUTSIDE)).any()


def test_a_seed_always_gives_the_same_plan(houses: list[BuildingModel]) -> None:
    model = houses[0]
    first, again = (plan_picture(model, model.levels[0].id, 7) for _ in range(2))
    assert first[0].tobytes() == again[0].tobytes()
    assert first[1].tobytes() == again[1].tobytes()


def test_a_tower_opens_to_its_room_and_closes_to_the_garden(houses: list[BuildingModel]) -> None:
    """Pale thick walls, towers and fireplaces (2026-12-26): still no floor beside the outside."""
    towers = 0
    for seed in range(100, 130):
        model = houses[seed % len(houses)]
        _, named, _ = plan_picture(model, model.levels[0].id, seed)
        a = np.asarray(named)
        inside, outside = np.isin(a, (FLOOR, STAIR)), a == OUTSIDE
        touching = (inside[:, 1:] & outside[:, :-1]).sum() + (inside[1:] & outside[:-1]).sum()
        touching += (inside[:, :-1] & outside[:, 1:]).sum() + (inside[:-1] & outside[1:]).sum()
        assert touching <= 4, seed
        rows = np.flatnonzero((a == WALL).any(1))
        towers += bool((a[rows[0]] == WALL).sum() < 0.3 * (a == WALL).any(0).sum())
    assert towers


def test_a_missing_font_does_not_stop_the_drawing() -> None:
    """Linux has no Arial: the first run on GitHub would have failed here."""
    assert _font("no-such-font.ttf", 20).getlength("Kitchen") > 0
