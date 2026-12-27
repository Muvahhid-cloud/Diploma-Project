"""The roof finder (docs/recognizer.md, "The roof from the photo"): what kind of roof a photo shows.

It looks at what the what-is-what finder (parts_net.py) says about the house, not only at the
photo: drawn houses and real ones look alike there, so it can learn from drawings."""

import torch
from torch import nn

# In the order of `photo_look.ROOF_KINDS`: a gable is learned from its end and its long side.
KINDS = ("flat", "hip", "shed", "gable_end", "gable_side")
SHAPE = (18, 96, 128)  # the shares of the 15 parts, then red, green, blue


def _pooling(size: int, parts: int) -> torch.Tensor:
    """Means over `parts` even stretches of `size` (adaptive pooling as a matrix, for ONNX)."""
    m = torch.zeros(parts, size)
    for i in range(parts):
        a, b = i * size // parts, -(-(i + 1) * size // parts)
        m[i, a:b] = 1 / (b - a)
    return m


class RoofNet(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        layers: list[nn.Module] = []
        width = SHAPE[0]
        for wide in (32, 64, 96, 128):
            for _ in range(2):
                layers += [nn.Conv2d(width, wide, 3, padding=1, bias=False)]
                layers += [nn.BatchNorm2d(wide), nn.ReLU()]
                width = wide
            layers.append(nn.MaxPool2d(2))
        self.eyes = nn.Sequential(*layers)
        self.last = nn.Sequential(
            *(nn.Flatten(), nn.Dropout(0.4), nn.Linear(width * 4 * 6, 128), nn.ReLU()),
            *(nn.Dropout(0.4), nn.Linear(128, len(KINDS))),
        )
        self.register_buffer("down", _pooling(SHAPE[1] // 16, 4), persistent=False)
        self.register_buffer("across", _pooling(SHAPE[2] // 16, 6), persistent=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.last(self.down @ self.eyes(x) @ self.across.T)


class Together(nn.Module):
    """Several trained nets, each looking twice (the second time mirrored): the mean share."""

    def __init__(self, nets: list[RoofNet]) -> None:
        super().__init__()
        self.nets = nn.ModuleList(nets)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        looks = [net(v).softmax(1) for net in self.nets for v in (x, x.flip(3))]
        return torch.stack(looks).mean(0)
