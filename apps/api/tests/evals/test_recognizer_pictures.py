"""Training pictures of the house recognizer (docs/recognizer.md, R1): the marks are the truth the
model learns from, so they must lie on the parts they name."""

import re
from pathlib import Path

import numpy as np
import pytest

from evals.recognizer.houses import random_house
from evals.recognizer.plans import PLAN_CLASSES, THINGS
from evals.recognizer.render import CLASSES, HOUSE, MIN_VISIBLE, TOWARD, Picture, picture
from evals.recognizer.street import street

SIDES = tuple(TOWARD)


@pytest.fixture(scope="module")
def pictures() -> list[Picture]:
    out = []
    for seed in range(4):
        model = random_house(seed)
        assert model is not None
        out.append(picture(model, SIDES[seed], seed, width=256))
    return out


def test_marks_lie_on_their_openings(pictures: list[Picture]) -> None:
    marks = [(p, m) for p in pictures for m in p.marks]
    assert marks
    for p, m in marks:
        x0, y0, x1, y1 = m.box
        assert 0 <= x0 < x1 <= p.image.width
        assert 0 <= y0 < y1 <= p.image.height
        seen = np.asarray(p.classes)[round(y0) : round(y1) + 1, round(x0) : round(x1) + 1]
        assert (seen == CLASSES.index(m.kind)).mean() > 0.25


def test_every_clearly_visible_opening_is_marked(pictures: list[Picture]) -> None:
    """Unmarked windows would teach the model to overlook windows."""
    for p in pictures:
        classes = np.asarray(p.classes)
        for kind in ("window", "door", "garage_door"):
            left = classes == CLASSES.index(kind)
            whole = left.sum()
            for m in p.marks:
                x0, y0, x1, y1 = m.box
                left = left.copy()
                left[max(0, int(y0) - 1) : int(y1) + 2, max(0, int(x0) - 1) : int(x1) + 2] = False
            assert left.sum() <= 0.1 * whole + 25


def test_a_seed_always_gives_the_same_picture(pictures: list[Picture]) -> None:
    model = random_house(1)
    assert model is not None
    again = picture(model, SIDES[1], 1, width=256)
    assert again.marks == pictures[1].marks
    assert again.image.tobytes() == pictures[1].image.tobytes()


def test_houses_differ() -> None:
    models = [random_house(seed) for seed in range(4)]
    assert len({len(m.elements) for m in models if m is not None}) > 1


def test_what_is_not_the_house_is_never_marked(pictures: list[Picture]) -> None:
    """Car windows and the neighbour's windows are no openings of this house."""
    for p in pictures:
        house = np.isin(np.asarray(p.classes), [*HOUSE, CLASSES.index("plant")])
        for m in p.marks:
            x0, y0, x1, y1 = (round(v) for v in m.box)
            assert house[y0 : y1 + 1, x0 : x1 + 1].mean() > MIN_VISIBLE - 0.05


def test_things_of_the_street_are_named() -> None:
    lo, hi, back = np.zeros(3), np.array([10.0, 8.0, 6.0]), np.array([0.0, -1.0, 0.0])
    seen = {
        t.kind
        for seed in range(12)
        for t in street(lo, hi, back, 12.0, np.random.default_rng(seed))
    }
    assert seen == {"vehicle", "person", "object", "fence"}
    assert seen <= set(CLASSES)


def test_the_model_learns_the_names_the_pictures_use() -> None:
    """tools/recognizer runs in its own environment and keeps its own copy of the names."""
    source = (Path(__file__).resolve().parents[4] / "tools/recognizer/parts_net.py").read_text(
        "utf-8"
    )
    listed = source.split("\nPARTS = (")[1].split("\n)\n")[0]
    assert tuple(re.findall(r'"(\w+)"', listed)) == CLASSES
    plans = source.split("\nPLAN_PARTS = (")[1].split(")\n")[0]
    assert tuple(re.findall(r'"(\w+)"', plans)) == PLAN_CLASSES
    things = source.split("\nTHINGS = (")[1].split("\n)\n")[0]
    assert tuple(re.findall(r'"(\w+)"', things)) == THINGS
