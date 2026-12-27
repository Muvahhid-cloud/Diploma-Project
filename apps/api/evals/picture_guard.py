"""Guard of the picture test set: a change that helps one house must not spoil another.

`pictures/readings` holds one saved reading per test picture (the whole sheet) and
`pictures/readings-corner` the same houses read from their one corner photo and
`pictures/readings-corrected` five of those with the wall corners put right by a person (what the
photo editor sends). All are rebuilt with the current code, scored (free: no AI call) and compared,
house by house, with `picture_baseline.json`; `tests/evals/test_picture_guard.py` does so in every
test run.

After a deliberate improvement (apps/api): `python -m evals.picture_guard --accept` writes the new
baseline; say in the commit which houses changed and why. Never accept a drop to make a test pass.
"""

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from app.modules.plan_import.domain.sheet import ImportReading
from evals.checklist import score
from evals.fidelity_facts import measure_house
from evals.picture_batch import PICTURES, _build, checklist, pictures, trace
from evals.shape import shape_score

BASELINE = Path(__file__).with_name("picture_baseline.json")
SETS = ("readings", "readings-corner", "readings-corrected")
#: A house may lose this many points (0-100) before the guard speaks up.
TOLERANCE = 1.0


def cases() -> list[str]:
    """`<set>/<picture>` of every saved reading."""
    return [f"{s}/{p.stem}" for s in SETS for p in sorted((PICTURES / s).glob("*.json"))]


def rebuilt_score(case: str) -> float:
    path = next(p for p in pictures({case.split("/")[1]}, scored=True))
    doc = json.loads((PICTURES / f"{case}.json").read_text("utf-8"))
    model, importable, _ = _build(path, ImportReading.model_validate(doc["reading"]), None)
    facts = measure_house(model).to_dict() if model is not None else None
    traced = trace(path)
    if traced is None:
        raise ValueError(f"{case} has no trace")
    parts = score(facts, importable, checklist(path).expect).score
    return round((parts + shape_score(traced, model).score) / 2, 1)


def baseline() -> dict[str, float]:
    known: dict[str, float] = json.loads(BASELINE.read_text("utf-8"))
    return known


def main(argv: list[str]) -> int:
    names = cases()
    with ProcessPoolExecutor(5) as pool:
        now = dict(zip(names, pool.map(rebuilt_score, names), strict=True))
    before = baseline() if BASELINE.exists() else {}
    worse = [n for n in names if now[n] < before.get(n, 0.0) - TOLERANCE]
    for n in names:
        change = f"{now[n] - before[n]:+.1f}" if n in before else "new"
        print(f"{n}: {now[n]:.1f} ({change}){'  WORSE' if n in worse else ''}")
    for s in SETS:
        of_set = [v for n, v in now.items() if n.startswith(f"{s}/")]
        print(f"mean {s}: {sum(of_set) / len(of_set):.1f}")
    if "--accept" in argv:
        BASELINE.write_text(json.dumps(now, indent=1) + "\n", "utf-8", newline="\n")
        print("baseline written")
        return 0
    return 1 if worse else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
