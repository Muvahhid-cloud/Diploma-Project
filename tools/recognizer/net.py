"""The window and door finder (docs/recognizer.md, R2): Faster R-CNN on a small ResNet-18.

Runs in its own environment with PyTorch, never in the API."""

import torch
from torchvision.models.detection import FasterRCNN
from torchvision.models.detection.anchor_utils import AnchorGenerator
from torchvision.models.detection.backbone_utils import resnet_fpn_backbone

KINDS = ("window", "door", "garage_door")  # label 0 is "nothing"
WIDTH = 800  # a facade picture is scaled to about this width


def build(backbone_weights: str | None = None) -> FasterRCNN:
    """`backbone_weights` None = it starts knowing nothing."""
    norm = {} if backbone_weights else {"norm_layer": torch.nn.BatchNorm2d}
    backbone = resnet_fpn_backbone(
        backbone_name="resnet18", weights=backbone_weights, trainable_layers=5, **norm
    )
    # Windows are small in a picture of a whole house: anchors start at 16 pixels.
    anchors = AnchorGenerator(tuple((s,) for s in (16, 32, 64, 128, 256)), ((0.5, 1.0, 2.0),) * 5)
    return FasterRCNN(
        backbone,
        num_classes=len(KINDS) + 1,
        rpn_anchor_generator=anchors,
        min_size=480,
        max_size=1000,
        box_detections_per_img=60,
        box_nms_thresh=0.35,
    )
