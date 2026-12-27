"""What an AI reads from a whole drawing sheet (docs/plan-import.md §6.3, I3).

A sheet often holds more than one floor plan: elevations, sections, a site plan, details,
sketches, notes. The sheet reading lists every view with its kind and approximate box (image
fractions, like room boxes in `reading.py`) and the building facts that are **written or drawn**
on the sheet (storeys, heights, roof shape and pitch, garage, materials). Each floor-plan view is
then cropped and read on its own (`PlanReading`); `ImportReading` carries the sheet reading and
those plan readings back and forth between preview and import.

The scoped exception to rule 2 (decision 21) is unchanged: boxes are approximate positions on the
image, never geometry. Facts are hints the builder may use (storey height, roof type) and that the
review shows; they are untrusted until validated here and by the model checks.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.modules.building.enums import RoofType
from app.modules.building.primitives import HexColor
from app.modules.building.specification import (
    ArchitecturalStyle,
    Balcony,
    Composition,
    CrossGable,
    FacadeMaterial,
    Porch,
    RoofBand,
    Shell,
    ShellChimney,
    ShellFace,
    ShellOpening,
    ShellVolume,
)
from app.modules.plan_import.domain.marks import PictureMarks
from app.modules.plan_import.domain.reading import Box, PlanReading
from app.modules.plan_import.domain.things import Seen

ViewKind = Literal[
    "floor_plan",
    "elevation",
    "section",
    "render",
    "site_plan",
    "roof_plan",
    "foundation_plan",
    "detail",
    "sketch",
    "schedule",
    "notes",
    "other",
]

#: Singular and plural label of each view kind (the review's wording).
VIEW_KIND_LABELS: dict[str, tuple[str, str]] = {
    "floor_plan": ("floor plan", "floor plans"),
    "elevation": ("elevation", "elevations"),
    "section": ("section", "sections"),
    "render": ("3D view", "3D views"),
    "site_plan": ("site plan", "site plans"),
    "roof_plan": ("roof plan", "roof plans"),
    "foundation_plan": ("foundation plan", "foundation plans"),
    "detail": ("detail", "details"),
    "sketch": ("sketch", "sketches"),
    "schedule": ("schedule", "schedules"),
    "notes": ("notes", "notes"),
    "other": ("other drawing", "other drawings"),
}

VIEW_REF = r"^V[1-9][0-9]?$"


class _Sheet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SheetView(_Sheet):
    """One drawing on the sheet."""

    ref: str = Field(pattern=VIEW_REF, description="V1, V2, … (unique)")
    kind: ViewKind
    title: str | None = Field(
        default=None, max_length=80, description="The view's title as written; null if none."
    )
    box: Box = Field(description="The view's extent on the sheet (fractions of the image).")
    summary: str = Field(
        default="", max_length=240, description="One short sentence: what the view shows."
    )
    storey_index: int | None = Field(
        default=None,
        ge=0,
        le=9,
        description="Floor plans: 0 = ground floor, 1 = first floor above, …; null if unclear.",
    )
    main_building: bool = Field(
        default=True,
        description="False for a view of another building or an unrelated example/sketch.",
    )


Facade = Literal["front", "rear", "left", "right"]
PlanSide = Literal["top", "bottom", "left", "right"]


class Span(_Sheet):
    """A stretch along an elevation, as fractions of the building's drawn width on it: 0 = the
    building's left end, 1 = its right end (as seen on the drawing)."""

    u0: float = Field(ge=0, le=1)
    u1: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> "Span":
        if self.u1 - self.u0 < 0.005:
            raise ValueError("a span needs u0 < u1 (fractions of the building width)")
        return self


class ElevationOpening(_Sheet):
    storey: int = Field(ge=0, le=9, description="0 = ground floor, 1 = the floor above, …")
    #: tall_window: one glazed strip running from this storey up through the next (§6.9).
    kind: Literal["window", "door", "garage_door", "tall_window"]
    span: Span


