"""Examples of the digits 0-9 as they look on plan drawings (docs/recognizer.md): many typefaces,
small, blurred and enlarged again. The app compares a lone room number with them.

    python tools/recognizer/digits.py OUT.npz"""

import argparse
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rooms import plan_map

FACES = (
    *("arial", "arialbd", "ariali", "calibri", "calibrib", "verdana", "verdanab", "tahoma"),
    *("segoeui", "segoeuib", "times", "timesbd", "cambria", "georgia", "consola", "cour", "courbd"),
    *("trebuc", "trebucbd", "framd", "corbel", "candara", "micross", "bahnschrift", "ARIALN"),
)


def example(digit: int, face: str, rng: random.Random) -> np.ndarray | None:
    """One digit as `digit_shape` sees it on a drawing."""
    small = rng.uniform(7, 22)  # its height in the picture that was made larger
    font = ImageFont.truetype(f"{face}.ttf", round(small * 8 * 1.4))
    page = Image.new("L", (200, 260) if small < 14 else (420, 420), 255)
    ImageDraw.Draw(page).text((30, 10), str(digit), 0, font)
    size = (round(page.width / 8), round(page.height / 8))
    page = page.resize(size, Image.Resampling.BOX)
    k = 30 / small
    page = page.resize((round(size[0] * k), round(size[1] * k)), Image.Resampling.LANCZOS)
    grey = np.asarray(page, np.float32) / 255
    ink = grey < rng.uniform(0.5, 0.75)
    found = plan_map.labelled(ink)[1]
    if len(found) != 1:
        return None
    x0, y0, x1, y1, _ = found[0]
    return plan_map.digit_shape(grey[max(0, y0 - 2) : y1 + 2, max(0, x0 - 2) : x1 + 2])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rng, shapes, digits = random.Random(1), [], []  # noqa: S311
    for face in FACES:
        for digit in range(10):
            for _ in range(6):
                try:
                    shape = example(digit, face, rng)
                except OSError:  # this computer does not have the typeface
                    break
                if shape is not None:
                    shapes.append(np.round((shape + 1) * 127).clip(0, 255).astype(np.uint8))
                    digits.append(digit)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.out, shapes=np.stack(shapes), digits=np.array(digits, np.uint8))
    print(len(digits), "examples", np.bincount(digits).tolist())


if __name__ == "__main__":
    main()
