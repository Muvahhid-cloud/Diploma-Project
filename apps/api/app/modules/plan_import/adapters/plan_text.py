"""The texts on a floor plan (docs/recognizer.md, R4): room names and areas with their places.

On Windows the text reader of the system is used (English and Russian, as far as installed): free
and on this computer. Elsewhere there is none yet: rooms then get their names from their furniture
and the size from the doors, and the review says so."""

import io
import json
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from PIL import Image

from app.modules.plan_import.domain.plan_texts import PlanText, list_region

SCRIPT = Path(__file__).with_name("windows_text.ps1")
SIDE = 2000  # small letters read better on a larger picture
TIMEOUT_S = 30


def read_plan(png: bytes) -> list[PlanText]:
    """The texts of a floor plan; a list of rooms beside it is read a second time from closer."""
    texts = read_texts(png)
    region = list_region(texts)
    return texts if region is None else [*texts, *read_texts(png, region)]


def read_texts(
    png: bytes, region: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
) -> list[PlanText]:
    """Every line of text on the picture (or a part of it), once per language, placed on the
    whole picture; empty when nothing can read it."""
    if not _on_windows():
        return []
    with tempfile.TemporaryDirectory(prefix="plan-text-") as folder:
        picture, out = Path(folder) / "plan.png", Path(folder) / "texts.json"
        with Image.open(io.BytesIO(png)) as img:
            x0, y0, x1, y1 = region
            wide, high = img.size
            part = img.crop(
                (round(x0 * wide), round(y0 * high), round(x1 * wide), round(y1 * high))
            )
            k = SIDE / max(part.size)
            size = (max(1, round(part.width * k)), max(1, round(part.height * k)))
            part.convert("RGB").resize(size, Image.Resampling.LANCZOS).save(picture)
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)]
        try:
            subprocess.run(  # noqa: S603 - our own script, fixed arguments
                [*command, "-Picture", str(picture), "-Out", str(out)],
                check=True,
                capture_output=True,
                timeout=TIMEOUT_S,
            )
            rows = json.loads(out.read_text("utf-8"))
        except (OSError, subprocess.SubprocessError, ValueError):
            return []  # the plan can be built without its texts
    rows = rows if isinstance(rows, list) else [rows]
    return [_placed(_line(r), region) for r in rows if r]


def _on_windows() -> bool:
    """A function, so that the type check reads the code below on every system."""
    return sys.platform == "win32"


def _placed(t: PlanText, region: tuple[float, float, float, float]) -> PlanText:
    x0, y0, x1, y1 = region
    a, b, c, d = t.box
    w, h = x1 - x0, y1 - y0
    return replace(t, box=(x0 + a * w, y0 + b * h, x0 + c * w, y0 + d * h))


def _line(row: dict[str, object]) -> PlanText:
    x0, y0, x1, y1 = (float(v) for v in row["box"])  # type: ignore[attr-defined]
    wide, high = float(str(row["w"])), float(str(row["h"]))
    return PlanText(
        str(row["text"]), (x0 / wide, y0 / high, x1 / wide, y1 / high), str(row["lang"])
    )