class ElevationPart(_Sheet):
    """One volume of the building along an elevation (§6.7): the main block, a lower wing, an
    open covered terrace or porch (roof on posts, no walls in front)."""

    span: Span
    storeys: int = Field(ge=1, le=3)
    kind: Literal["enclosed", "covered_terrace"] = "enclosed"
    #: What an enclosed lower wing is used as (§6.9); null = unknown (a living room).
    use: Literal["living", "bedroom", "kitchen", "dining", "study", "storage", "utility"] | None = (
        None
    )
    #: A covered terrace with a railing (glass or bars) along its open sides.
    railing: bool = False


class ElevationCanopy(_Sheet):
    """A flat canopy over an opening (cantilevered from the facade), on this storey."""

    storey: int = Field(ge=0, le=9)
    span: Span


class ElevationReading(_Sheet):
    """What one elevation view shows of the building's outside (positions are approximate
    fractions of the drawn building width, never coordinates)."""

    view: str = Field(pattern=VIEW_REF)
    facade: Facade | None = Field(
        default=None, description="Which facade it shows; null if unclear."
    )
    storeys: int | None = Field(default=None, ge=1, le=10)
    openings: list[ElevationOpening] = Field(default_factory=list, max_length=40)
    garage: Span | None = Field(
        default=None, description="Where a garage volume stands along this elevation."
    )
    garage_storeys: int | None = Field(default=None, ge=1, le=3)
    #: Massing (§6.7): the overall width written on this elevation (outer faces, meters), the
    #: volumes along it, and flat canopies. Approximate fractions, never coordinates.
    width_m: float | None = Field(default=None, ge=3, le=80)
    parts: list[ElevationPart] = Field(default_factory=list, max_length=8)
    canopies: list[ElevationCanopy] = Field(default_factory=list, max_length=6)
    #: Chimney stacks seen above the roof, as spans along this elevation (§6.9).
    chimneys: list[Span] = Field(default_factory=list, max_length=3)


def _valid(model: type[BaseModel], value: object) -> bool:
    try:
        model.model_validate(value)
    except ValidationError:
        return False
    return True


def _why(model: type[BaseModel], value: object) -> str:
    try:
        model.model_validate(value)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = "/".join(str(p) for p in first.get("loc", ()))
        return f"{where}: {first.get('msg', '')}".strip(": ")[:120]
    return ""


