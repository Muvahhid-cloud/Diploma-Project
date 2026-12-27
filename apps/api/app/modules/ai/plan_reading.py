"""Drawing image → validated readings (roadmap decision 21, docs/plan-import.md §6.2-6.3).

    sheet:  provider call (whole image) -> SheetReading (views, building facts)
    plans:  each floor-plan view cropped (by the caller's `crop`) -> provider call -> PlanReading
    every answer -> Pydantic -> invalid: at most `max_repairs` repair calls with the issues
                 -> still invalid: PlanReadingError (never accepted)

Readings are untrusted intent: the deterministic fitter and the model checks decide what becomes
geometry. No database, no geometry, no image processing here (the caller crops).
"""

import asyncio
import dataclasses
import json
import re
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.modules.ai.prompts.angled_marks import build_angled_marks_request
from app.modules.ai.prompts.composition_check import (
    build_composition_check_repair_request,
    build_composition_check_request,
)
from app.modules.ai.prompts.picture_marks import (
    build_picture_marks_repair_request,
    build_picture_marks_request,
)
from app.modules.ai.prompts.plan_reading import (
    PLAN_READING_PROMPT_VERSION,
    build_plan_reading_repair_request,
    build_plan_reading_request,
)
from app.modules.ai.prompts.sheet_reading import (
    build_sheet_reading_repair_request,
    build_sheet_reading_request,
)
from app.modules.ai.prompts.shell_check import (
    build_shell_check_repair_request,
    build_shell_check_request,
)
from app.modules.ai.prompts.shell_openings import (
    build_shell_openings_repair_request,
    build_shell_openings_request,
)
from app.modules.ai.providers.base import AIProvider
from app.modules.ai.structured import AIImage, StructuredRequest
from app.modules.building.specification import Composition, Shell
from app.modules.plan_import.domain.angled import AngledMarks, named_by_place
from app.modules.plan_import.domain.angled import on_sheet as walls_on_sheet
from app.modules.plan_import.domain.compare import CompositionCheck, ShellCheck
from app.modules.plan_import.domain.consensus import vote
from app.modules.plan_import.domain.marks import (
    PictureMarks,
    ViewMarks,
    on_sheet,
)
from app.modules.plan_import.domain.marks_base import ViewSide
from app.modules.plan_import.domain.reading import Box, PlanReading
from app.modules.plan_import.domain.sheet import (
    ImportReading,
    SheetPlan,
    SheetReading,
    SheetView,
    ShellOpeningsReading,
    crop_box,
)

#: Floor plans read per sheet (each is one AI call, run in parallel).
MAX_PLANS = 3
#: A single floor plan covering at least this share of the sheet is read from the whole image.
WHOLE_SHEET_AREA = 0.6
#: Views of the house marked per sheet (each is one AI call, run in parallel).
MAX_FACADES = 4
#: Views at an angle marked when straight views leave sides of the house unseen.
MAX_ANGLED = 2
_FROM_ABOVE = re.compile(r"aerial|top|bird|roof|plan", re.IGNORECASE)
_ANGLED = re.compile(r"aerial|top|perspective|bird|roof|plan|corner|3/4", re.IGNORECASE)


class PlanReadingError(Exception):
    """The provider's reading could not be validated, even after the repair calls."""

    code = "IMPORT_READING_INVALID"

    def __init__(self, message: str, issues: list[str]) -> None:
        super().__init__(message)
        self.message = message
        self.issues = issues


@dataclass(frozen=True)
class PlanReadingResult:
    reading: PlanReading
    provider: str
    model: str
    prompt_version: str
    attempts: int


@dataclass(frozen=True)
class SheetReadingResult:
    reading: ImportReading
    model: str


def _issues[T: BaseModel](schema: type[T], data: object) -> tuple[T | None, list[str]]:
    if not isinstance(data, dict):
        return None, ["the answer is not a JSON object"]
    try:
        return schema.model_validate(data), []
    except ValidationError as err:
        return None, [
            f"{'/'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in err.errors()
        ]


def reading_issues(data: object) -> tuple[PlanReading | None, list[str]]:
    return _issues(PlanReading, data)


async def _validated[T: BaseModel](
    provider: AIProvider,
    schema: type[T],
    first: StructuredRequest,
    repair: Callable[[str, list[str]], StructuredRequest],
    *,
    max_repairs: int,
    what: str,
    timeout_s: float | None = None,
) -> tuple[T, str, int]:
    request, attempts = first, 0
    while True:
        attempts += 1
        if timeout_s is not None:
            request = dataclasses.replace(request, timeout_s=timeout_s)
        result = await provider.complete_structured(request)
        value, issues = _issues(schema, result.data)
        if value is not None:
            return value, result.model, attempts
        if attempts > max_repairs:
            raise PlanReadingError(
                f"The AI's reading of the {what} could not be validated.", issues
            )
        previous = result.raw_output or json.dumps(result.data, ensure_ascii=False)
        request = repair(previous, issues)


