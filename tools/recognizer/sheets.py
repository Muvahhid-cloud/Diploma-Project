"""Training sheets: house pictures, floor plans, texts and icons on one page (docs/recognizer.md).

    python tools/recognizer/sheets.py HOUSES PLANS OUT [--count 1500]

HOUSES and PLANS are training sets with images/. OUT gets images/<n>.jpg and classes/<n>.png with
one SHEET_PARTS number per pixel."""

import argparse
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

PAPER, PICTURE, PLAN, TEXT = range(4)  # parts_net.SHEET_PARTS
WORDS = (
    *("HOUSE PLAN", "Проект дома", "3 BEDROOMS", "2 BATHS", "1 GARAGE", "AREA 220 m2", "FLOOR 1"),
    *("Площадь 180 м2", "Living 28.4", "Kitchen 14.2", "Bedroom 13.9", "www.house-plans", "First"),
)
Box = tuple[int, int, int, int]


def spaces(rng: random.Random, box: Box, depth: int) -> list[Box]:
    """The page cut into parts, again and again."""
    x0, y0, x1, y1 = box
    wide, high = x1 - x0, y1 - y0
    if depth == 0 or max(wide, high) < 260:
        return [box]
    share = rng.uniform(0.3, 0.7)
    if high > wide * rng.uniform(0.7, 1.3):
        cut = y0 + round(high * share)
        a, b = (x0, y0, x1, cut), (x0, cut, x1, y1)
    else:
        cut = x0 + round(wide * share)
        a, b = (x0, y0, cut, y1), (cut, y0, x1, y1)
    return [*spaces(rng, a, depth - 1), *spaces(rng, b, depth - 1)]


def lettering(
    rng: random.Random, pen: ImageDraw.ImageDraw, name: ImageDraw.ImageDraw, b: Box, ink: str
) -> None:
    """A title, a list of rooms, or a row of small icons."""
    x0, y0, x1, y1 = b
    size = rng.randint(9, 26)
    font = ImageFont.truetype(rng.choice(("arial.ttf", "arialbd.ttf", "calibri.ttf")), size)
    if rng.random() < 0.3:
        n, side = rng.randint(2, 5), rng.randint(24, 60)
        for i in range(n):
            x, y = x0 + (i + 1) * (x1 - x0) // (n + 1) - side // 2, (y0 + y1) // 2 - side // 2
            spot = (x, y, x + side, y + side)
            rng.choice((pen.ellipse, pen.rectangle))(spot, outline=ink, width=2)
            pen.line((x, y + side // 2, x + side, y + side // 2), fill=ink, width=2)
            name.rectangle(spot, fill=TEXT)
        return
    y = y0 + rng.randint(4, 20)
    for _ in range(rng.randint(1, 9)):
        text = " ".join(rng.sample(WORDS, rng.randint(1, 2)))
        spot = pen.textbbox((x0 + 10, y), text, font)
        if spot[3] > y1 - 4 or spot[2] > x1 - 4:
            break
        pen.text((x0 + 10, y), text, ink, font)
        name.rectangle(spot, fill=TEXT)
        y += round(size * 1.5)


def sheet(seed: int, houses: list[Path], plans: list[Path]) -> tuple[Image.Image, Image.Image]:
    rng = random.Random(seed)  # noqa: S311
    wide = 640
    high = round(wide * rng.choice((0.7, 1.0, 1.3, 1.5, 1.8, 2.2)))
    light = rng.random() < 0.9
    paper = rng.choice(("#ffffff", "#ffffff", "#f4f2ec", "#ececec")) if light else "#22282c"
    ink = rng.choice(("#111111", "#444444", "#888888")) if light else "#eeeeee"
    page, named = Image.new("RGB", (wide, high), paper), Image.new("L", (wide, high), PAPER)
    pen, name = ImageDraw.Draw(page), ImageDraw.Draw(named)
    places = spaces(rng, (0, 0, wide, high), rng.randint(1, 3))
    first = rng.randrange(len(places))  # at least one house picture
    for i, (x0, y0, x1, y1) in enumerate(places):
        kind = PICTURE if i == first else rng.choice((PICTURE, PLAN, PLAN, PLAN, TEXT))
        if kind == TEXT:
            lettering(rng, pen, name, (x0, y0, x1, y1), ink)
            continue
        source = Image.open(rng.choice(houses if kind == PICTURE else plans)).convert("RGB")
        gap = 0 if kind == PICTURE and rng.random() < 0.5 else rng.randint(4, 24)
        room = (max(40, x1 - x0 - 2 * gap), max(40, y1 - y0 - 2 * gap))
        if kind == PICTURE and rng.random() < 0.6:
            source = ImageOps.fit(source, room)
        else:
            source.thumbnail(room)
            k = min(room[0] / source.width, room[1] / source.height)
            source = source.resize((round(source.width * k), round(source.height * k)))
        at = (x0 + (x1 - x0 - source.width) // 2, y0 + (y1 - y0 - source.height) // 2)
        page.paste(source, at)
        name.rectangle((*at, at[0] + source.width - 1, at[1] + source.height - 1), fill=kind)
    if rng.random() < 0.3:
        band = rng.randint(20, 46)
        pen.rectangle((0, 0, wide, band), fill=rng.choice(("#12a883", "#c0392b", "#1f3a5f")))
        name.rectangle((0, 0, wide, band), fill=TEXT)
        pen.text((10, 6), rng.choice(WORDS), "white", ImageFont.truetype("arialbd.ttf", 16))
    if rng.random() < 0.3:
        page = page.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 1.0)))
    return page, named


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("houses", type=Path)
    parser.add_argument("plans", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--count", type=int, default=1500)
    args = parser.parse_args()
    houses, plans = (sorted((p / "images").glob("*.jpg")) for p in (args.houses, args.plans))
    for folder in ("images", "classes"):
        (args.out / folder).mkdir(parents=True, exist_ok=True)
    for seed in range(args.count):
        path = args.out / "classes" / f"{seed:06}.png"
        if not path.exists():
            page, named = sheet(seed, houses, plans)
            page.save(args.out / "images" / f"{seed:06}.jpg", quality=88)
            named.save(path)
    print(f"{args.count} sheets")


if __name__ == "__main__":
    main()