def sanitize_shell(raw: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """The valid part of a shell an AI answered: each volume, band, face, gable and chimney is
    checked on its own and left out (and named) when invalid or when it names a volume that
    was left out; None when no house volume remains. Deterministic; numbers are never
    changed."""
    dropped: list[str] = []
    volumes: list[Any] = []
    keys: set[str] = set()
    for i, v in enumerate(raw.get("volumes") or []):
        if not _valid(ShellVolume, v):
            dropped.append(f"volume {i + 1} ({_why(ShellVolume, v)})")
        elif v["key"] in keys:
            dropped.append(f"volume {i + 1} (its key {v['key']} repeats)")
        else:
            volumes.append(v)
            keys.add(v["key"])
    if not any(not v.get("garage") for v in volumes):
        # A house over its garage read as one garage box: the house is kept (its rooms over the
        # garage), the garage itself is not.
        tall = [v for v in volumes if v.get("garage") and v.get("storeys", 1) > 1]
        if tall:
            volumes = [{**v, "garage": False} if v is tall[0] else v for v in volumes]
            dropped.append(f"the garage under {tall[0]['key']} (the box was read as all garage)")
    if not any(not v.get("garage") for v in volumes):
        read = len(raw.get("volumes") or [])
        return None, [*dropped, f"the shell ({read} volume(s) read, no house volume left)"]
    parts: dict[str, list[Any]] = {}
    for name, model in (
        ("bands", RoofBand),
        ("faces", ShellFace),
        ("gables", CrossGable),
        ("chimneys", ShellChimney),
        ("openings", ShellOpening),
    ):
        kept = []
        for i, item in enumerate(raw.get(name) or []):
            volume = item.get("volume") if isinstance(item, dict) else None
            if not _valid(model, item):
                dropped.append(f"{name[:-1]} {i + 1} ({_why(model, item)})")
            elif volume is not None and volume not in keys:
                dropped.append(f"{name[:-1]} {i + 1} (unknown volume {volume})")
            else:
                kept.append(item)
        parts[name] = kept
    entrance = raw.get("entrance")
    houses = {v["key"] for v in volumes if not v.get("garage")}
    if entrance is not None and entrance not in houses:
        dropped.append(f"the entrance volume {entrance}")
        entrance = None
    shell = {"volumes": volumes, **parts, "entrance": entrance}
    if not _valid(Shell, shell):
        return None, [*dropped, f"the shell ({_why(Shell, shell)})"]
    return shell, dropped


class ShellEvidence(_Sheet):
    """How one part of the read shell was known (S2): `part` is a JSON pointer into `shell`
    (e.g. "/volumes/1", "/volumes/0/roof", "/bands/0"); seen = clearly visible, estimated =
    visible but its size or position judged by eye, guessed = hidden (e.g. the rear)."""

    part: str = Field(pattern=r"^(/[a-z0-9_]+)+$", max_length=80)
    basis: Literal["seen", "estimated", "guessed"]
    note: str | None = Field(default=None, max_length=160)


class BuildingFacts(_Sheet):
    """What the sheet says about the building. Only written or clearly drawn facts; null = not
    shown. Heights and pitch are numbers written on the sheet, never measured from the picture."""

    storeys: int | None = Field(
        default=None, ge=1, le=10, description="Storeys above ground seen on elevations/plans."
    )
    floor_to_floor_m: float | None = Field(default=None, ge=2.0, le=6.0)
    ceiling_height_m: float | None = Field(default=None, ge=2.0, le=5.0)
    roof_type: RoofType | None = None
    roof_pitch_deg: float | None = Field(default=None, gt=0, le=75)
    garage: bool | None = None
    facade_materials: list[str] = Field(default_factory=list, max_length=8)
    roof_material: str | None = Field(default=None, max_length=80)
    #: Other facts written on the sheet (e.g. "Colorbond garage door"), short sentences.
    facts: list[str] = Field(default_factory=list, max_length=12)
    #: Which side of the main floor plan (as drawn) the front elevation shows.
    plan_front_side: PlanSide | None = None
    #: Appearance as drawn or rendered (decision 22): the main facade's material and colour,
    #: the roof covering's colour and the window frames' colour (hex as seen).
    facade_material: FacadeMaterial | None = None
    facade_color: HexColor | None = None
    roof_color: HexColor | None = None
    window_frame_color: HexColor | None = None
    #: Only when the sheet has no floor plan of the main building (photos, renders, elevations
    #: alone): estimates a plan is designed from (§6.6). Approximate, never geometry.
    architectural_style: ArchitecturalStyle | None = None
    estimated_width_m: float | None = Field(default=None, ge=4, le=40)
    estimated_depth_m: float | None = Field(default=None, ge=4, le=40)
    estimated_bedrooms: int | None = Field(default=None, ge=1, le=8)
    #: The building's look as combinable parts (N4 step 2, decision 24), read from renders,
    #: photos and elevations: volume offsets, face skins and opening patterns, roof edge, main
    #: volume size — front/rear/left/right as seen from the entrance. Null if not shown.
    composition: Composition | None = None
    #: The covered entrance porch and the balconies seen (spec 1.5.0 shapes: roof, posts,
    #: covered balconies); the designed house gets them (pictures-only path, §6.6).
    porch: Porch | None = None
    #: The garage stands inside the main block, under its upper storey or main roof
    #: (spec 1.5.0 features.garage.integrated), not as a lower annex beside it.
    garage_integrated: bool | None = None
    balconies: list[Balcony] = Field(default_factory=list, max_length=4)
    #: The outside shell (S2, decision 25): only when the sheet has no floor plan of the main
    #: building. Every box of the house with its position and size in metres (street frame),
    #: its storeys and roof; roof bands; skins and window patterns per face. The engine builds
    #: it (layout/shell.py); `shell_evidence` says how each part was known.
    shell: Shell | None = None
    shell_evidence: list[ShellEvidence] = Field(default_factory=list, max_length=40)
    #: Parts of the shell the reading gave that were not valid and were left out (filled while
    #: reading, so one bad part never costs the whole reading; listed in the review).
    shell_dropped: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="before")
    @classmethod
    def _tolerant_shell(cls, data: object) -> object:
        if isinstance(data, dict) and isinstance(data.get("shell"), dict):
            shell, dropped = sanitize_shell(data["shell"])
            evidence = [e for e in data.get("shell_evidence") or [] if _valid(ShellEvidence, e)][
                :40
            ]
            data = {
                **data,
                "shell": shell,
                "shell_evidence": evidence,
                "shell_dropped": [*(data.get("shell_dropped") or []), *dropped][:30],
            }
        return data

    @field_validator("facade_color", "roof_color", "window_frame_color", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v


class SheetReading(_Sheet):
    is_architectural: bool = Field(
        description="False when the image is not an architectural drawing at all."
    )
    views: list[SheetView] = Field(default_factory=list, max_length=16)
    building: BuildingFacts = Field(default_factory=BuildingFacts)
    elevations: list[ElevationReading] = Field(default_factory=list, max_length=6)
    notes: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _refs(self) -> "SheetReading":
        refs = [v.ref for v in self.views]
        if len(set(refs)) != len(refs):
            raise ValueError("view refs must be unique")
        kinds = {v.ref: v.kind for v in self.views}
        for e in self.elevations:
            if kinds.get(e.view) not in ("elevation", "section", "render"):
                raise ValueError(f"elevation reading {e.view} is not an elevation view")
        return self

    def elevation(self, facade: Facade) -> ElevationReading | None:
        return next((e for e in self.elevations if e.facade == facade), None)

    def floor_plans(self) -> list[SheetView]:
        """The main building's floor plans, lowest storey first (unknown storeys last)."""
        plans = [v for v in self.views if v.kind == "floor_plan" and v.main_building]
        return sorted(plans, key=lambda v: (v.storey_index is None, v.storey_index or 0, v.ref))


class DrawnOpening(_Sheet):
    """A door or window where it is drawn (fractions of the crop), its width along the wall."""

    room: str = Field(pattern=r"^R[1-9][0-9]?$")
    #: The other room or "outside" (a door), or the room's side (a window).
    other: str = Field(pattern=r"^(R[1-9][0-9]?|outside|top|bottom|left|right)$")
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)


