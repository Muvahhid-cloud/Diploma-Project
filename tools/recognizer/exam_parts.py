"""The shape exam: the what-is-what finder reads the 11 test houses it was never trained on.

    python tools/recognizer/exam_parts.py PARTS.pt [--finder FINDER.pt] [--show DIR]

Compared with the hand-made traces, in trace pixels (a view is 448 wide):
- house: overlap (shared / either) of what it calls house and the traced outline above the ground;
- roof: the same for the roof surfaces;
- edges: how often the left and right ends of the house are within 10 pixels, and the ground line.
With --finder: the windows and doors of the window finder alone and together with the parts
(together.py)."""

import argparse
import json
from pathlib import Path

import numpy as np
import torch
from exam import ORDER, PICTURES, Box, matched, panels
from net import WIDTH, build
from parts_net import HOUSE, PARTS, SIZE, PartsNet
from PIL import Image, ImageDraw
from together import together
from torchvision.transforms.v2.functional import pil_to_tensor

COLORS = np.array(
    [
        *((150, 200, 255), (215, 195, 160), (170, 60, 60), (60, 120, 255), (255, 150, 0)),
        *((255, 255, 0), (255, 0, 255), (0, 130, 0), (130, 170, 90), (120, 40, 20)),
        *((140, 100, 60), (90, 90, 90), (255, 0, 0), (0, 255, 255), (255, 255, 255)),
    ],
    np.uint8,
)
Sure = tuple[Box, float]
IS_HOUSE = np.array([p in HOUSE for p in PARTS])


@torch.no_grad()
def read_parts(net: PartsNet, img: Image.Image) -> np.ndarray:
    """One PARTS number per pixel; the picture and its mirror image are both asked."""
    small = img.resize((SIZE, round(img.height * SIZE / img.width)), Image.Resampling.BILINEAR)
    x = pil_to_tensor(small)[None].cuda().float() / 255
    with torch.autocast("cuda"):
        score = net(x).softmax(1) + net(x.flip(-1)).softmax(1).flip(-1)
    return score[0].argmax(0).cpu().numpy().astype(np.uint8)


@torch.no_grad()
def read_openings(net: torch.nn.Module, img: Image.Image, sure: float = 0.2) -> list[Sure]:
    """Boxes as fractions of the picture, each with how sure the finder is."""
    big = img.resize((WIDTH, round(img.height * WIDTH / img.width)), Image.Resampling.BICUBIC)
    out = net([pil_to_tensor(big).cuda().float() / 255])[0]
    size = (big.width, big.height) * 2
    seen = out["scores"] >= sure
    boxes, scores = out["boxes"][seen].tolist(), out["scores"][seen].tolist()
    return [
        (tuple(v / s for v, s in zip(b, size, strict=True)), score)
        for b, score in zip(boxes, scores, strict=True)
    ]


def overlap(a: np.ndarray, b: np.ndarray) -> float:
    either = (a | b).sum()
    return float((a & b).sum() / either) if either else 1.0


def drawn(polygons: list[list[list[float]]], size: tuple[int, int]) -> np.ndarray:
    mask = Image.new("1", size)
    for p in polygons:
        ImageDraw.Draw(mask).polygon([tuple(q) for q in p], fill=1)
    return np.asarray(mask)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parts", type=Path)
    parser.add_argument("--finder", type=Path)
    parser.add_argument("--show", type=Path)
    args = parser.parse_args()
    net = PartsNet().cuda().eval()
    net.load_state_dict(torch.load(args.parts, weights_only=True))
    finder = None
    if args.finder:
        finder = build().cuda().eval()
        finder.load_state_dict(torch.load(args.finder, weights_only=True))
    house, roof, ends, ground = [], [], [], []
    count = np.zeros(5, int)  # real, right and wrong before, right and wrong after
    for path in sorted(PICTURES.glob("*.trace.json")):
        name = path.name.removesuffix(".trace.json")
        trace = json.loads(path.read_text("utf-8"))
        source = next(p for p in PICTURES.glob(f"{name}.*") if p.suffix in (".jpg", ".png"))
        sheet = Image.open(source).convert("RGB")
        places, wide = panels(sheet), trace["panel_width"]
        strip = Image.new("RGB", (4 * wide, 2 * 390))
        mine: list[float] = []
        for n, (facade, view) in enumerate(trace["views"].items()):
            img = sheet.crop(places[ORDER.index(facade)])
            size = (wide, round(img.height * wide / img.width))
            said = read_parts(net, img)
            parts = np.asarray(Image.fromarray(said).resize(size, Image.Resampling.NEAREST))
            line = view["skyline"]
            outline = [*line, [line[-1][0], view["ground"]], [line[0][0], view["ground"]]]
            # Below the eaves the traced outline is wider than the walls: compare what is above.
            low = max(line[0][1], line[-1][1])
            is_house, true = IS_HOUSE[parts], drawn([outline], size)
            mine.append(overlap(is_house[: low + 1], true[: low + 1]))
            if view["roofs"]:
                roof.append(overlap(parts == PARTS.index("roof"), drawn(view["roofs"], size)))
            # The ends of the house: the columns around its middle that hold a real piece of it.
            solid = (is_house & (parts != PARTS.index("porch"))).sum(0) >= 0.06 * size[1]
            middle = round((line[0][0] + line[-1][0]) / 2)
            gaps = np.flatnonzero(~solid)
            left, right = gaps[gaps < middle], gaps[gaps > middle]
            across = (left[-1] + 1 if len(left) else 0, right[0] - 1 if len(right) else wide - 1)
            down = np.flatnonzero(is_house.sum(1) >= 0.25 * (line[-1][0] - line[0][0]))
            if solid[middle] and len(down):
                ends += [abs(across[0] - line[0][0]), abs(across[-1] - line[-1][0])]
                ground.append(abs(down[-1] - view["ground"]))
            else:
                ends += [999, 999]
                ground.append(999)
            if finder is not None:
                real = [tuple(o["box"]) for o in view["openings"]]
                seen = read_openings(finder, img)
                kept = together(seen, said)
                sizes = size * 2
                at = [
                    [tuple(v * s for v, s in zip(b, sizes, strict=True)) for b in group]
                    for group in ([b for b, sure in seen if sure >= 0.5], kept)
                ]
                right = [matched(real, group, False) for group in at]
                wrong = [len(at[0]) - right[0], len(at[1]) - right[1]]
                count += (len(real), right[0], wrong[0], right[1], wrong[1])
            if args.show:
                strip.paste(img.resize(size), (wide * n, 0))
                strip.paste(Image.fromarray(COLORS[parts]), (wide * n, 390))
        if args.show:
            args.show.mkdir(parents=True, exist_ok=True)
            strip.save(args.show / f"{name}.png")
        house += mine
        print(f"{name[:24]:24} house {np.mean(mine):.0%}")
    near = np.array(ends) <= 10
    print(f"ALL house {np.mean(house):.1%}, roof {np.mean(roof):.1%}")
    print(f"ends within 10 px {near.mean():.0%}, ground {(np.array(ground) <= 10).mean():.0%}")
    if finder is not None:
        print(
            f"openings of {count[0]}: right {count[1]}, wrong {count[2]}; "
            f"both finders together: right {count[3]}, wrong {count[4]}"
        )


if __name__ == "__main__":
    main()
