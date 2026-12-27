"""Our own trained plan reader (docs/recognizer.md, R4): a picture → the names of its pixels.

The trained models run in ONNX Runtime on this computer: no AI service, no cost per reading. The
runtime is imported only here and only when a plan is read, so the API starts without it."""

import io
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from app.modules.plan_import.domain.photo_look import HOUSE, PhotoSeen
from app.modules.plan_import.domain.plan_map import DigitExamples, Fractions, Names, room_numbers

Values = NDArray[np.float32]
#: A trained model: a picture (1, 3, height, width; 0..1) → a score per name and pixel.
Model = Callable[[Values], Values]
SIDE = 960  # the longest side the models read a plan at
#: Furniture is small: three looks find more of it. Rooms are read once, more looks join them.
THINGS_SIDES = (800, 960, 1120)
#: A whole page is looked at this wide for its areas, up to twice as wide for its walls.
PAGE_WIDTH = 640
PAGE_LONGEST = 3000
PHOTO_WIDTH = 640  # a photo of the house is looked at this wide
ROOF_VIEW = (96, 128)  # the roof model's look at the house, height and width


class RecognizerUnavailableError(Exception):
    """The runtime or a trained file is not on this computer."""


@lru_cache(maxsize=8)
def load_model(path: Path) -> Model:
    if not path.is_file():
        raise RecognizerUnavailableError(f"no trained model at {path}")
    try:
        import onnxruntime
    except ImportError as exc:
        raise RecognizerUnavailableError("onnxruntime is not installed") from exc
    options = onnxruntime.SessionOptions()
    # Every picture has another size: kept memory grew to 4 GB; without it, 0.4 GB and as fast.
    options.enable_cpu_mem_arena = False
    session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name

    def run(picture: Values) -> Values:
        return np.asarray(session.run(None, {name: picture})[0], np.float32)

    return run


def load_models(folder: Path, name: str) -> list[Model]:
    """Every trained model of one kind: `things.onnx`, `things-2.onnx`, ..."""
    return [
        load_model(p) for p in sorted(folder.glob(f"{name}*.onnx")) or [folder / f"{name}.onnx"]
    ]


def _shares(scores: Values) -> Values:
    """Softmax over the names."""
    e = np.exp(np.asarray(scores - scores.max(1, keepdims=True), np.float32))
    return np.asarray(e / e.sum(1, keepdims=True), np.float32)


def grey_of(png: bytes, shape: tuple[int, ...]) -> Values:
    """How bright the picture is (0..1), at the size of its map of names."""
    with Image.open(io.BytesIO(png)) as img:
        small = img.convert("L").resize((shape[1], shape[0]), Image.Resampling.BICUBIC)
    return np.asarray(np.asarray(small, np.float32) / 255, np.float32)


@lru_cache(maxsize=1)
def _digits(path: Path) -> DigitExamples:
    with np.load(path) as file:
        shapes = file["shapes"].astype(np.float32) / 127 - 1
        digits = file["digits"].astype(np.int64)
    return DigitExamples(shapes / np.linalg.norm(shapes, axis=1, keepdims=True), digits)


def numbers_of(png: bytes, data_dir: Path) -> list[tuple[int, Fractions]]:
    """The room numbers on a plan and where they stand."""
    with Image.open(io.BytesIO(png)) as img:
        k = 1600 / max(img.size)
        size = (max(1, round(img.width * k)), max(1, round(img.height * k)))
        small = img.convert("L").resize(size, Image.Resampling.LANCZOS)
    grey = np.asarray(np.asarray(small, np.float32) / 255, np.float32)
    return room_numbers(grey, _digits(data_dir / "recognizer" / "digits.npz"))


def _seen(model: Model, img: Image.Image, side: int) -> Values:
    """The share of every name at every pixel; the picture is read twice, the second time
    mirrored, as in the exams (docs/recognizer.md)."""
    k = side / max(img.size)
    size = (max(1, round(img.width * k)), max(1, round(img.height * k)))
    small = img.resize(size, Image.Resampling.BICUBIC)
    x = np.asarray((np.asarray(small, np.float32) / 255).transpose(2, 0, 1)[None], np.float32)
    seen = _shares(model(x)) + _shares(model(np.ascontiguousarray(x[..., ::-1])))[..., ::-1]
    return np.asarray(seen[0] / 2, np.float32)


