"""Train the what-is-what finder.

    python tools/recognizer/train_parts.py MODEL.pt SET[::times] [SET[::times] ...]
        [--epochs 6] [--eyes FINDER.pt] [--knows OLD.pt] [--check SET] [--names plan]

A SET has images/<name>.jpg and classes/<name>.png (one PARTS number per pixel, 255 = unknown;
--names tells which names the numbers stand for).
`times` repeats a small set within an epoch. The last 100 pictures of the first set, and the whole
--check set, are only looked at. The same command goes on after a stop. Never give it the 11 test
houses or the photos marked `kept_out`."""

import argparse
import random
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import torch
from parts_net import PARTS, PLAN_PARTS, SHEET_PARTS, SIZE, THINGS, UNKNOWN, PartsNet
from PIL import Image
from torch.nn import functional as F  # noqa: N812
from torchvision.transforms import v2
from torchvision.transforms.v2.functional import pil_to_tensor

HELD_BACK = 100
CROP = (480, SIZE)  # height, width of a training piece
LOOK = v2.Compose(
    (
        v2.ColorJitter(0.4, 0.4, 0.4, 0.06),
        v2.RandomGrayscale(0.05),
        v2.RandomApply([v2.GaussianBlur(5, (0.3, 1.6))], 0.3),
    )
)


def pair(path: Path, wide: int) -> tuple[Image.Image, Image.Image]:
    img = Image.open(path.parents[1] / "images" / f"{path.stem}.jpg").convert("RGB")
    size = (wide, round(img.height * wide / img.width))
    parts = Image.open(path).resize(size, Image.Resampling.NEAREST)
    return img.resize(size, Image.Resampling.BILINEAR), parts


def piece(path: Path) -> tuple[torch.Tensor, torch.Tensor]:
    """A random part of a picture at a random size, sometimes mirrored."""
    img, parts = pair(path, round(SIZE * random.uniform(0.75, 1.6)))  # noqa: S311
    x, y = LOOK(pil_to_tensor(img)), torch.from_numpy(np.array(parts)).long()
    high, wide = CROP
    left = random.randint(min(0, x.shape[2] - wide), max(0, x.shape[2] - wide))  # noqa: S311
    top = random.randint(min(0, x.shape[1] - high), max(0, x.shape[1] - high))  # noqa: S311
    out = torch.full((3, high, wide), 124, dtype=torch.uint8)
    named = torch.full(CROP, UNKNOWN)
    a, b = max(0, -top), max(0, -left)
    part = x[:, max(0, top) : top + high, max(0, left) : left + wide]
    h, w = part.shape[1:]
    out[:, a : a + h, b : b + w] = part
    named[a : a + h, b : b + w] = y[max(0, top) : top + high, max(0, left) : left + wide]
    if random.random() < 0.5:  # noqa: S311
        out, named = out.flip(-1), named.flip(-1)
    return out.float() / 255, named