async def read_plan(
    provider: AIProvider,
    image: AIImage,
    *,
    max_tokens: int,
    max_repairs: int,
    view: str | None = None,
    timeout_s: float | None = None,
) -> PlanReadingResult:
    """Read one floor plan (the whole image, or a crop around the plan titled `view`)."""
    reading, model, attempts = await _validated(
        provider,
        PlanReading,
        build_plan_reading_request(image, max_tokens=max_tokens, view=view),
        lambda prev, issues: build_plan_reading_repair_request(
            image, previous_output=prev, issues=issues, max_tokens=max_tokens, view=view
        ),
        max_repairs=max_repairs,
        what="drawing",
        timeout_s=timeout_s,
    )
    return PlanReadingResult(reading, provider.name, model, PLAN_READING_PROMPT_VERSION, attempts)


async def read_sheet_layout(
    provider: AIProvider,
    image: AIImage,
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None = None,
) -> tuple[SheetReading, str]:
    sheet, model, _ = await _validated(
        provider,
        SheetReading,
        build_sheet_reading_request(image, max_tokens=max_tokens),
        lambda prev, issues: build_sheet_reading_repair_request(
            image, previous_output=prev, issues=issues, max_tokens=max_tokens
        ),
        max_repairs=max_repairs,
        what="drawing sheet",
        timeout_s=timeout_s,
    )
    return sheet, model


def plan_crops(sheet: SheetReading) -> list[tuple[SheetView, Box]]:
    """The floor plans to read and the part of the sheet each one is read from."""
    plans = sheet.floor_plans()[:MAX_PLANS]
    whole = len(plans) == 1 and _area(plans[0].box) >= WHOLE_SHEET_AREA
    return [(v, crop_box(v, whole_sheet=whole)) for v in plans]


def _area(b: Box) -> float:
    return (b.x1 - b.x0) * (b.y1 - b.y0)


async def read_sheet(
    provider: AIProvider,
    image: AIImage,
    crop: Callable[[Box], AIImage],
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None = None,
    picture_reads: int = 1,
) -> SheetReadingResult:
    """The whole sheet, then every floor plan on it (cropped by `crop`, read in parallel).
    A pictures-only sheet with a shell is read `picture_reads` times in all and the readings
    vote (`consensus.vote`); its parts are then marked on each facade view (`mark_picture`)."""
    sheet, model = await read_sheet_layout(
        provider, image, max_tokens=max_tokens, max_repairs=max_repairs, timeout_s=timeout_s
    )
    targets = plan_crops(sheet) if sheet.is_architectural else []
    if not targets and sheet.building.shell is not None:
        notes: list[str] = []
        if picture_reads > 1:
            extra = await asyncio.gather(
                *(
                    read_sheet_layout(
                        provider,
                        image,
                        max_tokens=max_tokens,
                        max_repairs=max_repairs,
                        timeout_s=timeout_s,
                    )
                    for _ in range(picture_reads - 1)
                ),
                return_exceptions=True,
            )
            for err in extra:
                if isinstance(err, BaseException) and not isinstance(err, PlanReadingError):
                    raise err  # provider errors, timeouts: not a reading
            more = [r[0] for r in extra if not isinstance(r, BaseException)]
            voted = vote([sheet, *more])
            sheet, notes = voted.sheet, voted.notes
        # Pictures only: the parts are marked on each facade view (decision 26). A picture
        # without such a view (one photo of a corner) gets its openings read by eye (S4).
        marks = await mark_picture(
            provider,
            crop,
            sheet,
            max_tokens=max_tokens,
            max_repairs=max_repairs,
            timeout_s=timeout_s,
        )
        if marks is None or not marks.has_openings:
            sheet, note = await _with_openings(
                provider,
                image,
                sheet,
                max_tokens=max_tokens,
                max_repairs=max_repairs,
                timeout_s=timeout_s,
            )
            notes = [*notes, *([note] if note else [])]
        return SheetReadingResult(
            ImportReading(sheet=sheet, plans=[], marks=marks, notes=notes), model
        )

    async def one(view: SheetView, box: Box) -> SheetPlan:
        whole = box == Box(x0=0, y0=0, x1=1, y1=1)
        result = await read_plan(
            provider,
            image if whole else crop(box),
            max_tokens=max_tokens,
            max_repairs=max_repairs,
            view=None if whole else (view.title or f"{view.ref}, {view.summary}"[:80]),
            timeout_s=timeout_s,
        )
        return SheetPlan(view=view.ref, crop=box, reading=result.reading)

    results = await asyncio.gather(*(one(v, b) for v, b in targets), return_exceptions=True)
    plans = [r for r in results if isinstance(r, SheetPlan)]
    failed = [r for r in results if not isinstance(r, SheetPlan)]
    for err in failed:
        if not isinstance(err, PlanReadingError):  # provider errors, timeouts: not a reading
            raise err
    if failed and not plans:
        raise failed[0]
    notes = [
        f"The floor plan '{v.title or v.ref}' could not be read reliably and was left out."
        for (v, _), r in zip(targets, results, strict=True)
        if not isinstance(r, SheetPlan)
    ]
    return SheetReadingResult(ImportReading(sheet=sheet, plans=plans, notes=notes), model)