def _sized(seen: Values, shape: tuple[int, ...]) -> Values:
    if seen.shape[1:] == shape:
        return seen
    size = (shape[1], shape[0])
    maps = [Image.fromarray(m).resize(size, Image.Resampling.BILINEAR) for m in seen]
    return np.stack([np.asarray(m, np.float32) for m in maps])


def names_of(models: Sequence[Model], png: bytes, sides: Sequence[int] = (SIDE,)) -> Names:
    """The most likely name of every pixel of the picture at `SIDE`: what all `models` see at
    all `sides`, averaged."""
    with Image.open(io.BytesIO(png)) as opened:
        img = opened.convert("RGB")
    k = SIDE / max(img.size)
    shape = (max(1, round(img.height * k)), max(1, round(img.width * k)))
    looks = [_sized(_seen(model, img, side), shape) for model in models for side in sides]
    return np.asarray(np.sum(looks, axis=0).argmax(0), np.int64)


def page_of(
    sheet: Sequence[Model], plan: Sequence[Model], png: bytes
) -> tuple[Names, Names, Values]:
    """A whole page: its areas (pictures, plans, texts), the walls on it, and how bright it is."""
    with Image.open(io.BytesIO(png)) as opened:
        img = opened.convert("RGB")
    long = max(img.size) / img.width
    wide = min(max(img.width, PAGE_WIDTH), 2 * PAGE_WIDTH, PAGE_LONGEST / long)
    areas = np.sum([_seen(m, img, round(PAGE_WIDTH * long)) for m in sheet], axis=0).argmax(0)
    parts = np.sum([_seen(m, img, round(wide * long)) for m in plan], axis=0).argmax(0)
    return areas.astype(np.int64), parts.astype(np.int64), grey_of(png, parts.shape)


def _house_view(shares: Values, colors: Values) -> Values:
    """The shares of the parts and the colours around the house, at the roof model's size, with
    empty edges: as it was trained (docs/recognizer.md)."""
    house = shares[list(HOUSE)].sum(0) > 0.5
    high, wide = house.shape
    rows = np.flatnonzero(house.sum(1) > 0.04 * wide)
    cols = np.flatnonzero(house.sum(0) > 0.04 * high)
    x0, y0, x1, y1 = 0, 0, wide, high
    if len(rows) >= 20 and len(cols) >= 20:
        y0, y1, x0, x1 = int(rows[0]), int(rows[-1]), int(cols[0]), int(cols[-1])
        more = int(0.08 * max(y1 - y0, x1 - x0))
        x0, y0, x1, y1 = max(0, x0 - more), max(0, y0 - more), x1 + more, y1 + more
    cut = np.concatenate([shares, colors.transpose(2, 0, 1)])[:, y0:y1, x0:x1]
    k = min(ROOF_VIEW[0] / cut.shape[1], ROOF_VIEW[1] / cut.shape[2])
    size = (max(1, round(cut.shape[1] * k)), max(1, round(cut.shape[2] * k)))
    out = np.zeros((len(cut), *ROOF_VIEW), np.float32)
    top, left = (ROOF_VIEW[0] - size[0]) // 2, (ROOF_VIEW[1] - size[1]) // 2
    out[:, top : top + size[0], left : left + size[1]] = _sized(cut, size)
    return out


def photo_of(house: Model, roof: Model, png: bytes) -> PhotoSeen:
    """A photo of the house: the names of its pixels, its colours and the kind of its roof."""
    with Image.open(io.BytesIO(png)) as opened:
        img = opened.convert("RGB")
    long = round(PHOTO_WIDTH * max(img.size) / img.width)
    shares = _seen(house, img, long)
    small = img.resize((shares.shape[2], shares.shape[1]), Image.Resampling.BICUBIC)
    colors = np.asarray(np.asarray(small, np.float32) / 255, np.float32)
    kinds = roof(_house_view(shares, colors)[None])[0]
    return PhotoSeen(shares.argmax(0).astype(np.int64), colors, tuple(float(v) for v in kinds))
