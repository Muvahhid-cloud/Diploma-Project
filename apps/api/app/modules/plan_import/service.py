"""Floor-plan import use cases (docs/plan-import.md, I1d + I2).

`preview` reads a drawing and returns the building it would become, with every warning and
finding; nothing is stored. Two ways of reading:

- DXF (CAD): the deterministic recognizer reads the drawing's lines.
- Images and PDFs: an AI vision model reads the whole sheet — every drawing on it (floor plans,
  elevations, sections, details, …) and the building facts written on it — then each floor plan
  is cropped and read on its own (`ai.plan_reading`, roadmap decision 21, §6.3). The
  deterministic fitter turns the chosen plan's reading into a drawing, then the same recognizer
  and builder; the sheet's heights and roof shape become build options. The reading is returned
  with the preview.

`create` never trusts a client model: DXF files are recognised again; for images/PDFs the
preview's reading is sent back, validated again and fitted again (no second AI call, so the
import is exactly what was reviewed). Saved as a new version (`source: import`) when the model
has no errors.
"""

import asyncio
import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePath
from typing import Any, Literal

from fastapi import status
from pydantic import ValidationError
from shapely.geometry import Polygon
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError
from app.modules.ai.errors import AIConfigurationError, AIProviderError
from app.modules.ai.plan_reading import (
    PlanReadingError,
    check_composition,
    check_shell,
    read_sheet,
)
from app.modules.ai.providers import get_ai_provider
from app.modules.ai.structured import AIImage
from app.modules.auth.models import User
from app.modules.building.elements import Door, Roof, Room, Wall, Window
from app.modules.building.enums import RoofType, RoomType
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.specification import Composition, Shell, Targets
from app.modules.building.validation import validate_model
from app.modules.layout.compose import Compass, compose_existing
from app.modules.layout.config import DEFAULT_CONFIG, LayoutConfig
from app.modules.layout.engine import LayoutError, generate_layout
from app.modules.plan_import.adapters.dxf import DxfReadError, read_dxf
from app.modules.plan_import.adapters.image import (
    IMAGE_SUFFIXES,
    PlanImage,
    PlanImageError,
    crop_aspect,
    crop_plan_image,
    load_plan_image,
)
from app.modules.plan_import.adapters.plan_text import read_plan
from app.modules.plan_import.adapters.recognizer import (
    THINGS_SIDES,
    RecognizerUnavailableError,
    grey_of,
    load_model,
    load_models,
    names_of,
    numbers_of,
    page_of,
    photo_of,
)
from app.modules.plan_import.domain.build import BuildOptions, build_model
from app.modules.plan_import.domain.complete import CompleteOptions, complete_building
from app.modules.plan_import.domain.consensus import facts_of as consensus_facts
from app.modules.plan_import.domain.dress import dress
from app.modules.plan_import.domain.elevations import (
    Appearance,
    BuildHints,
    appearance,
    build_hints,
)
from app.modules.plan_import.domain.fit import (
    FitConfig,
    FitResult,
    GarageHint,
    apply_room_types,
    fit_reading,
)
from app.modules.plan_import.domain.from_picture import (
    PlanProgram,
    apply_look,
    program_from_plan,
    shows_the_house,
    spec_from_pictures,
    spec_from_shell,
)
from app.modules.plan_import.domain.hidden import complete_hidden_sides
from app.modules.plan_import.domain.marks import measure_shell
from app.modules.plan_import.domain.massing import Massing, labelled, read_massing
from app.modules.plan_import.domain.own_reading import (
    has_furniture,
    one_scale,
    plan_of,
    reading_of,
    wall_config,
)
from app.modules.plan_import.domain.photo_look import PhotoLook, look_of, pictures_on
from app.modules.plan_import.domain.plan_map import Fractions
from app.modules.plan_import.domain.plan_page import plans_on
from app.modules.plan_import.domain.plan_texts import floor_written
from app.modules.plan_import.domain.reading import Box, PlanReading
from app.modules.plan_import.domain.recognize import (
    ImportedPlan,
    PlanWarning,
    RecognizeConfig,
    recognize,
)
from app.modules.plan_import.domain.scan import ScannedSide, scan_lines, scan_sides
from app.modules.plan_import.domain.sheet import (
    ImportReading,
    SheetChoices,
    SheetPlan,
    SheetReading,
    sheet_choices,
    sheet_summary,
)
from app.modules.plan_import.domain.stack import (
    Bounds,
    PlanShape,
    Storey,
    facades,
    line_up,
    moved,
    outline_of,
    shifted,
    stack_storeys,
)
from app.modules.plan_import.domain.stretch import stretch_to
from app.modules.plan_import.domain.things import place_things
from app.modules.plan_import.schemas import (
    ImportCounts,
    ImportOptions,
    ImportPreviewOut,
    ImportRefineOut,
    PlanWarningOut,
    SheetOut,
    SheetViewOut,
    Unit,
)
from app.modules.projects.models import Project
from app.modules.projects.service import ProjectService
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile
from app.modules.versions.schemas import GenerationReport, VersionOut
from app.modules.versions.service import VersionService
from app.shared.data_files import material_ids, material_palette, rules_profile

MAX_FILE_BYTES = 20 * 1024 * 1024
RASTER = {".pdf", *IMAGE_SUFFIXES}
SUPPORTED = {".dxf", *RASTER}
#: Layout seed for houses designed from pictures (fixed: preview and import build the same).
PICTURE_SEED = 1
#: Our own reader finds rooms by their walls, so a narrow one (a WC) is real, not a misread box.
OWN_FIT = FitConfig(min_room=0.6, snap_m=0.02)
#: The fitter draws walls of two known thicknesses; two walls close together are not a thick one.
OWN_WALLS = RecognizeConfig(
    empty_gaps_are_doors=False, max_thickness=DEFAULT_CONFIG.exterior_wall_thickness + 0.02
)


class ImportFormatUnsupportedError(AppError):
    status_code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    code = "IMPORT_FORMAT_UNSUPPORTED"


class ImportFileTooLargeError(AppError):
    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    code = "IMPORT_FILE_TOO_LARGE"


class ImportFileUnreadableError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "IMPORT_FILE_UNREADABLE"


class ImportModelInvalidError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "IMPORT_MODEL_INVALID"


class ImportReadingInvalidError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "IMPORT_READING_INVALID"


class ImportNotAPlanError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "IMPORT_NOT_A_PLAN"


