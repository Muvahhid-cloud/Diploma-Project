"""Writes a trained what-is-what model as the .onnx file the app runs (docs/recognizer.md, R4).

    python tools/recognizer/export.py --names plan plan-b.pt FOLDER/plan.onnx

Runs in the training environment, never in the API. The file takes a picture of any size."""

import argparse
from pathlib import Path

import onnx
import torch
from parts_net import PARTS, PLAN_PARTS, SHEET_PARTS, THINGS, PartsNet

NAMES = {"house": PARTS, "plan": PLAN_PARTS, "things": THINGS, "sheet": SHEET_PARTS}


def export(names: str, trained: Path, out: Path) -> None:
    net = PartsNet(len(NAMES[names])).eval()
    net.load_state_dict(torch.load(trained, map_location="cpu", weights_only=True))
    out.parent.mkdir(parents=True, exist_ok=True)
    free = {2: "height", 3: "width"}
    with torch.no_grad():
        torch.onnx.export(
            net,
            (torch.rand(1, 3, 640, 800),),
            str(out),
            input_names=["picture"],
            output_names=["scores"],
            dynamic_axes={"picture": free, "scores": free},
            opset_version=17,
            dynamo=False,
        )
    onnx.checker.check_model(str(out), full_check=True)


if __name__ == "__main__":
    ask = argparse.ArgumentParser(description=__doc__)
    ask.add_argument("trained", type=Path)
    ask.add_argument("out", type=Path)
    ask.add_argument("--names", choices=sorted(NAMES), required=True)
    a = ask.parse_args()
    export(a.names, a.trained, a.out)
    print(a.out, round(a.out.stat().st_size / 1e6, 1), "MB")
