"""What an AI reads from a floor-plan image (roadmap decision 21, docs/plan-import.md).

The scoped exception to rule 2: the AI reports **approximate room boxes** in image fractions
(0..1, origin at the image's top-left, y downwards), the **sizes written on the drawing**, names,
types, doors and window sides — never wall coordinates, thicknesses or ids. `fit.py` owns the
geometry. Untrusted until validated: Pydantic here, then the fitter's and the model's checks.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.building.enums import RoomType

Side = Literal["top", "bottom", "left", "right"]


class _Reading(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Box(_Reading):
    """A room's extent on the image, as fractions of the image width (x) and height (y)."""

    x0: float = Field(ge=0, le=1)
    y0: float = Field(ge=0, le=1)
    x1: float = Field(ge=0, le=1)
    y1: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> "Box":
        if self.x1 - self.x0 < 0.01 or self.y1 - self.y0 < 0.01:
            raise ValueError("a box must have x0 < x1 and y0 < y1 (fractions of the image)")
        return self


class ReadRoom(_Reading):
    ref: str = Field(pattern=r"^R[1-9][0-9]?$", description="R1, R2, … (unique)")
    name: str = Field(min_length=1, max_length=80, description="As written on the drawing.")
    room_type: RoomType | None = Field(
        default=None, description="Best matching type; null if unclear."
    )
    written_size: str | None = Field(
        default=None,
        max_length=40,
        description=(
            "The size text exactly as written on the drawing, e.g. '3.6M X 3.2M'; null if none."
        ),
    )
    width_m: float | None = Field(
        default=None,
        gt=0,
        le=40,
        description=(
            "The written size along the image's horizontal axis (meters); null if not written."
        ),
    )
    depth_m: float | None = Field(
        default=None,
        gt=0,
        le=40,
        description=(
            "The written size along the image's vertical axis (meters); null if not written."
        ),
    )
    area_m2: float | None = Field(
        default=None,
        gt=0,
        le=400,
        description="The room's area as written on the drawing (m²); null if not written.",
    )
    box: Box


class ReadDoor(_Reading):
    """A door between two rooms, or between a room and the outside."""

    a: str = Field(pattern=r"^R[1-9][0-9]?$")
    b: str = Field(pattern=r"^(R[1-9][0-9]?|outside)$")


class ReadWindow(_Reading):
    room: str = Field(pattern=r"^R[1-9][0-9]?$")
    side: Side = Field(description="The side of the room (as seen on the image) the window is on.")


class PlanReading(_Reading):
    is_floor_plan: bool = Field(description="False when the image is not a floor plan.")
    storey: str | None = Field(default=None, max_length=60, description="e.g. 'upper floor'.")
    overall_width_m: float | None = Field(
        default=None,
        gt=1,
        le=80,
        description=(
            "The overall dimension written along the image's horizontal axis (outer faces, "
            "meters); null if not written."
        ),
    )
    overall_depth_m: float | None = Field(
        default=None,
        gt=1,
        le=80,
        description="The overall dimension written along the image's vertical axis; or null.",
    )
    rooms: list[ReadRoom] = Field(default_factory=list, max_length=40)
    doors: list[ReadDoor] = Field(default_factory=list, max_length=80)
    windows: list[ReadWindow] = Field(default_factory=list, max_length=80)
    notes: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _refs(self) -> "PlanReading":
        refs = [r.ref for r in self.rooms]
        if len(set(refs)) != len(refs):
            raise ValueError("room refs must be unique")
        known = set(refs)
        for d in self.doors:
            if d.a not in known or (d.b != "outside" and d.b not in known):
                raise ValueError(f"door {d.a}-{d.b} refers to an unknown room")
        for w in self.windows:
            if w.room not in known:
                raise ValueError(f"window refers to an unknown room {w.room}")
        return self
