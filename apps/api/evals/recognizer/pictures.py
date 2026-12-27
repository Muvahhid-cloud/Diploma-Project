"""Write a set of training pictures (docs/recognizer.md, R1).

    python -m evals.recognizer.pictures OUT --count 3000 [--start 0] [--workers 4]

OUT gets images/<seed>.jpg, classes/<seed>.png (render.CLASSES per pixel), marks/<seed>.json.
A seed always gives the same picture. Seeds already written are skipped: a stopped run goes on."""

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

from evals.recognizer.houses import random_house
from evals.recognizer.render import TOWARD, picture

SIDES = tuple(TOWARD)


def write(out: Path, seed: int) -> dict[str, int] | None:
    """The kinds marked in the picture; None when the seed gives no house."""
    path = out / "marks" / f"{seed:06}.json"
    if not path.exists():
        model = random_house(seed)
        if model is None:
            return None
        side = SIDES[seed % len(SIDES)]
        pic = picture(model, side, seed)
        pic.image.save(out / "images" / f"{seed:06}.jpg", quality=90)
        pic.classes.save(out / "classes" / f"{seed:06}.png")
        marks = [{"kind": m.kind, "box": [round(v, 1) for v in m.box]} for m in pic.marks]
        # Written last: a picture with marks is a finished one.
        path.write_text(json.dumps({"seed": seed, "side": side, "marks": marks}), "utf-8")
    found = json.loads(path.read_text("utf-8"))["marks"]
    return dict(Counter(m["kind"] for m in found))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    for name in ("images", "classes", "marks"):
        (args.out / name).mkdir(parents=True, exist_ok=True)
    seeds = range(args.start, args.start + args.count)
    total: Counter[str] = Counter()
    made = 0
    with ProcessPoolExecutor(args.workers) as pool:
        for kinds in pool.map(partial(write, args.out), seeds, chunksize=4):
            if kinds is not None:
                made += 1
                total.update(kinds)
    print(f"{made} of {args.count} pictures, marks: {dict(total)}")


if __name__ == "__main__":
    main()
