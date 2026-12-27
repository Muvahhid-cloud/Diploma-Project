"""The exam: the finder reads the 11 test houses it was never trained on.

    python tools/recognizer/exam.py MODEL.pt [--show DIR]

Openings are compared with the hand-made traces without their kind. "Right place" is the same
measure as the test without AI (docs/recognizer.md); `half` needs an overlap of at least a half."""

import argparse
import json
from pathlib import Path

import numpy as np
import torch
from net import WIDTH, build
from PIL import Image, ImageDraw
from torchvision.transforms.v2.functional import pil_to_tensor

PICTURES = Path(__file__).resolve().parents[2] / "apps/api/evals/pictures"
ORDER = ("front", "rear", "left", "right")
Box = tuple[float, float, float, float]


def panels(img: Image.Image) -> list[tuple[int, int, int, int]]:
    """The six pictures of a sheet (3 x 2), between its bright lines."""
    a = np.asarray(img.convert("L")).astype(float)

    def lines(bright: np.ndarray, n: int) -> list[int]:
        out = [0]
        for i in range(1, n):
            c = len(bright) * i // n
            good = [k for k in range(c - 25, c + 25) if bright[k]]
            out += [min(good), max(good) + 1] if good else [c, c]
        return [*out, len(bright)]

    xs = lines((a.mean(0) > 235) & (a.std(0) < 14), 3)
    ys = lines((a.mean(1) > 235) & (a.std(1) < 14), 2)
    return [
        (xs[2 * i], ys[2 * j], xs[2 * i + 1], ys[2 * j + 1]) for j in range(2) for i in range(3)
    ]


def shared(a: Box, b: Box) -> float:
    wide = min(a[2], b[2]) - max(a[0], b[0])
    return max(0.0, wide) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def area(a: Box) -> float:
    return (a[2] - a[0]) * (a[3] - a[1])


def matched(real: list[Box], seen: list[Box], strict: bool) -> int:
    pairs = []
    for i, a in enumerate(real):
        for j, b in enumerate(seen):
            both, small, large = shared(a, b), *sorted((area(a), area(b)))
            over = both / (small + large - both)
            if over >= 0.5 if strict else both / small > 0.7 and small / large > 0.3:
                pairs.append((over, i, j))
    rows: set[int] = set()
    cols: set[int] = set()
    for _, i, j in sorted(pairs, reverse=True):
        if i not in rows and j not in cols:
            rows.add(i)
            cols.add(j)
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--show", type=Path)
    args = parser.parse_args()
    net = build().cuda().eval()
    net.load_state_dict(torch.load(args.model, weights_only=True))
    total = np.zeros(5, int)  # real, right place, wrong, half, wrong by half
    for path in sorted(PICTURES.glob("*.trace.json")):
        name = path.name.removesuffix(".trace.json")
        trace = json.loads(path.read_text("utf-8"))
        source = next(p for p in PICTURES.glob(f"{name}.*") if p.suffix in (".jpg", ".png"))
        sheet = Image.open(source).convert("RGB")
        places, row = panels(sheet), np.zeros(5, int)
        strip = Image.new("RGB", (4 * 448, 390))
        for n, (facade, view) in enumerate(trace["views"].items()):
            part = sheet.crop(places[ORDER.index(facade)])
            big = part.resize(
                (WIDTH, round(part.height * WIDTH / part.width)), Image.Resampling.BICUBIC
            )
            with torch.no_grad():
                out = net([pil_to_tensor(big).cuda().float() / 255])[0]
            k = trace["panel_width"] / WIDTH
            seen = [tuple(v * k for v in b) for b in out["boxes"][out["scores"] >= 0.5].tolist()]
            real = [tuple(o["box"]) for o in view["openings"]]
            near, half = matched(real, seen, False), matched(real, seen, True)
            row += (len(real), near, len(seen) - near, half, len(seen) - half)
            if args.show:
                small = part.resize((448, round(part.height * 448 / part.width)))
                draw = ImageDraw.Draw(small)
                for box in real:
                    draw.rectangle(box, outline="lime")
                for box in seen:
                    draw.rectangle(box, outline="magenta", width=2)
                strip.paste(small, (448 * n, 0))
        if args.show:
            args.show.mkdir(parents=True, exist_ok=True)
            strip.save(args.show / f"{name}.png")
        total += row
        print(
            f"{name[:24]:24} right place {row[1]}/{row[0]}, wrong {row[2]}; "
            f"half {row[3]}, wrong {row[4]}"
        )
    print(
        f"ALL right place {total[1]}/{total[0]} ({total[1] / total[0]:.0%}), wrong {total[2]}; "
        f"half {total[3]} ({total[3] / total[0]:.0%}), wrong {total[4]}"
    )


if __name__ == "__main__":
    main()
