"""The what-is-what finder (docs/recognizer.md, R3): names every pixel of a house photo.

The eyes (ResNet-18 with a feature pyramid) are those of the window finder in net.py, so it starts
from what that model already knows about houses. Runs in its own environment, never in the API."""

from pathlib import Path

import torch
from net import build
from torch import nn
from torch.nn import functional as F  # noqa: N812

# The same names in the same order as `evals.recognizer.render.CLASSES` (a test compares them).
PARTS = (
    *("sky", "wall", "roof", "window", "door", "garage_door", "porch", "plant", "ground"),
    *("chimney", "fence", "neighbour", "vehicle", "person", "object"),
)
# The same for floor plans: `evals.recognizer.plans.PLAN_CLASSES`.
PLAN_PARTS = ("outside", "floor", "wall", "window", "door", "stair", "terrace")
# What stands in the rooms of a plan: `evals.recognizer.plans.THINGS`.
THINGS = (
    *("nothing", "bed", "sofa", "table", "chair", "tv", "cupboard", "kitchen", "desk"),
    *("toilet", "basin", "bath", "shower", "car"),
)
# What lies where on a whole page (sheets.py).
SHEET_PARTS = ("paper", "picture", "plan", "text")
HOUSE = ("wall", "roof", "window", "door", "garage_door", "porch", "chimney")
UNKNOWN = 255  # a pixel nobody named: teaches nothing
SIZE = 640  # a facade picture is scaled to about this width
MEAN, STD = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)


class PartsNet(nn.Module):
    def __init__(self, parts: int = len(PARTS)) -> None:
        super().__init__()
        self.backbone = build().backbone
        wide = 128
        self.sides = nn.ModuleList(
            nn.Sequential(
                nn.Conv2d(256, wide, 3, padding=1, bias=False), nn.BatchNorm2d(wide), nn.ReLU()
            )
            for _ in range(4)
        )
        # What a wall is depends on the whole scene: one summary of the picture joins every pixel.
        self.scene = nn.Sequential(nn.Conv2d(256, wide, 1), nn.ReLU())
        self.last = nn.Sequential(
            nn.Conv2d(wide * 2, wide, 3, padding=1, bias=False),
            nn.BatchNorm2d(wide),
            nn.ReLU(),
            nn.Dropout2d(0.1),
            nn.Conv2d(wide, parts, 1),
        )
        self.register_buffer("mean", torch.tensor(MEAN).view(1, 3, 1, 1), persistent=False)
        self.register_buffer("std", torch.tensor(STD).view(1, 3, 1, 1), persistent=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """Pictures in 0..1 -> a score for every part at every pixel."""
        levels = list(self.backbone((x - self.mean) / self.std).values())[:4]
        size = levels[0].shape[-2:]
        total = sum(
            F.interpolate(side(level), size, mode="bilinear", align_corners=False)
            for side, level in zip(self.sides, levels, strict=True)
        )
        scene = self.scene(F.adaptive_avg_pool2d(levels[-1], 1)).expand(-1, -1, *size)
        out = self.last(torch.cat([total, scene], 1))
        return F.interpolate(out, x.shape[-2:], mode="bilinear", align_corners=False)

    def learn_eyes(self, finder: Path) -> None:
        known = torch.load(finder, weights_only=True)
        eyes = {
            k.removeprefix("backbone."): v for k, v in known.items() if k.startswith("backbone.")
        }
        self.backbone.load_state_dict(eyes)
