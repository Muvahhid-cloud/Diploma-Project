"""Image and PDF plans → a normalised picture for the AI reading (docs/plan-import.md, I2).

PDFs: the first page is rendered (pdfium) at a resolution where its longest side is about
`MAX_SIDE` pixels. Images (PNG, JPEG, WebP): checked by decoding them, converted to RGB and
scaled down to `MAX_SIDE`. The result is re-encoded as PNG (line drawings stay crisp). The
pixel size is kept: the fitter needs the image's aspect ratio.
"""

import io
from dataclasses import dataclass

import pypdfium2 as pdfium
from PIL import Image, UnidentifiedImageError

MAX_SIDE = 1800
MIN_SIDE = 200
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


class PlanImageError(Exception):
    code = "IMPORT_FILE_UNREADABLE"


@dataclass(frozen=True)
class PlanImage:
    png: bytes
    width: int
    height: int
    #: Pages in the source PDF (1 for images); only the first page is read.
    pages: int = 1

    @property
    def aspect(self) -> float:
        """Height / width."""
        return self.height / self.width


def _normalise(img: Image.Image, pages: int = 1) -> PlanImage:
    img = img.convert("RGB")
    longest = max(img.size)
    if longest < MIN_SIDE:
        raise PlanImageError(
            f"The image is only {img.size[0]} x {img.size[1]} pixels; a plan needs at least "
            f"{MIN_SIDE} pixels on its longest side."
        )
    if longest > MAX_SIDE:
        factor = MAX_SIDE / longest
        img = img.resize(
            (max(1, round(img.size[0] * factor)), max(1, round(img.size[1] * factor))),
            Image.Resampling.LANCZOS,
        )
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return PlanImage(out.getvalue(), img.size[0], img.size[1], pages)


def load_plan_image(data: bytes, suffix: str) -> PlanImage:
    suffix = suffix.lower()
    if suffix == ".pdf":
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as exc:
            raise PlanImageError("The PDF could not be opened.") from exc
        try:
            if len(pdf) == 0:
                raise PlanImageError("The PDF has no pages.")
            page = pdf[0]
            width, height = page.get_size()  # points (1/72 inch)
            scale = MAX_SIDE / max(width, height)
            bitmap = page.render(scale=scale)
            return _normalise(bitmap.to_pil(), pages=len(pdf))
        finally:
            pdf.close()
    if suffix in IMAGE_SUFFIXES:
        try:
            with Image.open(io.BytesIO(data)) as img:
                img.load()
                return _normalise(img)
        except (UnidentifiedImageError, OSError) as exc:
            raise PlanImageError("The image could not be read.") from exc
    raise PlanImageError(f"Unsupported file type {suffix}.")


#: A crop is enlarged until its longest side has this many pixels (small plans on a big sheet
#: read better at a larger size), never beyond MAX_SIDE.
CROP_MIN_SIDE = 1400


def crop_pixels(
    image: PlanImage, box: tuple[float, float, float, float]
) -> tuple[int, int, int, int]:
    """The pixel rectangle (left, top, right, bottom) of a box given as image fractions."""
    x0, y0, x1, y1 = box
    left, top = round(x0 * image.width), round(y0 * image.height)
    right = max(left + 1, round(x1 * image.width))
    bottom = max(top + 1, round(y1 * image.height))
    return left, top, right, bottom


def crop_aspect(image: PlanImage, box: tuple[float, float, float, float]) -> float:
    """Height / width of the crop (what the fitter needs for a plan read from a crop)."""
    left, top, right, bottom = crop_pixels(image, box)
    return (bottom - top) / (right - left)


def crop_plan_image(image: PlanImage, box: tuple[float, float, float, float]) -> PlanImage:
    """Cut a view out of the sheet (a floor plan, to be read on its own), enlarged if small."""
    with Image.open(io.BytesIO(image.png)) as img:
        part = img.convert("RGB").crop(crop_pixels(image, box))
    longest = max(part.size)
    if longest < CROP_MIN_SIDE:
        factor = min(CROP_MIN_SIDE, MAX_SIDE) / longest
        part = part.resize(
            (max(1, round(part.size[0] * factor)), max(1, round(part.size[1] * factor))),
            Image.Resampling.LANCZOS,
        )
    out = io.BytesIO()
    part.save(out, format="PNG", optimize=True)
    return PlanImage(out.getvalue(), part.size[0], part.size[1], image.pages)