class SheetPlan(_Sheet):
    """A floor-plan view read on its own, from the crop `crop` of the sheet."""

    view: str = Field(pattern=VIEW_REF)
    crop: Box
    reading: PlanReading
    #: From our own plan reader only (docs/recognizer.md, R4): further boxes of angled rooms, by
    #: room ref; openings where they are drawn; what stands in the rooms; and how wide the crop
    #: is as measured from its doors.
    more_boxes: dict[str, list[Box]] = Field(default_factory=dict, max_length=40)
    openings: list[DrawnOpening] = Field(default_factory=list, max_length=200)
    seen: list[Seen] = Field(default_factory=list, max_length=400)
    width_m: float | None = Field(default=None, gt=1, le=200)
    #: How thick the outer walls are drawn, as a share of the crop's width.
    outer_wall: float | None = Field(default=None, gt=0, le=0.2)
    #: Where stairs are drawn, the largest first.
    stairs: list[Box] = Field(default_factory=list, max_length=4)
    #: Rooms (by ref) whose use nobody wrote: it was guessed from the furniture.
    guessed: list[str] = Field(default_factory=list, max_length=40)

    def spots(self) -> dict[tuple[str, str], list[tuple[float, float, float]]]:
        """The drawn openings as `fit_reading(spots=...)` takes them."""
        out: dict[tuple[str, str], list[tuple[float, float, float]]] = {}
        for o in self.openings:
            out.setdefault((o.room, o.other), []).append((o.x, o.y, o.width))
        return out


class ImportReading(_Sheet):
    """Everything the AI read from an image/PDF; sent back with the import (no second call)."""

    sheet: SheetReading
    plans: list[SheetPlan] = Field(default_factory=list, max_length=4)
    #: Pictures only (decision 26): where the shell's parts are on the picture; its sizes and
    #: openings are measured from them when the house is built (`marks.measure_shell`).
    marks: PictureMarks | None = None
    #: How the reading went (e.g. a floor plan that could not be read and was left out).
    notes: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _views(self) -> "ImportReading":
        known = {v.ref for v in self.sheet.views}
        for p in self.plans:
            if p.view not in known:
                raise ValueError(f"plan reading refers to an unknown view {p.view}")
        return self

    def plan(self, view: str | None) -> SheetPlan | None:
        """The plan to build: the requested view, else the lowest storey with rooms."""
        if view is not None:
            return next((p for p in self.plans if p.view == view), None)
        order = {v.ref: i for i, v in enumerate(self.sheet.floor_plans())}
        usable = [p for p in self.plans if p.reading.is_floor_plan and p.reading.rooms]
        usable.sort(key=lambda p: (order.get(p.view, len(order)), -len(p.reading.rooms)))
        return usable[0] if usable else None


