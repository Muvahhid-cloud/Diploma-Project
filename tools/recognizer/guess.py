"""Let the what-is-what finder name the real training photos; a person corrects what is wrong.

    python tools/recognizer/guess.py PARTS.pt SET [SET ...] [--show SHEET.png]

SET has images/ and marks/ (real.py). SET/classes/<name>.png gets a part for every pixel where
the finder is sure at three sizes, 255 (unknown) elsewhere. What a person marked always wins:
the openings, the painted-over areas of real_photos.json, the corrections of real_parts.json."""

import argparse
import json
from pathlib import Path

import numpy as np
import torch
from exam_parts import COLORS
from parts_net import PARTS, UNKNOWN, PartsNet
from PIL import Image, ImageDraw
from torch.nn import functional as F  # noqa: N812
from torchvision.transforms.v2.functional import pil_to_tensor

SURE = 0.6
PHOTOS = Path(__file__).with_name("real_photos.json")
CORRECTIONS = Path(__file__).with_name("real_parts.json")
OPENINGS = tuple(PARTS.index(p) for p in ("window", "door", "garage_door"))
WALL = PARTS.index("wall")


@torch.no_grad()
def sure_parts(net: PartsNet, img: Image.Image) -> np.ndarray:
    total = torch.zeros(1)
    for wide in (512, 640, 864):
        size = (wide, round(img.height * wide / img.width))
        x = pil_to_tensor(img.resize(size, Image.Resampling.BILINEAR))[None].cuda().float() / 255
        with torch.autocast("cuda"):
            score = net(x).softmax(1) + net(x.flip(-1)).softmax(1).flip(-1)
        full = (640, round(img.height * 640 / img.width))
        score = F.interpolate(score.float(), full[::-1], mode="bilinear", align_corners=False)
        total = total.to(score) + score / 6
    best, part = total[0].max(0)
    part[best < SURE] = UNKNOWN
    return part.cpu().numpy().astype(np.uint8)


def corrected(parts: np.ndarray, fix: dict, hidden: list[list[float]]) -> np.ndarray:
    out = parts.copy()
    out[np.isin(out, [PARTS.index(p) for p in fix.get("drop", [])])] = UNKNOWN
    high, wide = out.shape
    areas = [*fix.get("areas", []), *(["unknown", *box] for box in hidden)]
    for part, x0, y0, x1, y1 in areas:
        spot = np.s_[round(y0 * high) : round(y1 * high), round(x0 * wide) : round(x1 * wide)]
        out[spot] = UNKNOWN if part == "unknown" else PARTS.index(part)
    return out


def with_marks(parts: np.ndarray, marks: list[dict], size: tuple[int, int]) -> np.ndarray:
    """Openings are where a person marked them, and nowhere else on the house."""
    named = Image.fromarray(np.where(np.isin(parts, OPENINGS), UNKNOWN, parts).astype(np.uint8))
    pen, k = ImageDraw.Draw(named), parts.shape[1] / size[0]
    for m in marks:
        x0, y0, x1, y1 = (v * k for v in m["box"])
        inside = parts[int(y0) : int(y1) + 1, int(x0) : int(x1) + 1]
        hiding = np.isin(inside, [PARTS.index(p) for p in ("plant", "vehicle", "person")])
        before = np.array(named)
        pen.rectangle((x0, y0, x1, y1), fill=PARTS.index(m["kind"]))
        after = np.array(named)
        window = after[int(y0) : int(y1) + 1, int(x0) : int(x1) + 1]
        old = before[int(y0) : int(y1) + 1, int(x0) : int(x1) + 1]
        window[hiding] = old[hiding]
        named = Image.fromarray(after)
        pen = ImageDraw.Draw(named)
    return np.array(named)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parts", type=Path)
    parser.add_argument("sets", type=Path, nargs="+")
    parser.add_argument("--show", type=Path)
    args = parser.parse_args()
    net = PartsNet().cuda().eval()
    net.load_state_dict(torch.load(args.parts, weights_only=True))
    shown = []
    hidden = {p["id"]: p["hide"] for p in json.loads(PHOTOS.read_text("utf-8"))["photos"]}
    fixes = json.loads(CORRECTIONS.read_text("utf-8"))["photos"]
    for folder in args.sets:
        (folder / "classes").mkdir(exist_ok=True)
        for path in sorted((folder / "images").glob("*.jpg")):
            img = Image.open(path).convert("RGB")
            marks = json.loads((folder / "marks" / f"{path.stem}.json").read_text("utf-8"))["marks"]
            fix = fixes.get(path.stem, {})
            if fix.get("skip"):
                (folder / "classes" / f"{path.stem}.png").unlink(missing_ok=True)
                continue
            parts = corrected(sure_parts(net, img), fix, hidden[path.stem])
            named = with_marks(parts, marks, img.size)
            Image.fromarray(named).save(folder / "classes" / f"{path.stem}.png")
            shown.append((path.stem, img, named))
    if args.show:
        colors = np.zeros((256, 3), np.uint8)
        colors[: len(COLORS)] = COLORS
        across, wide, high = 8, 244, 200
        for page in range(0, len(shown), 32):
            sheet = Image.new("RGB", (across * wide, 4 * 2 * high))
            for n, (name, img, named) in enumerate(shown[page : page + 32]):
                x, y = wide * (n % across), 2 * high * (n // across)
                for k, one in enumerate((img.copy(), Image.fromarray(colors[named]))):
                    one.thumbnail((wide - 4, high - 4))
                    sheet.paste(one, (x, y + k * high))
                ImageDraw.Draw(sheet).text((x + 2, y + 2), f"{page + n} {name}", fill="red")
            sheet.save(args.show.with_stem(f"{args.show.stem}{page // 32}"))
    print(len(shown), "photos")


if __name__ == "__main__":
    main()