@torch.no_grad()
def check(net: PartsNet, files: list[Path], names: tuple[str, ...]) -> str:
    """Per part: the overlap (shared / either) of what it says and what is true."""
    net.eval()
    n = len(names)
    table = torch.zeros(n * n, dtype=torch.long)
    for path in files:
        img, parts = pair(path, SIZE)
        with torch.autocast("cuda"):
            said = net(pil_to_tensor(img)[None].cuda().float() / 255)[0].argmax(0).cpu()
        true = torch.from_numpy(np.array(parts)).long()
        ok = true != UNKNOWN
        table += torch.bincount(true[ok] * n + said[ok], minlength=n * n)
    t = table.view(n, n).double()
    same = t.diag()
    either = t.sum(0) + t.sum(1) - same
    score = {p: float(same[i] / either[i]) for i, p in enumerate(names) if t[i].sum() > 0}
    each = " ".join(f"{p} {v:.0%}" for p, v in score.items())
    return (
        f"right {float(same.sum() / t.sum()):.1%}, mean {np.mean([*score.values()]):.1%} ({each})"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("sets", nargs="+")
    parser.add_argument("--epochs", type=int, default=6)
    parser.add_argument("--batch", type=int, default=6)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--rate", type=float, default=6e-4)
    parser.add_argument("--eyes", type=Path)
    parser.add_argument("--knows", type=Path)
    parser.add_argument("--check", type=Path)
    parser.add_argument("--names", choices=("house", "plan", "things", "sheet"), default="house")
    args = parser.parse_args()
    folder_of = "things" if args.names == "things" else "classes"
    names = {"house": PARTS, "plan": PLAN_PARTS, "sheet": SHEET_PARTS, "things": THINGS}[args.names]
    torch.manual_seed(0)
    random.seed(0)
    files: list[Path] = []
    tests: dict[str, list[Path]] = {}
    for i, text in enumerate(args.sets):
        folder, _, times = text.partition("::")
        found = sorted((Path(folder) / folder_of).glob("*.png"))
        if i == 0:
            found, tests["drawn"] = found[:-HELD_BACK][: args.limit], found[-HELD_BACK:]
        files += found * int(times or 1)
    if args.check:
        tests["real"] = sorted((args.check / "classes").glob("*.png"))
    net = PartsNet(len(names))
    if args.eyes:
        net.learn_eyes(args.eyes)
    if args.knows:
        net.load_state_dict(torch.load(args.knows, weights_only=True))
    net = net.cuda()
    steps = args.epochs * (len(files) // args.batch)
    opt = torch.optim.AdamW(net.parameters(), args.rate, weight_decay=0.02)
    plan = torch.optim.lr_scheduler.OneCycleLR(opt, args.rate, total_steps=steps, pct_start=0.1)
    scale = torch.amp.GradScaler()
    # Small things (doors, chimneys, people) count more per pixel than sky and grass.
    rare = {"sky": 0.5, "ground": 0.5, "plant": 0.7, "wall": 1.0, "roof": 1.0, "neighbour": 1.5}
    rare |= {"outside": 0.5, "floor": 0.5, "nothing": 0.4}
    weight = torch.tensor([rare.get(p, 2.0) for p in names]).cuda()
    kept = {"net": net, "opt": opt, "plan": plan, "scale": scale}
    progress, first = args.model.with_suffix(".progress"), 0
    if progress.exists():
        saved = torch.load(progress, weights_only=True)
        if saved["steps"] != steps:
            raise SystemExit(f"{progress} belongs to a run of another length; move it away first")
        first = saved["epoch"]
        for name, part in kept.items():
            part.load_state_dict(saved[name])
        print(f"going on after epoch {first}", flush=True)
    pool = ThreadPoolExecutor(5)
    for epoch in range(first, args.epochs):
        net.train()
        start, total = time.time(), 0.0
        random.shuffle(files)
        groups = [
            files[k : k + args.batch] for k in range(0, len(files) - args.batch + 1, args.batch)
        ]
        ahead = [[pool.submit(piece, f) for f in g] for g in groups[:4]]
        for k in range(len(groups)):
            got = [f.result() for f in ahead.pop(0)]
            if k + 4 < len(groups):
                ahead.append([pool.submit(piece, f) for f in groups[k + 4]])
            x, y = torch.stack([g[0] for g in got]).cuda(), torch.stack([g[1] for g in got]).cuda()
            with torch.autocast("cuda"):
                loss = F.cross_entropy(net(x), y, weight, ignore_index=UNKNOWN)
            opt.zero_grad()
            scale.scale(loss).backward()
            scale.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(net.parameters(), 5.0)
            scale.step(opt)
            scale.update()
            plan.step()
            total += float(loss.detach())
        took = time.time() - start
        print(f"epoch {epoch + 1}: loss {total / len(groups):.3f}, {took:.0f} s", flush=True)
        for name, test in tests.items():
            print(f"  {name}: {check(net, test, names)}", flush=True)
        torch.save(net.state_dict(), args.model)
        fresh = progress.with_suffix(".new")  # replaced whole: a stop while saving loses nothing
        state = {name: part.state_dict() for name, part in kept.items()}
        torch.save({"epoch": epoch + 1, "steps": steps, **state}, fresh)
        fresh.replace(progress)


if __name__ == "__main__":
    main()