def crop_box(view: SheetView, *, margin: float = 0.03, whole_sheet: bool = False) -> Box:
    """The part of the sheet a floor plan is read from: its box plus a margin (AI boxes are a
    few percent off), or the whole sheet when the plan fills most of it."""
    if whole_sheet:
        return Box(x0=0, y0=0, x1=1, y1=1)
    b = view.box
    return Box(
        x0=round(max(0.0, b.x0 - margin), 4),
        y0=round(max(0.0, b.y0 - margin), 4),
        x1=round(min(1.0, b.x1 + margin), 4),
        y1=round(min(1.0, b.y1 + margin), 4),
    )


def sheet_summary(sheet: SheetReading) -> str:
    """'1 floor plan, 2 elevations and 1 detail' (the review's one-line description)."""
    counts: dict[str, int] = {}
    for v in sheet.views:
        counts[v.kind] = counts.get(v.kind, 0) + 1
    parts = []
    for kind, (one, many) in VIEW_KIND_LABELS.items():
        n = counts.get(kind, 0)
        if n:
            parts.append(f"{n} {one if n == 1 else many}")
    if not parts:
        return "no drawings"
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


#: Floor-to-floor heights the importer builds (the import form's range).
STOREY_HEIGHT_RANGE = (2.4, 4.0)


@dataclass(frozen=True)
class SheetChoices:
    """What the sheet's facts change in the building, and how it was decided (for the review)."""

    storey_height: float | None
    roof_type: RoofType
    roof_pitch_deg: float | None
    applied: list[str]


def sheet_choices(
    facts: BuildingFacts, *, user_storey_height: float | None, floor_slab_thickness: float
) -> SheetChoices:
    """Turn written facts into build options. The user's own storey height always wins; a
    written height outside the importer's range is reported, not clamped."""
    applied: list[str] = []
    lo, hi = STOREY_HEIGHT_RANGE
    height = user_storey_height
    if height is None:
        written = facts.floor_to_floor_m
        source = "floor-to-floor height"
        if written is None and facts.ceiling_height_m is not None:
            written = round(facts.ceiling_height_m + floor_slab_thickness, 3)
            source = f"ceiling height ({facts.ceiling_height_m:g} m) plus the floor"
        if written is not None and lo <= written <= hi:
            height = written
            applied.append(f"Storey height {written:g} m from the written {source}.")
        elif written is not None:
            applied.append(
                f"The written {source} ({written:g} m) is outside {lo:g}-{hi:g} m; "
                "the default storey height is used."
            )
    roof = facts.roof_type or RoofType.FLAT
    pitch = facts.roof_pitch_deg if roof != RoofType.FLAT else None
    if facts.roof_type is not None and roof != RoofType.FLAT:
        written_pitch = f", {pitch:g}° as written" if pitch else ""
        applied.append(f"{roof.value.capitalize()} roof from the pictures{written_pitch}.")
    return SheetChoices(height, roof, pitch, applied)


class ShellOpeningsReading(_Sheet):
    """The second call of a pictures-only read (S4): the openings on the shell's boxes. Each
    entry is checked on its own; invalid ones are left out and named in `dropped`."""

    openings: list[ShellOpening] = Field(default_factory=list, max_length=80)
    dropped: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="before")
    @classmethod
    def _tolerant(cls, data: object) -> object:
        if isinstance(data, dict) and isinstance(data.get("openings"), list):
            kept, dropped = [], []
            for i, item in enumerate(data["openings"][:80]):
                if _valid(ShellOpening, item):
                    kept.append(item)
                else:
                    dropped.append(f"opening {i + 1} ({_why(ShellOpening, item)})")
            data = {**data, "openings": kept, "dropped": dropped[:30]}
        return data
