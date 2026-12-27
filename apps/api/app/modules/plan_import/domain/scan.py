"""What the scanner knows about each side of the house and how (docs/plan-import.md §6.18):
measured on a picture, seen at an angle, read by eye, or guessed because no picture shows it.
For the review only; never used for geometry. Pure."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.modules.building.specification import FacadeSide, Shell
from app.modules.plan_import.domain.marks import PictureMarks
from app.modules.plan_import.domain.marks_base import ViewSide

Basis = Literal["measured", "angled", "read", "guessed", "unknown"]
SIDES: tuple[ViewSide, ...] = ("front", "left", "right", "rear")


class ScannedSide(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facade: ViewSide
    basis: Basis
    windows: int
    doors: int  # entrance and glass doors, without garage doors


class ScanLine(BaseModel):
    """What was marked on the picture, as a closed outline in image fractions."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["wall", "roof", "opening"]
    points: list[tuple[float, float]]


def scan_lines(marks: PictureMarks | None) -> list[ScanLine]:
    """The marks as outlines to draw over the picture: walls, roofs, windows and doors."""
    if marks is None:
        return []
    out: list[ScanLine] = []

    def rect(kind: Literal["wall", "roof", "opening"], box: tuple[float, ...]) -> None:
        x0, y0, x1, y1 = box
        out.append(ScanLine(kind=kind, points=[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]))

    for v in marks.views:
        for b in v.boxes:
            rect("wall", (b.x0, b.eaves_y, b.x1, v.ground_y))
            if b.eaves_y - b.top_y > 0.002:
                rect("roof", (b.x0, b.top_y, b.x1, b.eaves_y))
        for g in v.gables:
            middle = (g.x0 + g.x1) / 2
            points = [(g.x0, g.eaves_y), (middle, g.top_y), (g.x1, g.eaves_y)]
            out.append(ScanLine(kind="roof", points=points))
        for o in v.openings:
            rect("opening", (o.x0, o.y0, o.x1, o.y1))
    for w in (w for a in marks.angled for w in a.walls):
        out.append(
            ScanLine(
                kind="wall",
                points=[
                    (w.left_x, w.left_top_y),
                    (w.right_x, w.right_top_y),
                    (w.right_x, w.right_bottom_y),
                    (w.left_x, w.left_bottom_y),
                ],
            )
        )
        for o in w.openings:
            rect("opening", (o.x0, o.y0, o.x1, o.y1))
    return out


def scan_sides(
    shell: Shell, marks: PictureMarks | None, guessed: list[FacadeSide]
) -> list[ScannedSide]:
    """Every side of the house, with the openings `shell` asks for there."""
    measured = {v.facade for v in marks.views} if marks else set()
    angled = {w.facade for a in marks.angled for w in a.walls} if marks else set()
    out = []
    for side in SIDES:
        here = [o for o in shell.openings if o.facade == side]
        basis: Basis = "unknown"
        if FacadeSide(side) in guessed:
            basis = "guessed"
        elif side in measured:
            basis = "measured"
        elif side in angled:
            basis = "angled"
        elif here:
            basis = "read"
        out.append(
            ScannedSide(
                facade=side,
                basis=basis,
                windows=sum(o.kind == "window" for o in here),
                doors=sum(o.kind != "window" for o in here),
            )
        )
    return out
