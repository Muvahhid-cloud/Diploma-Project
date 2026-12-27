"""Train the window and door finder on pictures from `evals.recognizer.pictures`.

    python tools/recognizer/train.py SET MODEL.pt [--epochs 8] [--limit N] [--knows OLD.pt]
                                                   [--real REAL --times 15]

REAL is the output of `real.py`: its `train` photos are mixed in, each `times` times an epoch and
cropped differently every time; its `exam` photos only check the model.
After every epoch the model and MODEL.progress are saved; the same command goes on from there.
The last 150 pictures are kept out of training to check it. The 11 test houses are never used."""

import argparse
import json
import random
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import torch
from net import KINDS, WIDTH, build
from PIL import Image
from torchvision.transforms import v2
from torchvision.transforms.v2.functional import pil_to_tensor

HELD_BACK = 150


class Pictures:
    def __init__(self, files: list[Path], train: bool, crop: frozenset[Path] = frozenset()) -> None:
        self.files, self.train, self.crop = files, train, crop
        self.look = v2.Compose(
            (
                v2.ColorJitter(0.35, 0.35, 0.35, 0.05),
                v2.RandomGrayscale(0.05),
                v2.RandomApply([v2.GaussianBlur(5, (0.3, 1.6))], 0.4),
            )
        )

    def __len__(self) -> int:
        return len(self.files)

    def read(self, i: int) -> tuple[torch.Tensor, dict[str, torch.Tensor]]:
        path = self.files[i]
        marks = json.loads(path.read_text("utf-8"))["marks"]
        img = Image.open(path.parents[1] / "images" / f"{path.stem}.jpg").convert("RGB")
        k = WIDTH / img.width * (random.uniform(0.7, 1.2) if self.train else 1)  # noqa: S311
        img = img.resize((round(img.width * k), round(img.height * k)), Image.Resampling.BILINEAR)
        boxes = torch.tensor([m["box"] for m in marks], dtype=torch.float32).reshape(-1, 4) * k
        labels = torch.tensor([KINDS.index(m["kind"]) + 1 for m in marks], dtype=torch.int64)
        x = pil_to_tensor(img)
        if self.train and path in self.crop:
            x, boxes, labels = cropped(x, boxes, labels)
        if self.train:
            x = self.look(x)
            if random.random() < 0.5:  # noqa: S311
                x = x.flip(-1)
                boxes = torch.stack(
                    [x.shape[2] - boxes[:, 2], boxes[:, 1], x.shape[2] - boxes[:, 0], boxes[:, 3]],
                    1,
                )
        big = (boxes[:, 2] - boxes[:, 0] > 2) & (boxes[:, 3] - boxes[:, 1] > 2)
        return x.float() / 255, {"boxes": boxes[big], "labels": labels[big]}