class ImportAIUnavailableError(AppError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "AI_UNAVAILABLE"


class ImportAITimeoutError(AppError):
    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    code = "AI_TIMEOUT"


@dataclass(frozen=True)
class _Result:
    unit: Unit
    notes: list[str]
    plan: ImportedPlan
    model: BuildingModel | None
    issues: list[Issue]
    source: Literal["drawing", "ai_reading"] = "drawing"
    reading: ImportReading | None = None
    ai_model: str | None = None
    sheet: SheetOut | None = None

    @property
    def can_import(self) -> bool:
        return self.model is not None and not any(i.severity == "error" for i in self.issues)


def _suffix(file_name: str) -> str:
    return PurePath(file_name).suffix.lower()


def check_upload(file_name: str, size: int) -> None:
    suffix = _suffix(file_name)
    if suffix == ".dwg":
        raise ImportFormatUnsupportedError(
            "DWG files cannot be read directly. Save the drawing as DXF in your CAD program "
            "(File → Save As → DXF), or export it as PDF, and upload that."
        )
    if suffix not in SUPPORTED:
        raise ImportFormatUnsupportedError(
            "This file type cannot be imported. Use a DXF drawing, a PDF, or a PNG/JPG image."
        )
    if size > MAX_FILE_BYTES:
        raise ImportFileTooLargeError(
            f"The file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB."
        )


def _own_fit(config: LayoutConfig) -> FitConfig:
    """How a plan of our own reader is fitted: openings stay clear of outer walls this thick."""
    more = max(0.0, config.exterior_wall_thickness - DEFAULT_CONFIG.exterior_wall_thickness) / 2
    return replace(
        OWN_FIT,
        margin=OWN_FIT.margin + more,
        corner_door_margin=OWN_FIT.corner_door_margin + more,
    )


def _as_thick(plan: ImportedPlan, config: LayoutConfig) -> ImportedPlan:
    """The outer walls as thick as they are drawn. The plan is recognised with the usual walls
    first: lines further apart would be taken for two walls, or two walls for one."""
    walls = [
        replace(w, thickness=config.exterior_wall_thickness) if w.exterior else w
        for w in plan.walls
    ]
    return replace(plan, walls=walls)


def _model_and_checks(
    plan: ImportedPlan,
    options: ImportOptions,
    project: Project,
    name: str,
    choices: SheetChoices | None = None,
) -> tuple[BuildingModel | None, list[Issue]]:
    if not (plan.walls and plan.rooms):
        return None, []
    build = BuildOptions(id_namespace=project.id, name=name, storey_height=options.storey_height_m)
    if choices is not None:
        build = BuildOptions(
            id_namespace=project.id,
            name=name,
            storey_height=choices.storey_height,
            roof_type=choices.roof_type,
            roof_pitch_deg=choices.roof_pitch_deg,
        )
    model = build_model(plan, build)
    data_dir = get_settings().data_dir
    issues = list(validate_model(model, material_ids=material_ids(data_dir)))
    issues += check_model(model, rules_profile(data_dir, project.rules_profile_id))
    return model, issues


def _completed_and_checks(
    plan: ImportedPlan,
    options: ImportOptions,
    project: Project,
    name: str,
    choices: SheetChoices,
    hints: BuildHints,
    look: Appearance,
    *,
    furnish: bool = True,
    config: LayoutConfig = DEFAULT_CONFIG,
) -> tuple[BuildingModel | None, list[Issue], list[str]]:
    """The whole building the sheet shows (storeys, garage, elevation windows, roofs,
    furniture). If that model has errors the plan alone is shown, and the review says so."""
    if not (plan.walls and plan.rooms):
        return None, [], []
    data_dir = get_settings().data_dir
    profile = rules_profile(data_dir, project.rules_profile_id)
    base = build_model(
        plan,
        BuildOptions(
            id_namespace=project.id,
            name=name,
            storey_height=choices.storey_height,
            roof_type=choices.roof_type,
            roof_pitch_deg=choices.roof_pitch_deg,
            with_roof=False,
        ),
    )
    try:
        done = complete_building(
            base,
            CompleteOptions(
                id_namespace=project.id,
                storeys=hints.storeys,
                roof_type=choices.roof_type,
                roof_pitch_deg=choices.roof_pitch_deg,
                windows=hints.windows,
                facade_material_id=look.facade_material_id,
                facade_finish_id=look.facade_finish_id,
                facade_color=look.facade_color,
                roof_material_id=look.roof_material_id,
                frame_material_id=look.frame_material_id,
                furnish=furnish,
            ),
            profile,
            config,
        )
    except (ValueError, ArithmeticError) as exc:  # a reading the completion cannot handle
        model, issues = _model_and_checks(plan, options, project, name, choices)
        return (
            model,
            issues,
            [f"The full building could not be completed ({exc}); the plan is shown as one storey."],
        )
    issues = list(validate_model(done.model, material_ids=material_ids(data_dir)))
    errors = [i for i in issues if i.severity == "error"]
    if not errors:
        return done.model, issues + check_model(done.model, profile), done.notes
    model, issues = _model_and_checks(plan, options, project, name, choices)
    reason = "; ".join(i.message for i in errors[:3])
    return (
        model,
        issues,
        [f"The full building could not be completed ({reason}); the plan is shown as one storey."],
    )


def _fitted_plan(
    p: SheetPlan,
    image: PlanImage,
    garage: GarageHint | None,
    project: Project,
    config: LayoutConfig,
) -> tuple[FitResult, ImportedPlan, SheetPlan, LayoutConfig]:
    """The plan to build. Our own reader measures its size from doors, a few percent off: when a
    wall ends up inside a room at that size, sizes close to it are tried before giving up, then
    walls of the usual thickness. The plan comes back with the size and the walls used."""
    tries: list[tuple[FitResult, ImportedPlan, SheetPlan, LayoutConfig]] = []
    ways = [(size, config) for size in (OWN_SIZES if p.openings and p.width_m else (1.0,))]
    if config != DEFAULT_CONFIG:
        ways.append((1.0, DEFAULT_CONFIG))
    for size, walls in ways:
        sized = p.model_copy(update={"width_m": p.width_m * size}) if p.width_m else p
        fit = fit_reading(
            p.reading,
            aspect=crop_aspect(image, _box(p.crop)),
            cfg=_own_fit(walls) if p.openings else None,
            garage=garage,
            parts=p.more_boxes,
            spots=p.spots(),
            picture_width_m=sized.width_m,
        )
        plan = recognize(
            fit.drawing,
            OWN_WALLS if p.openings else RecognizeConfig(empty_gaps_are_doors=False),
        )
        if p.openings:
            plan = _as_thick(plan, walls)
        apply_room_types(plan, fit.room_types)
        tries.append((fit, plan, sized, walls))
        if not p.openings or not (plan.walls and plan.rooms):
            break
        model = build_model(plan, BuildOptions(id_namespace=project.id))
        materials = material_ids(get_settings().data_dir)
        if not any(i.severity == "error" for i in validate_model(model, material_ids=materials)):
            return fit, plan, sized, walls
    return tries[0]


@dataclass(frozen=True)
class _Upper:
    storey: Storey
    outline: Polygon  # at its place on the house
    notes: list[str]


OWN_SIZES = (1.0, 1.03, 0.97)
#: Sizes tried for an upper plan, and whether its walls are put on the facades below. A size
#: measured from doors is a few percent off; the first plan without an error is taken.
_UPPER_TRIES = ((1.0, True), (1.0, False), (1.03, True), (0.97, True), (1.03, False), (0.97, False))


def _stairs_drawn(p: SheetPlan, image: PlanImage, width: float | None) -> tuple[Bounds, ...]:
    """The stairs of a plan in its own metres (y up)."""
    wide = width or 0.0
    high = crop_aspect(image, _box(p.crop)) * wide
    return tuple((b.x0 * wide, (1 - b.y1) * high, b.x1 * wide, (1 - b.y0) * high) for b in p.stairs)


def _on_page(
    p: SheetPlan, ground: SheetPlan, image: PlanImage, width: float | None
) -> tuple[float | None, float | None]:
    """The shift of a plan onto the ground plan as they stand on the page: x when one is drawn
    above the other, y when they are drawn side by side."""
    if width is None:
        return None, None
    a, b = p.crop, ground.crop
    page = width / (a.x1 - a.x0)  # the page's width in metres
    if min(a.x1, b.x1) - max(a.x0, b.x0) > 0.5 * min(a.x1 - a.x0, b.x1 - b.x0):
        return (a.x0 - b.x0) * page, None
    return None, (b.y1 - a.y1) * page * image.aspect


def _upper_floor(
    p: SheetPlan,
    image: PlanImage,
    under: PlanShape,
    ground: SheetPlan,
    config: LayoutConfig,
    built: Callable[[ImportedPlan], BuildingModel],
) -> _Upper | None:
    """An upper plan fitted, laid over the storey below and built; None when it has no rooms."""
    entered = {
        r.ref
        for r in p.reading.rooms
        for b in [r.box, *p.more_boxes.get(r.ref, [])]
        for s in p.stairs[:1]
        if b.x0 <= (s.x0 + s.x1) / 2 <= b.x1 and b.y0 <= (s.y0 + s.y1) / 2 <= b.y1
    }
    first: _Upper | None = None
    fitting = _own_fit(config)
    for size, on_facades in _UPPER_TRIES:
        width = p.width_m * size if p.width_m else None
        stairs = _stairs_drawn(p, image, width)
        lines: tuple[list[float], list[float]] | None = None
        shift = (0.0, 0.0)
        for last in (False, True):  # laid over the storey below, then put on its facades
            fit = fit_reading(
                p.reading,
                aspect=crop_aspect(image, _box(p.crop)),
                cfg=fitting,
                parts=p.more_boxes,
                spots=p.spots(),
                picture_width_m=width,
                facades=lines,
                entered=entered,
            )
            plan = _as_thick(recognize(fit.drawing, OWN_WALLS), config)
            apply_room_types(plan, fit.room_types)
            outline = outline_of([r.polygon for r in plan.rooms])
            if outline is None or not plan.walls:
                break
            if not last:
                shift = line_up(
                    PlanShape(outline, stairs), under, _on_page(p, ground, image, width)
                )
                xs, ys = facades(under.outline)
                lines = [x - shift[0] for x in xs], [y - shift[1] for y in ys]
            if not on_facades:
                break
        if outline is None or not plan.walls:
            continue
        model = built(plan)
        upper = _Upper(Storey(model, shift, stairs), moved(outline, shift), fit.notes)
        materials = material_ids(get_settings().data_dir)
        if not any(i.severity == "error" for i in validate_model(model, material_ids=materials)):
            return upper
        first = first or upper
    return first


def _stacked(
    reading: ImportReading,
    ground: SheetPlan,
    image: PlanImage,
    ground_plan: ImportedPlan,
    project: Project,
    name: str,
    choices: SheetChoices,
    look: Appearance,
    config: LayoutConfig,
) -> tuple[BuildingModel, list[Issue], list[str]] | str | None:
    """The whole house from the floor plans of our own reader, when the plan to build is its
    ground floor; None when there is no other floor, and why when the floors do not make a valid
    house."""
    order = [v.ref for v in reading.sheet.floor_plans()]
    plans = sorted(
        (p for p in reading.plans if p.reading.rooms and p.view in order),
        key=lambda p: order.index(p.view),
    )[:3]
    if len(plans) < 2 or plans[0].view != ground.view or not all(p.openings for p in plans):
        return None
    data_dir = get_settings().data_dir
    profile = rules_profile(data_dir, project.rules_profile_id)

    def built(plan: ImportedPlan) -> BuildingModel:
        return build_model(
            plan,
            BuildOptions(
                id_namespace=project.id,
                name=name,
                storey_height=choices.storey_height,
                with_roof=False,
            ),
        )

    outline = outline_of([r.polygon for r in ground_plan.rooms])
    if outline is None:
        return "the ground floor has no closed rooms"
    below = outline
    storeys = [Storey(built(ground_plan), stairs=_stairs_drawn(ground, image, ground.width_m))]
    notes: list[str] = []
    try:
        for p in plans[1:]:
            under = PlanShape(
                below, tuple(shifted(b, storeys[-1].shift) for b in storeys[-1].stairs)
            )
            found = _upper_floor(p, image, under, ground, config, built)
            if found is None:
                return "an upper floor has no closed rooms"
            storeys.append(found.storey)
            below = found.outline
            notes += [f"Upper floor: {n}" for n in found.notes if " added " in n]
        options = CompleteOptions(
            id_namespace=project.id,
            roof_type=choices.roof_type,
            roof_pitch_deg=choices.roof_pitch_deg,
            facade_material_id=look.facade_material_id,
            facade_finish_id=look.facade_finish_id,
            facade_color=look.facade_color,
            roof_material_id=look.roof_material_id,
            frame_material_id=look.frame_material_id,
        )
        for with_stairs in (True, False):
            done = stack_storeys(storeys, options, profile, config, with_stairs=with_stairs)
            issues = list(validate_model(done.model, material_ids=material_ids(data_dir)))
            if not any(i.severity == "error" for i in issues):
                break
        else:
            return "; ".join([i.message for i in issues if i.severity == "error"][:2])
    except (ValueError, ArithmeticError) as exc:  # plans the stacker cannot handle
        return str(exc)
    model = done.model
    issues += check_model(model, profile)
    said = [f"{len(plans)} floor plans built as one house, each floor with its own rooms."]
    if not with_stairs:
        said.append("The stair does not fit between the floors as they are drawn: left out.")
    for level, p in zip(model.levels, plans, strict=True):
        if has_furniture(p):
            model, issues, furnished = _furnished(model, issues, p, project, level.id)
            said += [f"{level.name}: {n}" for n in furnished]
    return model, issues, [*said, *done.notes, *notes]


def _from_dxf(data: bytes, options: ImportOptions, project: Project, name: str) -> _Result:
    """CPU work (parsing, recognition, building, checks); runs in a worker thread."""
    try:
        read = read_dxf(data, unit=options.unit)
    except DxfReadError as exc:
        raise ImportFileUnreadableError(str(exc)) from exc
    plan = recognize(read.drawing)
    model, issues = _model_and_checks(plan, options, project, name)
    return _Result(read.unit, read.notes, plan, model, issues)  # type: ignore[arg-type]


def _from_reading(
    reading: ImportReading,
    image: PlanImage,
    options: ImportOptions,
    project: Project,
    name: str,
    ai_model: str | None,
) -> _Result:
    """The deterministic half of an image/PDF import: choose the plan, fit, recognise, build,
    check. The sheet's facts become build options and are reported in `sheet.applied`."""
    sheet = reading.sheet
    chosen = reading.plan(options.plan)
    if options.plan is not None and chosen is None:
        raise ImportReadingInvalidError(
            f"The sheet has no readable floor plan {options.plan}; preview the drawing again."
        )
    notes = list(reading.notes)
    if image.pages > 1:
        notes.insert(0, f"The PDF has {image.pages} pages; the first page was read.")
    applied: list[str] = []
    sides: list[ScannedSide] = []
    plan = ImportedPlan()
    model: BuildingModel | None = None
    issues: list[Issue] = []
    if chosen is None and shows_the_house(sheet):
        sheet, measured, sides = _measured(reading, image, options)
        arranged = reading.marks is not None and reading.marks.placed
        model, issues, applied = _designed_from_pictures(
            sheet, options, project, name, arranged=arranged
        )
        applied = [*measured, *applied]
        notes = [*sheet.notes, *notes]
        if model is None:
            plan.warnings.append(PlanWarning("NO_FLOOR_PLAN", applied[-1]))
    elif chosen is None:
        plan.warnings.append(
            PlanWarning(
                "NO_FLOOR_PLAN",
                f"The sheet shows {sheet_summary(sheet)}, but neither a floor plan nor a picture "
                "of the building. Upload a sheet with a floor plan, elevations or a photo.",
            )
        )
    else:
        hints = build_hints(sheet, chosen.view, chosen.reading)
        look, look_used = appearance(
            sheet, material_palette(get_settings().data_dir), DEFAULT_CONFIG
        )
        rules = rules_profile(get_settings().data_dir, project.rules_profile_id).walls
        config = DEFAULT_CONFIG
        if chosen.openings and rules is not None:  # the plan to build first, then the others
            drawn = [chosen, *(p for p in reading.plans if p is not chosen)]
            thick = rules.exterior_thickness_m
            config = wall_config(drawn, thick.min, thick.max, config)
        fit, plan, chosen, config = _fitted_plan(chosen, image, hints.garage, project, config)
        choices = sheet_choices(
            sheet.building,
            user_storey_height=options.storey_height_m,
            floor_slab_thickness=DEFAULT_CONFIG.floor_slab_thickness,
        )
        house = _stacked(reading, chosen, image, plan, project, name, choices, look, config)
        stacked = house if isinstance(house, tuple) else None
        model, issues, built = stacked or _completed_and_checks(
            plan,
            options,
            project,
            name,
            choices,
            hints,
            look,
            furnish=not has_furniture(chosen),
            config=config,
        )
        if isinstance(house, str):
            built.insert(0, f"The floors could not be built as one house ({house}): one is built.")
        if stacked is None and model is not None and has_furniture(chosen):
            model, issues, furnished = _furnished(model, issues, chosen, project)
            built += furnished
        if model is not None and sheet.building.composition is not None:
            # The look the render shows (N4 step 2): volumes, skins, glazing, roof edge.
            model, issues, composed = _composed(
                model, sheet.building.composition, hints.front, project
            )
            built += composed
        blocking = [i.message for i in issues if i.severity == "error"]
        fell_back = False
        if (model is None or blocking) and shows_the_house(sheet):
            # The drawn geometry does not make a valid house (overlapping rooms, unreachable
            # rooms — common on concept sketches): design one with the same rooms, the plan's
            # size and the picture's look instead of refusing the import (N4 step 2).
            designed, designed_issues, designed_notes = _designed_from_pictures(
                _with_plan_size(sheet, chosen.reading),
                options,
                project,
                name,
                plan=program_from_plan(chosen.reading, sheet.building.storeys or 1),
            )
            if designed is not None:
                why = "; ".join(blocking[:2]) if blocking else "it could not be built"
                built = [
                    "The drawn plan could not be built as a valid house ("
                    + why
                    + "); BuildAI designed a plan with the same rooms, the plan's size and the "
                    "look of the picture instead.",
                    *designed_notes,
                ]
                model, issues = designed, designed_issues
                fell_back = True
        applied = (
            [*choices.applied, *look_used, *built]  # the drawn plan's build notes no longer apply
            if fell_back
            else [
                *choices.applied,
                *hints.applied,
                *look_used,
                *_roof_outcome(model, choices),
                *built,
            ]
        )
        if model is None or len(model.levels) < len(reading.plans):
            applied += _storey_notes(reading, chosen.view)
        notes = [*fit.notes, *chosen.reading.notes, *sheet.notes, *notes]
    readable = {p.view for p in reading.plans}
    sheet_out = SheetOut(
        summary=sheet_summary(sheet),
        views=[
            SheetViewOut(
                ref=v.ref,
                kind=v.kind,
                title=v.title,
                summary=v.summary,
                box=v.box,
                storey_index=v.storey_index,
                main_building=v.main_building,
                readable=v.ref in readable,
            )
            for v in sheet.views
        ],
        building=sheet.building,
        plan_view=chosen.view if chosen else None,
        applied=applied,
        sides=sides,
        lines=scan_lines(reading.marks) if sides else [],
    )
    return _Result("m", notes, plan, model, issues, "ai_reading", reading, ai_model, sheet_out)


def _composed(
    model: BuildingModel, composition: Composition, front: Compass, project: Project
) -> tuple[BuildingModel, list[Issue], list[str]]:
    """The fitted house with the composition read from the render applied (each part kept
    only if the house stays valid and rules-clean); the review lists what was built and why
    a part was left out."""
    data_dir = get_settings().data_dir
    profile = rules_profile(data_dir, project.rules_profile_id)
    materials = material_ids(data_dir)
    done = compose_existing(
        model,
        composition,
        profile,
        DEFAULT_CONFIG,
        front=front,
        materials=materials,
        id_namespace=project.id,
    )
    issues = list(validate_model(done.model, material_ids=materials))
    issues += check_model(done.model, profile)
    notes = [f"From the render: {n}" for n in done.notes]
    notes += [f"Not built from the render: {w.message}" for w in done.warnings]
    return done.model, issues, notes


def _measured(
    reading: ImportReading, image: PlanImage, options: ImportOptions
) -> tuple[SheetReading, list[str], list[ScannedSide]]:
    """The sheet with its shell's sizes and openings measured from the marks on the picture
    (decision 26), the sides no picture shows completed (hidden.py), and how each side is known."""
    sheet, b = reading.sheet, reading.sheet.building
    if b.shell is None:
        return sheet, [], []
    if reading.marks is None or image.height <= 0:
        full = complete_hidden_sides(b.shell, set())
        sides = scan_sides(full.shell, None, full.guessed)
        return _with_shell(sheet, full.shell), full.notes, sides
    slab = DEFAULT_CONFIG.floor_slab_thickness
    storey = sheet_choices(
        b, user_storey_height=options.storey_height_m, floor_slab_thickness=slab
    ).storey_height
    done = measure_shell(
        b.shell,
        reading.marks,
        aspect=image.width / image.height,
        storey_height=storey or Targets(storeys=1).floor_to_floor_height_m,
        slab=slab,
    )
    full = complete_hidden_sides(done.shell, reading.marks.facades)
    update: dict[str, object] = {"shell": full.shell}
    if b.porch is not None and done.porch_width_m is not None:
        update["porch"] = b.porch.model_copy(update={"width_m": done.porch_width_m})
    sides = scan_sides(full.shell, reading.marks, full.guessed)
    measured = sheet.model_copy(update={"building": b.model_copy(update=update)})
    return measured, [*done.notes, *full.notes], sides


def _with_shell(sheet: SheetReading, shell: Shell) -> SheetReading:
    return sheet.model_copy(update={"building": sheet.building.model_copy(update={"shell": shell})})


def _with_plan_size(sheet: SheetReading, plan: PlanReading) -> SheetReading:
    """The sheet with the drawn plan's overall size as the house's estimated size."""
    if plan.overall_width_m is None or plan.overall_depth_m is None:
        return sheet
    building = sheet.building.model_copy(
        update={
            "estimated_width_m": max(4.0, min(40.0, plan.overall_width_m)),
            "estimated_depth_m": max(4.0, min(40.0, plan.overall_depth_m)),
        }
    )
    return sheet.model_copy(update={"building": building})


def _designed_from_pictures(
    sheet: SheetReading,
    options: ImportOptions,
    project: Project,
    name: str,
    *,
    plan: PlanProgram | None = None,
    arranged: bool = False,
) -> tuple[BuildingModel | None, list[Issue], list[str]]:
    """No floor plan, only pictures of the house: the facts read become a specification and the
    layout engine designs the plan (§6.6). Tried strictest first; every attempt is pure and
    seeded, so the import builds exactly what was previewed. `arranged`: the user placed the parts
    of the house (§6.20); if they cannot be built it says why, and never designs another house."""
    data_dir = get_settings().data_dir
    profile = rules_profile(data_dir, project.rules_profile_id)
    materials = material_ids(data_dir)
    choices = sheet_choices(
        sheet.building,
        user_storey_height=options.storey_height_m,
        floor_slab_thickness=DEFAULT_CONFIG.floor_slab_thickness,
    )
    look, look_used = appearance(sheet, material_palette(data_dir), DEFAULT_CONFIG)
    shell_notes: list[str] = []
    shelled = spec_from_shell(
        sheet,
        name=name,
        storey_height=choices.storey_height,
        plan=plan,
        known_width_m=options.known_width_m,
    )
    if shelled is None and sheet.building.shell_dropped:
        shell_notes.append(
            "The shell read from the pictures was not valid ("
            + "; ".join(sheet.building.shell_dropped)[:300]
            + "); the house was designed from the facts read instead."
        )
    if shelled is not None:
        # Shell-first (S2, decision 25): the outside read from the pictures decides the house.
        try:
            built = generate_layout(
                shelled.attempts[0],
                profile,
                id_namespace=project.id,
                seed=PICTURE_SEED,
                material_ids=materials,
            )
        except LayoutError as exc:
            why = "; ".join(i.message for i in exc.issues[:2]) or exc.message
            if arranged:
                raise ImportReadingInvalidError(
                    f"The house cannot be built with these parts: {why}."
                ) from exc
            shell_notes.append(
                f"The shell read from the pictures could not be built ({why}); the house was "
                "designed from the facts read instead."
            )
        else:
            model = apply_look(built.model, look)
            issues = list(validate_model(model, material_ids=materials))
            if not any(i.severity == "error" for i in issues):
                applied = [
                    *shelled.applied,
                    *choices.applied,
                    *look_used,
                    *built.notes,
                ]
                return model, issues + built.warnings + check_model(model, profile), applied
            if arranged:
                raise ImportReadingInvalidError(
                    "The house cannot be built with these parts: "
                    + "; ".join(i.message for i in issues if i.severity == "error")[:200]
                )
            shell_notes.append(
                "The shell read from the pictures did not make a valid house ("
                + "; ".join(i.message for i in issues if i.severity == "error")[:200]
                + "); the house was designed from the facts read instead."
            )
    massing = read_massing(sheet)
    wanted = spec_from_pictures(
        sheet,
        name=name,
        storey_height=choices.storey_height,
        roof_type=choices.roof_type,
        roof_pitch_deg=choices.roof_pitch_deg,
        block=(massing.main.width, massing.main.depth) if massing else None,
        wall_thickness=DEFAULT_CONFIG.exterior_wall_thickness,
        plan=plan,
    )
    applied = [
        "No floor plan on the sheet: BuildAI designed the rooms for the house in the pictures."
        if plan is None
        else "BuildAI designed the rooms (as named on the plan) for the house in the pictures.",
        *choices.applied,
        *look_used,
        *(massing.applied if massing else []),
        *wanted.applied,
        *shell_notes,
    ]
    reasons: list[str] = []
    for k, spec in enumerate(wanted.attempts):
        try:
            result = generate_layout(
                spec, profile, id_namespace=project.id, seed=PICTURE_SEED, material_ids=materials
            )
        except LayoutError as exc:
            reasons.append(str(exc))
            continue
        model = apply_look(result.model, look)
        if massing is not None:
            model, fitted = _fitted(model, massing, materials, profile)
            applied += fitted
            model, dressed_notes = _dressed(model, massing, sheet, project, look, profile)
            applied += dressed_notes
        issues = list(validate_model(model, material_ids=materials))
        if any(i.severity == "error" for i in issues):
            reasons.append("; ".join(i.message for i in issues if i.severity == "error")[:300])
            continue
        if k > 0:
            applied.append(
                "The plan could not keep the exact size seen in the pictures; it was designed "
                "with a little more freedom."
            )
        return model, issues + check_model(model, profile), applied
    applied.append(
        "No plan could be designed for the house in the pictures ("
        + "; ".join(reasons[:2])
        + "). Upload a floor plan, or describe the house with AI."
    )
    return None, [], applied


def _furnished(
    model: BuildingModel,
    issues: list[Issue],
    plan: SheetPlan,
    project: Project,
    level_id: uuid.UUID | None = None,
) -> tuple[BuildingModel, list[Issue], list[str]]:
    """The furniture drawn on the plan, each piece where it stands there. Kept only when it adds
    no model error; otherwise the rooms stay empty and the review says so."""
    data_dir = get_settings().data_dir
    pieces, notes = place_things(
        model,
        level_id or model.levels[0].id,
        plan.reading,
        plan.seen,
        lambda key: uuid.uuid5(project.id, key),
        plan.more_boxes,
    )
    if not pieces:
        return model, issues, notes
    full = model.model_copy(update={"elements": [*model.elements, *pieces]})
    found = list(validate_model(full, material_ids=material_ids(data_dir)))
    before = {(i.code, i.path) for i in issues if i.severity == "error"}
    new = [i for i in found if i.severity == "error" and (i.code, i.path) not in before]
    if new:
        return model, issues, [f"The drawn furniture was left out ({new[0].message})."]
    found += check_model(full, rules_profile(data_dir, project.rules_profile_id))
    return full, found, [f"{len(pieces)} pieces of furniture placed as drawn.", *notes]


def _fitted(
    model: BuildingModel,
    massing: Massing,
    materials: frozenset[str],
    profile: BuildingRulesProfile,
) -> tuple[BuildingModel, list[str]]:
    """The designed block stretched to the size written on the elevations (§6.8): both axes,
    else one, whichever adds no model error and no rules finding (rules are never relaxed to
    match a drawing); the review says what was kept."""
    t = DEFAULT_CONFIG.exterior_wall_thickness
    ground = model.levels[0].id
    ext = [
        e
        for e in model.elements
        if isinstance(e, Wall) and e.level_id == ground and e.properties.wall_kind == "exterior"
    ]
    if not ext:
        return model, []
    xs = [
        v
        for w in ext
        for v in (w.position.x, w.position.x + math.cos(w.rotation.z) * w.dimensions.length)
    ]
    ys = [
        v
        for w in ext
        for v in (w.position.y, w.position.y + math.sin(w.rotation.z) * w.dimensions.length)
    ]
    built_w, built_d = max(xs) - min(xs) + t, max(ys) - min(ys) + t
    want_w, want_d = massing.main.width, massing.main.depth
    before = {(i.code, i.path) for i in check_model(model, profile)}
    why = ""
    for w, d in ((want_w, want_d), (built_w, want_d), (want_w, built_d)):
        done = stretch_to(model, w, d, t)
        if done is None:
            continue
        errors = [
            i for i in validate_model(done.model, material_ids=materials) if i.severity == "error"
        ]
        new = [i for i in check_model(done.model, profile) if (i.code, i.path) not in before]
        if errors or new:
            why = why or "; ".join(i.message for i in [*errors, *new][:2])
            continue
        kept = []
        if abs(w - want_w) > 0.005:
            kept.append(f"width {built_w:.2f} m (the drawn {want_w:.2f} m would break: {why})")
        if abs(d - want_d) > 0.005:
            kept.append(f"depth {built_d:.2f} m (the drawn {want_d:.2f} m would break: {why})")
        note = f"The block was fitted to the drawn size: {w:.2f} x {d:.2f} m."
        return done.model, [note] + [f"Kept the layout's {k}." for k in kept]
    if not why:
        return model, []
    return model, [f"The block was kept at the layout's size, not the drawn one ({why})."]


def _dressed(
    model: BuildingModel,
    massing: Massing,
    sheet: SheetReading,
    project: Project,
    look: Appearance,
    profile: BuildingRulesProfile,
) -> tuple[BuildingModel, list[str]]:
    """The designed house dressed as the elevations draw it; the undressed house (and why) if
    the dressing would make the model invalid."""
    clearance = profile.openings.min_clearance_m if profile.openings else 0.1
    data_dir = get_settings().data_dir
    materials = material_ids(data_dir)

    def problems(candidate: BuildingModel) -> list[str]:
        return [
            i.message
            for i in validate_model(candidate, material_ids=materials)
            if i.severity == "error"
        ]

    done = dress(
        model,
        massing,
        labelled(sheet),
        DEFAULT_CONFIG,
        id_namespace=project.id,
        clearance=clearance,
        roof_material=look.roof_material_id,
        frame_material=look.frame_material_id,
        facade_color=look.facade_color,
        facade_material=look.facade_finish_id,
        check=problems,
        glazing_ratio=profile.windows.min_glazing_to_floor_ratio,
        daylit=frozenset(t for t in RoomType if profile.room(t).requires_window),
        guard_sill=profile.windows.guard_required_below_sill_m,
    )
    dressed = apply_look(done.model, look)
    errors = [
        i
        for i in validate_model(dressed, material_ids=material_ids(data_dir))
        if i.severity == "error"
    ]
    if errors:
        reason = "; ".join(i.message for i in errors[:3])
        return model, [
            f"The outside could not be made as drawn ({reason}); a plain block is shown."
        ]
    return dressed, done.applied


def _box(b: Box) -> tuple[float, float, float, float]:
    return (b.x0, b.y0, b.x1, b.y1)


def _roof_outcome(model: BuildingModel | None, choices: SheetChoices) -> list[str]:
    if model is None or choices.roof_type == RoofType.FLAT:
        return []
    roof = next((e for e in model.elements if isinstance(e, Roof)), None)
    if roof is not None and roof.properties.roof_type == RoofType.FLAT:
        return [
            f"The elevations show a {choices.roof_type.value} roof, but a pitched roof is built "
            "only over a rectangular outline; this plan gets a flat roof."
        ]
    return []


def _storey_notes(reading: ImportReading, chosen: str) -> list[str]:
    """Say when other floor plans on the sheet could be built instead."""
    others = [p for p in reading.plans if p.view != chosen]
    return ["Another floor plan on the sheet can be chosen instead."] if others else []


def _build_safely(
    reading: ImportReading,
    image: PlanImage,
    options: ImportOptions,
    project: Project,
    name: str,
    ai_model: str | None,
) -> _Result:
    """`_from_reading` for a worker thread: a StopIteration escaping it cannot be passed back
    through asyncio's future and would leave the request waiting forever (2026-12-23)."""
    try:
        return _from_reading(reading, image, options, project, name, ai_model)
    except StopIteration as exc:
        raise RuntimeError("The house could not be built from the reading.") from exc


def _image(data: bytes, file_name: str) -> PlanImage:
    try:
        return load_plan_image(data, _suffix(file_name))
    except PlanImageError as exc:
        raise ImportFileUnreadableError(str(exc)) from exc


MOST_PHOTOS = 3  # looked at on one page, the largest first
OWN_READER = "buildai-plan-reader"  # what the web shows as our own reader, not an AI service


def _photo_look(image: PlanImage, pictures: Sequence[Fractions], folder: Path) -> PhotoLook | None:
    """The roof and the colours of the house on the photos of a page; None without photos, or
    where the two models for them are not installed."""
    if not pictures or not all((folder / f"{n}.onnx").is_file() for n in ("house", "roof")):
        return None
    house, roof = load_model(folder / "house.onnx"), load_model(folder / "roof.onnx")
    return look_of(
        [photo_of(house, roof, crop_plan_image(image, b).png) for b in pictures[:MOST_PHOTOS]]
    )


def _read_with_own(image: PlanImage) -> tuple[ImportReading, str]:
    """The floor plans on a page, read by our own trained models (CPU work, in a worker thread)."""
    folder = get_settings().recognizer_dir
    try:
        plan, things = load_models(folder, "plan"), load_models(folder, "things")
        areas_on, walls, grey = page_of(load_models(folder, "sheet"), plan, image.png)
        found = plans_on(areas_on, walls, grey)
        look = _photo_look(image, pictures_on(areas_on, found) if found else [], folder)
    except RecognizerUnavailableError as exc:
        raise ImportAIUnavailableError(
            "BuildAI's own plan reader is not installed on this server."
        ) from exc
    plans, written, areas = [], {}, {}
    for n, box in enumerate([(0.0, 0.0, 1.0, 1.0)] if found is None else found, 1):
        png = image.png if found is None else crop_plan_image(image, box).png
        parts = names_of(plan, png)
        texts = read_plan(png)
        written[f"V{n}"] = floor_written(texts)
        areas[f"V{n}"] = len({t.box for t in texts if t.area_m2 is not None})
        plans.append(
            plan_of(
                parts,
                names_of(things, png, THINGS_SIDES),
                texts,
                grey_of(png, parts.shape),
                numbers_of(png, get_settings().data_dir),
                view=f"V{n}",
                crop=Box(x0=box[0], y0=box[1], x1=box[2], y1=box[3]),
            )
        )
    reading = reading_of(one_scale(plans, areas), written, image.height / image.width)
    if not reading.sheet.is_architectural:
        raise ImportNotAPlanError(
            "No floor plan was found on this picture. BuildAI's own reader reads floor plans only "
            "for now."
        )
    if look is not None:
        facts = reading.sheet.building.model_copy(
            update={
                "roof_type": look.roof,
                "roof_color": look.roof_color,
                "facade_color": look.wall_color,
            }
        )
        reading = reading.model_copy(
            update={
                "sheet": reading.sheet.model_copy(update={"building": facts}),
                "notes": [
                    *reading.notes,
                    f"The photo on the page seems to show a {look.roof.value} roof; its kind and "
                    "the colours are taken from there. Check them.",
                ],
            }
        )
    return reading, OWN_READER


async def _read_with_ai(image: PlanImage) -> tuple[ImportReading, str]:
    settings = get_settings()

    def crop(box: Box) -> AIImage:
        return AIImage(media_type="image/png", data=crop_plan_image(image, _box(box)).png)

    try:
        provider = get_ai_provider()
        # Small sheets are enlarged first: small text and elevation details read better.
        sheet_png = crop_plan_image(image, (0.0, 0.0, 1.0, 1.0)).png
        result = await asyncio.wait_for(
            read_sheet(
                provider,
                AIImage(media_type="image/png", data=sheet_png),
                crop,
                max_tokens=settings.ai_drawing_max_output_tokens,
                max_repairs=settings.ai_max_repairs,
                timeout_s=settings.ai_drawing_timeout_seconds,
                picture_reads=settings.ai_picture_reads,
            ),
            # Two rounds of calls (the sheet, then its floor plans in parallel), each may
            # need one repair.
            # (pictures only: the votes, the marks per view, at times the openings: four rounds).
            timeout=settings.ai_drawing_timeout_seconds * (4 + 2 * settings.ai_max_repairs),
        )
    except (AIConfigurationError, AIProviderError) as exc:
        raise ImportAIUnavailableError(exc.user_message) from exc
    except TimeoutError as exc:
        raise ImportAITimeoutError("The AI did not finish reading the drawing in time.") from exc
    except PlanReadingError as exc:
        raise ImportReadingInvalidError(
            exc.message, details=[{"path": "", "message": m} for m in exc.issues[:10]]
        ) from exc
    if not result.reading.sheet.is_architectural:
        raise ImportNotAPlanError("This image does not look like an architectural drawing.")
    return result.reading, result.model


def _preview(file_name: str, result: _Result) -> ImportPreviewOut:
    model = result.model
    return ImportPreviewOut(
        file_name=file_name,
        source=result.source,
        unit=result.unit,
        notes=result.notes,
        counts=ImportCounts(
            walls=len(result.plan.walls)
            or (sum(isinstance(e, Wall) for e in model.elements) if model else 0),
            doors=sum(isinstance(e, Door) for e in model.elements) if model else 0,
            windows=sum(isinstance(e, Window) for e in model.elements) if model else 0,
            rooms=len(result.plan.rooms)
            or (sum(isinstance(e, Room) for e in model.elements) if model else 0),
        ),
        warnings=[
            PlanWarningOut(code=w.code, message=w.message, at=w.at) for w in result.plan.warnings
        ],
        model=model,
        issues=result.issues,
        can_import=result.can_import,
        reading=result.reading,
        ai_model=result.ai_model,
        sheet=result.sheet,
    )


#: Largest accepted 3D snapshot for the comparison with the picture (N4 step 4).
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
PNG_SIGNATURE = bytes([0x89]) + b"PNG"


class PlanImportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.projects = ProjectService(session)
        self.versions = VersionService(session)

    async def _read(
        self,
        project: Project,
        file_name: str,
        data: bytes,
        options: ImportOptions,
        *,
        allow_ai: bool,
    ) -> _Result:
        check_upload(file_name, len(data))
        name = options.name or _default_name(file_name)
        if _suffix(file_name) == ".dxf":
            return await asyncio.to_thread(_from_dxf, data, options, project, name)
        image = await asyncio.to_thread(_image, data, file_name)
        if options.reading is not None:
            reading = options.reading
            # Only our own reader says where the openings of a plan are drawn.
            ai_model = OWN_READER if any(p.openings for p in reading.plans) else None
        elif allow_ai and get_settings().plan_reader == "own":
            reading, ai_model = await asyncio.to_thread(_read_with_own, image)
        elif allow_ai:
            reading, ai_model = await _read_with_ai(image)
        else:
            raise ImportReadingInvalidError(
                "Preview the drawing first: its reading is sent along with the import."
            )
        return await asyncio.to_thread(
            _build_safely, reading, image, options, project, name, ai_model
        )

    async def preview(
        self,
        user: User,
        project_id: uuid.UUID,
        *,
        file_name: str,
        data: bytes,
        options: ImportOptions,
    ) -> ImportPreviewOut:
        project = await self.projects.get(user, project_id)  # ownership
        result = await self._read(project, file_name, data, options, allow_ai=True)
        return _preview(file_name, result)

    async def refine(
        self,
        user: User,
        project_id: uuid.UUID,
        *,
        file_name: str,
        data: bytes,
        reading: ImportReading,
        snapshot: bytes,
    ) -> ImportRefineOut:
        """N4 step 4: compare BuildAI's 3D house (`snapshot`, rendered by the app) with the
        picture on the sheet and return the reading with a corrected composition. The house is
        rebuilt from it by the preview — deterministically, through the same checks."""
        await self.projects.get(user, project_id)  # ownership
        check_upload(file_name, len(data))
        if len(snapshot) > MAX_SNAPSHOT_BYTES or not snapshot.startswith(PNG_SIGNATURE):
            raise ImportReadingInvalidError("The 3D snapshot must be a PNG under 8 MB.")
        sheet = reading.sheet
        target = next(
            (v for v in sheet.views if v.kind == "render" and v.main_building), None
        ) or next((v for v in sheet.views if v.kind == "render"), None)
        if target is None:
            raise ImportReadingInvalidError(
                "The sheet has no picture of the house (a render or photo) to compare with."
            )
        image = await asyncio.to_thread(_image, data, file_name)
        picture = await asyncio.to_thread(crop_plan_image, image, _box(target.box))
        current = sheet.building.composition or Composition()
        settings = get_settings()
        try:
            check, ai_model = await asyncio.wait_for(
                check_composition(
                    get_ai_provider(),
                    AIImage(media_type="image/png", data=picture.png),
                    AIImage(media_type="image/png", data=snapshot),
                    current,
                    max_tokens=settings.ai_drawing_max_output_tokens,
                    max_repairs=settings.ai_max_repairs,
                    timeout_s=settings.ai_drawing_timeout_seconds,
                ),
                timeout=settings.ai_drawing_timeout_seconds * (1 + settings.ai_max_repairs),
            )
        except (AIConfigurationError, AIProviderError) as exc:
            raise ImportAIUnavailableError(exc.user_message) from exc
        except TimeoutError as exc:
            raise ImportAITimeoutError("The AI did not finish the comparison in time.") from exc
        except PlanReadingError as exc:
            raise ImportReadingInvalidError(
                exc.message, details=[{"path": "", "message": m} for m in exc.issues[:10]]
            ) from exc
        building = sheet.building.model_copy(update={"composition": check.composition})
        updated = reading.model_copy(
            update={"sheet": sheet.model_copy(update={"building": building})}
        )
        return ImportRefineOut(reading=updated, differences=check.differences, ai_model=ai_model)

    async def create(
        self,
        user: User,
        project_id: uuid.UUID,
        *,
        file_name: str,
        data: bytes,
        options: ImportOptions,
    ) -> VersionOut:
        project = await self.projects.get(user, project_id)
        result = await self._read(project, file_name, data, options, allow_ai=False)
        if result.model is None:
            raise ImportModelInvalidError(
                "No building could be recognised in this drawing.",
                details=[{"path": "", "message": w.message} for w in result.plan.warnings[:10]],
            )
        if not result.can_import:
            raise ImportModelInvalidError(
                "The recognised building has errors; it was not imported.",
                details=[
                    {"path": i.path, "message": i.message}
                    for i in result.issues
                    if i.severity == "error"
                ][:10],
            )
        version = await self.versions.create(
            project,
            user,
            model=result.model,
            spec=None,
            source="import",
            label=f"Imported · {PurePath(file_name).name}"[:200],
            rules_profile_ref=project.rules_profile_id,
            report=_import_report(result),
        )
        return await self.versions.get(user, project_id, version.id)


def _import_report(result: _Result) -> GenerationReport:
    """What the import read and built, kept with the version (the review: notes, what the
    sheet's facts became, warnings, and for images/PDFs the building facts the AI read), so an
    imported house can be explained later without another AI call."""
    notes = list(result.notes) + (list(result.sheet.applied) if result.sheet else [])
    metrics: dict[str, Any] = {"source": result.source}
    if result.reading is not None:
        metrics["reading"] = result.reading.sheet.building.model_dump(mode="json")
    return GenerationReport(
        warnings=[i for i in result.issues if i.severity == "warning"],
        notes=notes,
        metrics=metrics,
    )


def _default_name(file_name: str) -> str:
    stem = PurePath(file_name).stem.replace("_", " ").replace("-", " ").strip()
    return stem[:200] or "Imported plan"


@dataclass
class ShellRound:
    """One S5 round: the AI's rating of a shell (0-10) and what it saw differ."""

    match: int
    differences: list[str]
    shell: Shell
    rejected: str | None = None  # what of the AI's correction was not taken, and why


@dataclass
class ShellRefinement:
    reading: ImportReading  # with the best-rated shell
    rounds: list[ShellRound]
    ai_model: str | None
    kept: int  # index of the round whose shell was kept


_STRUCTURE = ("storeys", "house volumes", "garage", "main roof", "main ridge")


def _keep_structure(current: Shell, corrected: Shell) -> tuple[Shell, str | None]:
    """The AI's corrected shell, unless it changes the voted structure (storeys, house
    volumes, garage, the main roof's type and ridge): then the current volumes are kept and
    only the corrections on them are taken (bands, faces, gables, chimneys, openings, base
    course, entrance), each still naming an existing volume."""
    before, after = consensus_facts(current), consensus_facts(corrected)
    changed = [k for k in _STRUCTURE if before[k] != after[k]]
    if not changed:
        return corrected, None
    keys = {v.key for v in current.volumes}
    merged = current.model_copy(
        update={
            "bands": [b for b in corrected.bands if b.volume in keys],
            "faces": [f for f in corrected.faces if f.volume is None or f.volume in keys],
            "gables": [g for g in corrected.gables if g.volume in keys],
            "chimneys": [c for c in corrected.chimneys if c.volume in keys],
            "openings": [o for o in corrected.openings if o.volume in keys],
            "plinth": corrected.plinth,
        }
    )
    try:
        shell = Shell.model_validate(merged.model_dump())
    except ValidationError:
        shell = current
    why = ", ".join(f"{k} {before[k]} -> {after[k]}" for k in changed)
    return shell, f"kept the voted structure ({why})"


async def refine_shell_reading(
    reading: ImportReading,
    image: PlanImage,
    project: Project,
    name: str,
    *,
    options: ImportOptions | None = None,
    calls: int = 3,
) -> ShellRefinement:
    """S5 (plan-import.md §6.13): build the house from the reading's shell, render it as a
    six-view sheet, let the AI rate it against the picture and correct the shell; rebuild,
    render and rate again. The best-rated shell is kept (a correction stays only if the rating
    rises). Every build goes through the deterministic shell builder and its checks. Paid AI:
    `calls` requests at most."""
    from app.modules.plan_import.domain.views import render_sheet  # Pillow, only here

    settings = get_settings()
    colors = {m: c for m, _, c in material_palette(settings.data_dir)}
    target = AIImage(
        media_type="image/png",
        data=(await asyncio.to_thread(crop_plan_image, image, (0.0, 0.0, 1.0, 1.0))).png,
    )
    options = options or ImportOptions()
    # A reading the readings voted on (§6.15): its structure is better evidence than one
    # comparison call, so a correction may not change it (2026-12-23, pictures 06 and 11).
    voted = any(n.startswith("Read ") and " times" in n for n in reading.notes)
    current = reading
    rounds: list[ShellRound] = []
    ai_model: str | None = None
    for _ in range(calls):
        shell = current.sheet.building.shell
        if shell is None:
            break
        result = await asyncio.to_thread(
            _build_safely, current, image, options, project, name, ai_model
        )
        model = result.model
        if model is None or not any(
            e.semantic_key.startswith("roof:shell") for e in model.elements
        ):
            break  # the shell was not built (the import fell back): nothing to compare
        ours = await asyncio.to_thread(render_sheet, model, colors)
        check, ai_model = await asyncio.wait_for(
            check_shell(
                get_ai_provider(),
                target,
                AIImage(media_type="image/png", data=ours),
                shell,
                max_tokens=settings.ai_drawing_max_output_tokens,
                max_repairs=settings.ai_max_repairs,
                timeout_s=settings.ai_drawing_timeout_seconds,
            ),
            timeout=settings.ai_drawing_timeout_seconds * (1 + settings.ai_max_repairs),
        )
        corrected, rejected = _keep_structure(shell, check.shell) if voted else (check.shell, None)
        rounds.append(ShellRound(check.match, check.differences, shell, rejected))
        if check.match >= 10 or corrected == shell:
            break
        building = current.sheet.building.model_copy(
            update={"shell": corrected, "shell_dropped": check.shell_dropped}
        )
        current = current.model_copy(
            update={"sheet": current.sheet.model_copy(update={"building": building})}
        )
    if not rounds:
        return ShellRefinement(reading, [], ai_model, -1)
    kept = max(range(len(rounds)), key=lambda i: (rounds[i].match, -i))
    building = reading.sheet.building.model_copy(update={"shell": rounds[kept].shell})
    best = reading.model_copy(
        update={"sheet": reading.sheet.model_copy(update={"building": building})}
    )
    return ShellRefinement(best, rounds, ai_model, kept)
