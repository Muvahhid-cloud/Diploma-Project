"""DTOs of the floor-plan import API (docs/plan-import.md)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.plan_import.domain.reading import Box
from app.modules.plan_import.domain.scan import ScanLine, ScannedSide
from app.modules.plan_import.domain.sheet import VIEW_REF, BuildingFacts, ImportReading, ViewKind

Unit = Literal["mm", "cm", "m", "in", "ft"]


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True)


class PlanWarningOut(_Out):
    code: str
    message: str
    #: Plan position (meters) the warning is about, when it has one.
    at: tuple[float, float] | None = None


class ImportCounts(_Out):
    walls: int
    doors: int
    windows: int
    rooms: int


class SheetViewOut(_Out):
    ref: str
    kind: ViewKind
    title: str | None
    summary: str
    box: Box
    storey_index: int | None
    main_building: bool
    #: Floor plans: read on their own and selectable for the import.
    readable: bool


class SheetOut(_Out):
    """What the AI found on the whole sheet (images/PDFs, docs/plan-import.md §6.3)."""

    #: "1 floor plan, 2 elevations and 1 detail".
    summary: str
    views: list[SheetViewOut]
    building: BuildingFacts
    #: The floor plan the preview is built from (a view ref), or None.
    plan_view: str | None
    #: How the sheet's facts were used for the building (e.g. "Hip roof from the elevations").
    applied: list[str]
    #: Pictures of a house only: how each side of it is known (measured ... guessed).
    sides: list[ScannedSide] = Field(default_factory=list)
    #: What was marked on the picture, to draw over it.
    lines: list[ScanLine] = Field(default_factory=list)


class ImportPreviewOut(_Out):
    """What would be imported. Nothing is stored."""

    file_name: str
    #: How the plan was read: a CAD drawing's lines, or an AI reading of an image/PDF.
    source: Literal["drawing", "ai_reading"] = "drawing"
    unit: Unit
    #: Notes about how the file was read (e.g. a unit that had to be assumed).
    notes: list[str]
    counts: ImportCounts
    #: Recognition warnings: what could not be matched, with positions for the review.
    warnings: list[PlanWarningOut]
    #: The building the drawing becomes, or None when nothing usable was recognised.
    model: BuildingModel | None
    #: Model invariants and rules-profile findings, as for any version.
    issues: list[Issue]
    #: False while the model has errors (it can then not be imported).
    can_import: bool
    #: The AI reading (images/PDFs): sent back with the import, re-validated, no second AI call.
    reading: ImportReading | None = None
    ai_model: str | None = None
    #: Images/PDFs: every drawing on the sheet and the facts read from it.
    sheet: SheetOut | None = None


class ImportOptions(BaseModel):
    """Form fields sent with the drawing."""

    unit: Unit | None = None
    storey_height_m: float | None = Field(default=None, ge=2.4, le=4.0)
    name: str | None = Field(default=None, max_length=200)
    #: Images/PDFs: the reading returned by the preview.
    reading: ImportReading | None = None
    #: Images/PDFs: the floor plan (view ref) to build when the sheet has more than one.
    plan: str | None = Field(default=None, pattern=VIEW_REF)
    #: Pictures only (S2): one size the user knows, the house's overall width along the street
    #: (metres); the shell read from the pictures is scaled to it.
    known_width_m: float | None = Field(default=None, ge=4, le=60)


class ImportRefineOut(_Out):
    """The AI's comparison of the 3D house with the picture (N4 step 4): the reading with the
    corrected composition (send it back to the preview to rebuild) and what it saw differ."""

    reading: ImportReading
    differences: list[str]
    ai_model: str | None = None
