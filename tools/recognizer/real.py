"""Turn the real photos of real_photos.json into two sets that train.py can read.

    python tools/recognizer/real.py PHOTOS_DIR OUT

OUT/train is for training, OUT/exam (photos marked `kept_out`) is only for checking."""

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image

LIST = Path(__file__).with_name("real_photos.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("photos", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    for photo in json.loads(LIST.read_text("utf-8"))["photos"]:
        folder = args.out / ("exam" if photo["kept_out"] else "train")
        for part in ("images", "marks"):
            (folder / part).mkdir(parents=True, exist_ok=True)
        img = Image.open(args.photos / f"{photo['id']}.jpg").convert("RGB")
        size = (img.width, img.height) * 2
        pixels = np.array(img)
        for box in photo["hide"]:
            x0, y0, x1, y1 = (round(v * s) for v, s in zip(box, size, strict=True))
            pixels[y0:y1, x0:x1] = pixels[y0:y1, x0:x1].mean((0, 1))
        Image.fromarray(pixels).save(folder / "images" / f"{photo['id']}.jpg", quality=92)
        marks = [
            {**m, "box": [v * s for v, s in zip(m["box"], size, strict=True)]}
            for m in photo["marks"]
        ]
        (folder / "marks" / f"{photo['id']}.json").write_text(json.dumps({"marks": marks}), "utf-8")


if __name__ == "__main__":
    main()
