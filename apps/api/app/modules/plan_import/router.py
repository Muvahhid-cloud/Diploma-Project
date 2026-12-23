"""HTTP endpoints of the floor-plan import (docs/plan-import.md, I1d)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, UploadFile, status
from pydantic import ValidationError

from app.modules.auth.dependencies import CurrentUser, SessionDep
from app.modules.plan_import.domain.sheet import ImportReading
from app.modules.plan_import.schemas import ImportOptions, ImportPreviewOut, ImportRefineOut, Unit
from app.modules.plan_import.service import (
    MAX_FILE_BYTES,
    ImportReadingInvalidError,
    PlanImportService,
)
from app.modules.versions.schemas import VersionOut

router = APIRouter(prefix="/projects/{project_id}/imports", tags=["plan-import"])

FileField = Annotated[
    UploadFile, File(description="The drawing: DXF, or a PDF/PNG/JPG sheet read by the AI.")
]
UnitField = Annotated[Unit | None, Form(description="Overrides the drawing's unit.")]
HeightField = Annotated[float | None, Form(ge=2.4, le=4.0, description="Floor-to-floor height.")]
NameField = Annotated[str | None, Form(max_length=200)]
ReadingField = Annotated[
    str | None,
    Form(description="Images/PDFs: the `reading` returned by the preview (JSON)."),
]
WidthField = Annotated[
    float | None,
    Form(ge=4, le=60, description="Pictures only: the house's known width along the street (m)."),
]
PlanField = Annotated[
    str | None,
    Form(description="Images/PDFs: the floor plan (view ref, e.g. V2) to build from the sheet."),
]


def _options(
    unit: Unit | None,
    height: float | None,
    name: str | None,
    reading: str | None,
    plan: str | None,
    known_width: float | None = None,
) -> ImportOptions:
    parsed = None
    if reading:
        try:
            parsed = ImportReading.model_validate_json(reading)
        except ValidationError as exc:
            raise ImportReadingInvalidError(
                "The plan reading sent with the import is not valid; preview the drawing again.",
                details=[{"path": "/reading", "message": e["msg"]} for e in exc.errors()[:10]],
            ) from exc
    try:
        return ImportOptions(
            unit=unit,
            storey_height_m=height,
            name=name,
            reading=parsed,
            plan=plan,
            known_width_m=known_width,
        )
    except ValidationError as exc:
        raise ImportReadingInvalidError(
            "The chosen floor plan is not valid; preview the drawing again.",
            details=[{"path": "/plan", "message": e["msg"]} for e in exc.errors()[:10]],
        ) from exc


async def _read(file: UploadFile) -> tuple[str, bytes]:
    # Read at most one byte past the limit, so an oversized upload is refused without loading it.
    data = await file.read(MAX_FILE_BYTES + 1)
    return file.filename or "drawing", data


@router.post("/preview")
async def preview_import(
    project_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    file: FileField,
    unit: UnitField = None,
    storey_height_m: HeightField = None,
    known_width_m: WidthField = None,
    name: NameField = None,
    reading: ReadingField = None,
    plan: PlanField = None,
) -> ImportPreviewOut:
    """Recognise a drawing and show the building it would become. Nothing is stored."""
    file_name, data = await _read(file)
    return await PlanImportService(session).preview(
        user,
        project_id,
        file_name=file_name,
        data=data,
        options=_options(unit, storey_height_m, name, reading, plan, known_width_m),
    )


@router.post("/refine")
async def refine_import(
    project_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    file: FileField,
    reading: Annotated[str, Form(description="The preview's `reading` (JSON).")],
    snapshot: Annotated[UploadFile, File(description="PNG of BuildAI's 3D house (the app).")],
) -> ImportRefineOut:
    """N4 step 4: the AI compares BuildAI's 3D house with the picture on the sheet and returns
    the reading with a corrected design composition; preview with it to rebuild the house."""
    file_name, data = await _read(file)
    parsed = _options(None, None, None, reading, None).reading
    assert parsed is not None  # noqa: S101 - `reading` is required
    image = await snapshot.read(8 * 1024 * 1024 + 1)
    return await PlanImportService(session).refine(
        user, project_id, file_name=file_name, data=data, reading=parsed, snapshot=image
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_import(
    project_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    file: FileField,
    unit: UnitField = None,
    storey_height_m: HeightField = None,
    known_width_m: WidthField = None,
    name: NameField = None,
    reading: ReadingField = None,
    plan: PlanField = None,
) -> VersionOut:
    """Import a drawing as a new version (recognised again from the file, never from a client
    model). Refused while the recognised building has model errors."""
    file_name, data = await _read(file)
    return await PlanImportService(session).create(
        user,
        project_id,
        file_name=file_name,
        data=data,
        options=_options(unit, storey_height_m, name, reading, plan, known_width_m),
    )
