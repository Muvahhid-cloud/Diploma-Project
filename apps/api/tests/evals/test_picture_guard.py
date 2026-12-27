"""No test picture may get worse unnoticed (evals/picture_guard.py). Free: saved readings."""

import pytest

from evals.picture_guard import TOLERANCE, baseline, cases, rebuilt_score


def test_every_saved_reading_has_a_baseline() -> None:
    assert sorted(baseline()) == sorted(cases())


@pytest.mark.parametrize("case", cases())
def test_house_is_no_worse_than_before(case: str) -> None:
    before = baseline()[case]
    now = rebuilt_score(case)
    assert now >= before - TOLERANCE, (
        f"{case} fell from {before} to {now}: a change made this house worse. Fix the cause; "
        "accept a new baseline only for a deliberate, explained trade."
    )