def cropped(
    x: torch.Tensor, boxes: torch.Tensor, labels: torch.Tensor
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """A random part of a picture; an opening cut to less than 60 % is greyed out, not marked."""
    _, high, wide = x.shape
    w, h = (round(s * random.uniform(0.65, 1)) for s in (wide, high))  # noqa: S311
    left, top = random.randint(0, wide - w), random.randint(0, high - h)  # noqa: S311
    x = x[:, top : top + h, left : left + w].clone()
    moved = boxes - torch.tensor([left, top, left, top])
    cut = torch.stack([moved[:, i].clamp(0, (w, h)[i % 2]) for i in range(4)], 1)
    full = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    kept = (cut[:, 2] - cut[:, 0]) * (cut[:, 3] - cut[:, 1]) / full.clamp(min=1e-6)
    for x0, y0, x1, y1 in cut[(kept > 0) & (kept < 0.6)].round().int().tolist():
        x[:, y0:y1, x0:x1] = 128
    return x, cut[kept >= 0.6], labels[kept >= 0.6]


class Batches:
    """Pictures in batches, read ahead by threads (each extra process needs gigabytes of memory)."""

    def __init__(self, pictures: Pictures, size: int, shuffle: bool, threads: int = 4) -> None:
        self.pictures, self.size, self.shuffle = pictures, size, shuffle
        self.pool = ThreadPoolExecutor(threads)

    def __len__(self) -> int:
        return (
            len(self.pictures) // self.size if self.shuffle else -(-len(self.pictures) // self.size)
        )

    def __iter__(
        self,
    ) -> Iterator[tuple[tuple[torch.Tensor, ...], tuple[dict[str, torch.Tensor], ...]]]:
        order = list(range(len(self.pictures)))
        if self.shuffle:
            random.shuffle(order)
        groups = [order[k * self.size : (k + 1) * self.size] for k in range(len(self))]
        ahead = [[self.pool.submit(self.pictures.read, i) for i in g] for g in groups[:4]]
        for k in range(len(groups)):
            items = [f.result() for f in ahead.pop(0)]
            if k + 4 < len(groups):
                ahead.append([self.pool.submit(self.pictures.read, i) for i in groups[k + 4]])
            yield tuple(x for x, _ in items), tuple(y for _, y in items)


@torch.no_grad()
def check(net, loader) -> str:  # type: ignore[no-untyped-def]
    """Found and wrong among the pictures kept out (same place = overlap of at least a half)."""
    from torchvision.ops import box_iou

    net.eval()
    found = real = shown = 0
    for xs, ys in loader:
        for out, y in zip(net([x.cuda() for x in xs]), ys, strict=True):
            boxes = out["boxes"][out["scores"] >= 0.5].cpu()
            real, shown = real + len(y["boxes"]), shown + len(boxes)
            if len(boxes) and len(y["boxes"]):
                over = box_iou(y["boxes"], boxes)
                while over.max() >= 0.5:
                    i, j = divmod(int(over.argmax()), over.shape[1])
                    over[i], over[:, j] = 0, 0
                    found += 1
    return f"found {found}/{real}, wrong {shown - found}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("set", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--knows", type=Path, help="start from what this trained model knows")
    parser.add_argument("--real", type=Path, help="real photos made by real.py")
    parser.add_argument("--times", type=int, default=15)
    parser.add_argument("--batch", type=int, default=4)
    args = parser.parse_args()
    torch.manual_seed(0)
    random.seed(0)
    files = sorted((args.set / "marks").glob("*.json"))
    files, held = files[:-HELD_BACK][: args.limit], files[-HELD_BACK:]
    real = sorted((args.real / "train/marks").glob("*.json")) if args.real else []
    pictures = Pictures(files + real * args.times, True, frozenset(real))
    train = Batches(pictures, args.batch, shuffle=True)
    tests = {"drawn": Batches(Pictures(held, False), args.batch, shuffle=False)}
    if args.real:
        photos = sorted((args.real / "exam/marks").glob("*.json"))
        tests["real"] = Batches(Pictures(photos, False), args.batch, shuffle=False)
    net = build().cuda()
    if args.knows:
        net.load_state_dict(torch.load(args.knows, weights_only=True))
        print("before:", "; ".join(f"{k} {check(net, t)}" for k, t in tests.items()), flush=True)
    steps = args.epochs * len(train)
    opt = torch.optim.AdamW(net.parameters(), 4e-4, weight_decay=0.02)
    plan = torch.optim.lr_scheduler.OneCycleLR(opt, 4e-4, total_steps=steps, pct_start=0.1)
    scale = torch.amp.GradScaler()
    parts = {"net": net, "opt": opt, "plan": plan, "scale": scale}
    progress, first = args.model.with_suffix(".progress"), 0
    if progress.exists():
        saved = torch.load(progress, weights_only=True)
        if saved["steps"] != steps:
            raise SystemExit(f"{progress} belongs to a run of another length; move it away first")
        first = saved["epoch"]
        for name, part in parts.items():
            part.load_state_dict(saved[name])
        print(f"going on after epoch {first}", flush=True)
    for epoch in range(first, args.epochs):
        net.train()
        start, total = time.time(), 0.0
        for xs, ys in train:
            with torch.autocast("cuda"):
                loss = sum(
                    net(
                        [x.cuda() for x in xs], [{k: v.cuda() for k, v in y.items()} for y in ys]
                    ).values()
                )
            opt.zero_grad()
            scale.scale(loss).backward()
            scale.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(net.parameters(), 5.0)
            scale.step(opt)
            scale.update()
            plan.step()
            total += float(loss.detach())
        took = time.time() - start
        seen = "; ".join(f"{k} {check(net, t)}" for k, t in tests.items())
        print(f"epoch {epoch + 1}: loss {total / len(train):.3f}, {took:.0f} s, {seen}", flush=True)
        torch.save(net.state_dict(), args.model)
        state = {name: part.state_dict() for name, part in parts.items()}
        fresh = progress.with_suffix(".new")  # replaced whole: a stop while saving loses nothing
        torch.save({"epoch": epoch + 1, "steps": steps, **state}, fresh)
        fresh.replace(progress)


if __name__ == "__main__":
    main()