async def check_composition(
    provider: AIProvider,
    target: AIImage,
    ours: AIImage,
    current: Composition,
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None = None,
) -> tuple[CompositionCheck, str]:
    """N4 step 4: the picture vs BuildAI's 3D house -> a corrected composition (validated)."""
    check, model, _ = await _validated(
        provider,
        CompositionCheck,
        build_composition_check_request(target, ours, current, max_tokens=max_tokens),
        lambda prev, issues: build_composition_check_repair_request(
            target, ours, current, previous_output=prev, issues=issues, max_tokens=max_tokens
        ),
        max_repairs=max_repairs,
        what="comparison with the picture",
        timeout_s=timeout_s,
    )
    return check, model


async def check_shell(
    provider: AIProvider,
    target: AIImage,
    ours: AIImage,
    current: Shell,
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None = None,
) -> tuple[ShellCheck, str]:
    """S5: the picture vs BuildAI's rendered house -> a rating and a corrected shell."""
    check, model, _ = await _validated(
        provider,
        ShellCheck,
        build_shell_check_request(target, ours, current, max_tokens=max_tokens),
        lambda prev, issues: build_shell_check_repair_request(
            target, ours, current, previous_output=prev, issues=issues, max_tokens=max_tokens
        ),
        max_repairs=max_repairs,
        what="comparison with the picture",
        timeout_s=timeout_s,
    )
    return check, model


async def read_shell_openings(
    provider: AIProvider,
    image: AIImage,
    shell: Shell,
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None = None,
) -> ShellOpeningsReading:
    """S4: the windows, glass doors and entrance of a picture's house, on its read shell."""
    reading, _, _ = await _validated(
        provider,
        ShellOpeningsReading,
        build_shell_openings_request(image, shell, max_tokens=max_tokens),
        lambda prev, issues: build_shell_openings_repair_request(
            image, shell, previous_output=prev, issues=issues, max_tokens=max_tokens
        ),
        max_repairs=max_repairs,
        what="windows and doors",
        timeout_s=timeout_s,
    )
    return reading


def facade_views(sheet: SheetReading) -> list[tuple[SheetView, Box]]:
    """The views worth marking and the part of the sheet each one is cut from: pictures and
    elevations of the house, without the ones titled as seen from above or at an angle."""
    views = [
        v
        for v in sheet.views
        if v.main_building
        and v.kind in ("render", "elevation")
        and not _ANGLED.search(v.title or "")
    ]
    whole = len(sheet.views) == 1
    return [(v, crop_box(v, margin=0.0, whole_sheet=whole)) for v in views[:MAX_FACADES]]


def corner_views(sheet: SheetReading) -> list[tuple[SheetView, Box]]:
    """The pictures of the house titled as taken at an angle (not from above)."""
    return [
        (v, crop_box(v, margin=0.0, whole_sheet=len(sheet.views) == 1))
        for v in sheet.views
        if v.main_building
        and v.kind == "render"
        and _ANGLED.search(v.title or "")
        and not _FROM_ABOVE.search(v.title or "")
    ]


def titled_facade(view: SheetView) -> ViewSide | None:
    """The side of the house a view's own title names ("REAR VIEW"); None when it names none or
    several. A written title is better evidence than the look of a facade."""
    words = set(re.findall(r"[a-z]+", (view.title or "").lower()))
    named: list[ViewSide] = [s for s in ("front", "rear", "left", "right") if s in words]
    if "back" in words and "rear" not in named:
        named.append("rear")
    return named[0] if len(named) == 1 else None


async def mark_walls(
    provider: AIProvider,
    crop: Callable[[Box], AIImage],
    shell: Shell,
    view: SheetView,
    box: Box,
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None = None,
) -> AngledMarks:
    """The walls on one view taken at an angle (plan-import.md §6.18)."""
    image = crop(box)
    marks, _, _ = await _validated(
        provider,
        AngledMarks,
        build_angled_marks_request(image, shell, max_tokens=max_tokens, title=view.title),
        lambda prev, issues: build_angled_marks_request(
            image,
            shell,
            max_tokens=max_tokens,
            title=view.title,
            previous_output=prev,
            issues=issues,
        ),
        max_repairs=max_repairs,
        what="walls on the picture",
        timeout_s=timeout_s,
    )
    named = named_by_place(marks, titled_facade(view))
    return walls_on_sheet(named, (box.x0, box.y0, box.x1, box.y1))


async def mark_picture(
    provider: AIProvider,
    crop: Callable[[Box], AIImage],
    sheet: SheetReading,
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None = None,
) -> PictureMarks | None:
    """Decision 26: where the boxes, gables, windows and doors of the read shell are, marked on
    each facade view on its own (one call per view, in parallel); `marks.measure_shell` turns
    them into sizes. None when no view could be marked."""
    shell = sheet.building.shell
    if shell is None:
        return None

    async def one(view: SheetView, box: Box) -> ViewMarks:
        image = crop(box)
        marks, _, _ = await _validated(
            provider,
            ViewMarks,
            build_picture_marks_request(image, shell, max_tokens=max_tokens, title=view.title),
            lambda prev, issues: build_picture_marks_repair_request(
                image,
                shell,
                previous_output=prev,
                issues=issues,
                max_tokens=max_tokens,
                title=view.title,
            ),
            max_repairs=max_repairs,
            what="sizes on the picture",
            timeout_s=timeout_s,
        )
        titled = titled_facade(view)
        if titled is not None and marks.facade is not None:
            marks = marks.model_copy(update={"facade": titled})
        return on_sheet(marks, box)

    async def all_of[T](calls: list[Coroutine[Any, Any, T]]) -> list[T | None]:
        """Every answer; None where the picture could not be read."""
        results = await asyncio.gather(*calls, return_exceptions=True)
        out: list[T | None] = []
        for r in results:
            if isinstance(r, BaseException):
                if not isinstance(r, PlanReadingError):
                    raise r  # provider errors, timeouts: not a reading
                out.append(None)
            else:
                out.append(r)
        return out

    straight_on = facade_views(sheet)
    found = await all_of([one(v, b) for v, b in straight_on])
    # A picture of a corner is no facade, and what is seen at an angle is not measured straight.
    views = [m for m in found if m is not None and m.facade is not None and m.straight]
    marked = {m.facade for m in views}
    turned = [
        vb
        for vb, m in zip(straight_on, found, strict=True)
        if m is None or m.facade is None or (not m.straight and m.facade not in marked)
    ]
    turned += [vb for vb in corner_views(sheet) if vb[0] not in [v for v, _ in straight_on]]
    angled: list[AngledMarks] = []
    if len(marked) < 4 and turned:
        # A view whose title names a missing side first.
        turned.sort(key=lambda vb: (titled_facade(vb[0]) or "front") in marked)
        walls = await all_of(
            [
                mark_walls(
                    provider,
                    crop,
                    shell,
                    v,
                    b,
                    max_tokens=max_tokens,
                    max_repairs=max_repairs,
                    timeout_s=timeout_s,
                )
                for v, b in turned[:MAX_ANGLED]
            ]
        )
        angled = [a for a in walls if a is not None and a.walls]
    known = marked | {w.facade for a in angled for w in a.walls}
    # A side only a not quite straight view shows, and no walls could be marked on: as it is.
    views += [m for m in found if m is not None and m.facade is not None and m.facade not in known]
    if not views and not angled:
        return None
    return PictureMarks(views=views, angled=angled)


async def _with_openings(
    provider: AIProvider,
    image: AIImage,
    sheet: SheetReading,
    *,
    max_tokens: int,
    max_repairs: int,
    timeout_s: float | None,
) -> tuple[SheetReading, str | None]:
    """The sheet with its shell's openings read; unchanged (and why) when that read fails.
    Openings on a box the shell does not have are left out, like any invalid part."""
    shell = sheet.building.shell
    if shell is None:
        return sheet, None
    try:
        found = await read_shell_openings(
            provider,
            image,
            shell,
            max_tokens=max_tokens,
            max_repairs=max_repairs,
            timeout_s=timeout_s,
        )
    except PlanReadingError:
        return sheet, (
            "The windows and doors could not be read reliably; they are spaced evenly instead."
        )
    keys = {v.key for v in shell.volumes}
    openings = [o for o in found.openings if o.volume in keys]
    dropped = [*found.dropped]
    dropped += [
        f"an opening on the unknown volume {o.volume}"
        for o in found.openings
        if o.volume not in keys
    ]
    entrances = [o for o in openings if o.kind == "entrance"]
    if len(entrances) > 1:
        openings = [o for o in openings if o.kind != "entrance" or o is entrances[0]]
        dropped.append(f"{len(entrances) - 1} further entrance door(s)")
    building = sheet.building.model_copy(
        update={
            "shell": shell.model_copy(update={"openings": openings}),
            "shell_dropped": [*sheet.building.shell_dropped, *dropped][:30],
        }
    )
    return sheet.model_copy(update={"building": building}), None
