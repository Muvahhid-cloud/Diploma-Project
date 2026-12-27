"""Shell-first from pictures (S2, decision 25): a reading with `building.shell` is built from
the outside in (layout/shell.py); a shell that cannot be built falls back to the designed house
and says why. Readings scripted (no paid API)."""

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import get_settings
from app.modules.building.elements import Roof, Room
from app.modules.building.enums import RoofType, RoomType
from app.modules.building.validation import errors, validate_model
from app.modules.plan_import.adapters.image import PlanImage
from app.modules.plan_import.domain.from_picture import spec_from_shell
from app.modules.plan_import.domain.sheet import ImportReading, SheetReading
from app.modules.plan_import.schemas import ImportOptions
from app.modules.plan_import.service import ImportReadingInvalidError, _from_reading
from app.shared.data_files import material_ids

PROJECT = SimpleNamespace(id=uuid.UUID(int=7), rules_profile_id="generic-residential@1")

SHELL: dict[str, Any] = {
    "volumes": [
        {"key": "main", "x_m": 0, "y_m": 0, "width_m": 11, "depth_m": 9, "storeys": 2,
         "roof": {"type": "hip", "pitch_deg": 30}},
        {"key": "garage", "x_m": 11, "y_m": 0, "width_m": 6, "depth_m": 7, "storeys": 1,
         "garage": True, "roof": {"type": "gable", "ridge": "across_street"}},
    ],
    "bands": [{"volume": "main", "facades": ["front"], "storey": 0, "depth_m": 0.8}],
    "faces": [{"volume": "main", "storeys": "ground", "skin": "stone"}],
    "entrance": "main",
}  # fmt: skip


def _angled(sheet: dict[str, Any]) -> dict[str, Any]:
    """The sheet as one photo of a corner: its walls are marked (NO_WALLS: none could be, so the
    openings are read by eye)."""
    sheet["views"][0]["title"] = "PERSPECTIVE VIEW"
    return sheet


NO_WALLS: dict[str, Any] = {"walls": []}


def _sheet(shell: dict[str, Any] | None, **building: Any) -> dict[str, Any]:
    return {
        "is_architectural": True,
        "views": [
            {
                "ref": "V1",
                "kind": "render",
                "box": {"x0": 0, "y0": 0, "x1": 1, "y1": 1},
                "summary": "Six views of a two-storey hipped house with a gabled garage.",
                "main_building": True,
            }
        ],
        "building": {
            "storeys": 2,
            "roof_type": "hip",
            "garage": True,
            "facade_color": "#d8d2c4",
            "shell": shell,
            "shell_evidence": [
                {"part": "/volumes/0", "basis": "seen"},
                {"part": "/volumes/1", "basis": "estimated", "note": "depth from the aerial"},
            ],
            **building,
        },
        "elevations": [],
    }


def _import(sheet: dict[str, Any], **options: Any) -> Any:
    reading = ImportReading(sheet=SheetReading.model_validate(sheet))
    return _from_reading(
        reading,
        PlanImage(b"", 800, 500),
        ImportOptions(**options),
        PROJECT,  # type: ignore[arg-type]
        "House",
        None,
    )


def test_a_read_shell_is_built_from_the_outside_in() -> None:
    result = _import(_sheet(SHELL))
    model = result.model
    assert model is not None and result.can_import
    assert errors(validate_model(model, material_ids=material_ids(get_settings().data_dir))) == []
    keys = {e.semantic_key for e in model.elements}
    assert {"roof:shell:main", "roof:shell:garage", "roof:band:main:L0:south"} <= keys
    garage_roof = next(e for e in model.elements if e.semantic_key == "roof:shell:garage")
    assert isinstance(garage_roof, Roof) and garage_roof.properties.roof_type == RoofType.GABLE
    rooms = [e for e in model.elements if isinstance(e, Room)]
    assert any(r.properties.room_type == RoomType.GARAGE for r in rooms)
    assert any("shell-first" in a for a in result.sheet.applied)


def test_the_shell_spec_keeps_the_program_and_records_guesses() -> None:
    sheet = _sheet(SHELL)
    sheet["building"]["shell_evidence"].append({"part": "/volumes/1", "basis": "guessed"})
    picture = spec_from_shell(SheetReading.model_validate(sheet), name="House", storey_height=None)
    assert picture is not None
    spec = picture.attempts[0]
    assert spec.shell is not None and spec.targets.storeys == 2
    assert spec.features.garage is not None
    assert any(r.type == "bedroom" for r in spec.rooms)
    assert spec.targets.gross_floor_area_m2 == pytest.approx(11 * 9 * 2)


def test_a_known_width_scales_the_whole_shell() -> None:
    picture = spec_from_shell(
        SheetReading.model_validate(_sheet(SHELL)),
        name="House",
        storey_height=None,
        known_width_m=13.6,  # the read 17 m width x 0.8
    )
    assert picture is not None and picture.attempts[0].shell is not None
    main, garage = picture.attempts[0].shell.volumes
    assert main.width_m == pytest.approx(8.8) and garage.x_m == pytest.approx(8.8)
    assert any("known width" in a for a in picture.applied)


def test_a_shell_that_cannot_be_built_falls_back_to_the_designed_house() -> None:
    broken = {
        "volumes": [
            {"key": "a", "x_m": 0, "y_m": 0, "width_m": 10, "depth_m": 9, "storeys": 2,
             "roof": {"type": "hip"}},
            {"key": "b", "x_m": 5, "y_m": 0, "width_m": 8, "depth_m": 6, "storeys": 2,
             "roof": {"type": "gable"}},
        ]
    }  # fmt: skip
    result = _import(_sheet(broken, estimated_width_m=12, estimated_depth_m=9))
    assert result.model is not None
    assert not any(e.semantic_key.startswith("roof:shell") for e in result.model.elements)
    assert any("could not be built" in a and "overlap" in a for a in result.sheet.applied)


def test_parts_the_user_placed_are_never_replaced_by_another_house() -> None:
    apart = json.loads(json.dumps(SHELL))
    apart["volumes"][1]["x_m"] = 30  # the garage stands loose
    reading = ImportReading.model_validate(
        {"sheet": _sheet(apart), "marks": {"views": [], "placed": True}}
    )
    with pytest.raises(ImportReadingInvalidError, match="do not join into one building"):
        _from_reading(
            reading,
            PlanImage(b"", 800, 500),
            ImportOptions(),
            PROJECT,  # type: ignore[arg-type]
            "House",
            None,
        )


def test_without_a_shell_the_pictures_path_is_unchanged() -> None:
    result = _import(_sheet(None, estimated_width_m=12, estimated_depth_m=9))
    assert result.model is not None
    assert not any(e.semantic_key.startswith("roof:shell") for e in result.model.elements)


def test_an_invalid_shell_part_is_left_out_not_the_whole_reading() -> None:
    shell = {
        **SHELL,
        "volumes": [
            *SHELL["volumes"],
            {
                "key": "bad",
                "x_m": 0,
                "y_m": 9,
                "width_m": 0.3,
                "depth_m": 3,
                "roof": {"type": "flat"},
            },
        ],
        "bands": [*SHELL["bands"], {"volume": "nope", "storey": 0}],
    }
    sheet = SheetReading.model_validate(
        {**_sheet(shell), "building": {**_sheet(shell)["building"], "shell_evidence": [
            {"part": "volumes/0", "basis": "seen"}, {"part": "/volumes/1", "basis": "seen"}]}}
    )  # fmt: skip
    b = sheet.building
    assert b.shell is not None and [v.key for v in b.shell.volumes] == ["main", "garage"]
    assert len(b.shell.bands) == 1 and len(b.shell_evidence) == 1
    assert any("volume 3" in d for d in b.shell_dropped)
    assert any("unknown volume nope" in d for d in b.shell_dropped)
    picture = spec_from_shell(sheet, name="House", storey_height=None)
    assert picture is not None and any("Left out of the shell" in a for a in picture.applied)


def test_a_shell_with_no_house_volume_left_falls_back_and_says_why() -> None:
    shell = {"volumes": [{"key": "g", "x_m": 0, "y_m": 0, "width_m": 6, "depth_m": 6,
                          "garage": True, "roof": {"type": "flat"}}]}  # fmt: skip
    result = _import(_sheet(shell, estimated_width_m=12, estimated_depth_m=9))
    assert result.model is not None
    assert any("shell read from the pictures was not valid" in a for a in result.sheet.applied)


def _refine(*answers: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Any:
    import asyncio

    from app.modules.plan_import import service
    from tests.ai.helpers import ScriptedAIProvider

    provider = ScriptedAIProvider(*answers)
    monkeypatch.setattr(service, "get_ai_provider", lambda: provider)
    monkeypatch.setattr(service, "crop_plan_image", lambda image, box: SimpleNamespace(png=b"x"))
    reading = ImportReading(sheet=SheetReading.model_validate(_sheet(SHELL)))
    out = asyncio.run(
        service.refine_shell_reading(
            reading,
            PlanImage(b"", 800, 500),
            PROJECT,  # type: ignore[arg-type]
            "House",
        )
    )
    return out, provider


def _hipped_garage() -> dict[str, Any]:
    shell: dict[str, Any] = json.loads(json.dumps(SHELL))
    shell["volumes"][1]["roof"] = {"type": "hip"}
    return shell


def test_a_correction_is_kept_only_when_the_ai_rates_it_higher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, provider = _refine(
        {"match": 5, "differences": ["The garage roof is hipped."], "shell": _hipped_garage()},
        {"match": 8, "differences": [], "shell": _hipped_garage()},
        monkeypatch=monkeypatch,
    )
    assert [r.match for r in out.rounds] == [5, 8]
    assert out.kept == 1
    assert out.reading.sheet.building.shell.volumes[1].roof.type == RoofType.HIP
    # Two images each time: the picture and BuildAI's render of the current house.
    assert all(len(r.messages[0].images) == 2 for r in provider.requests)


def test_a_worse_rated_correction_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    out, _ = _refine(
        {"match": 7, "differences": ["x"], "shell": _hipped_garage()},
        {"match": 4, "differences": ["worse"], "shell": SHELL},
        {"match": 6, "differences": ["y"], "shell": _hipped_garage()},
        monkeypatch=monkeypatch,
    )
    assert [r.match for r in out.rounds] == [7, 4, 6]
    assert out.kept == 0
    assert out.reading.sheet.building.shell.volumes[1].roof.type == RoofType.GABLE


def test_a_house_over_its_garage_read_as_one_garage_box_keeps_the_house() -> None:
    shell = {"volumes": [{"key": "cottage", "x_m": 0, "y_m": 0, "width_m": 10, "depth_m": 8,
                          "storeys": 2, "garage": True, "roof": {"type": "gable"}}]}  # fmt: skip
    b = SheetReading.model_validate(_sheet(shell)).building
    assert b.shell is not None and not b.shell.volumes[0].garage
    assert any("garage under cottage" in d for d in b.shell_dropped)


def _read(*answers: Any) -> Any:
    import asyncio

    from app.modules.ai.plan_reading import read_sheet
    from app.modules.ai.structured import AIImage, AITask
    from tests.ai.helpers import ScriptedAIProvider

    provider = ScriptedAIProvider(*answers)
    png = AIImage(media_type="image/png", data=b"\x89PNG fake")
    result = asyncio.run(read_sheet(provider, png, lambda box: png, max_tokens=4000, max_repairs=1))
    tasks = [r.task for r in provider.requests]
    assert tasks[0] == AITask.READ_DRAWING_SHEET
    return result.reading, tasks


def test_a_pictures_only_read_gets_its_openings_in_a_second_call() -> None:
    from app.modules.ai.structured import AITask

    openings = {
        "openings": [
            {"volume": "main", "facade": "front", "storey": 1, "center": 0.3, "width_m": 1.2},
            {"volume": "main", "facade": "front", "storey": 0, "center": 0.5, "width_m": 1.0,
             "kind": "entrance"},
            {"volume": "main", "facade": "front", "storey": 0, "center": 0.6, "width_m": 1.0,
             "kind": "entrance"},
            {"volume": "porch", "facade": "front", "center": 0.5, "width_m": 1.0},
            {"volume": "main", "facade": "rear", "center": 1.7, "width_m": 1.0},
        ]
    }  # fmt: skip
    reading, tasks = _read(_angled(_sheet(SHELL)), NO_WALLS, openings)
    assert tasks == [
        AITask.READ_DRAWING_SHEET,
        AITask.MARK_PICTURE,
        AITask.READ_SHELL_OPENINGS,
    ]
    b = reading.sheet.building
    assert b.shell is not None
    assert [(o.kind, o.center) for o in b.shell.openings] == [("window", 0.3), ("entrance", 0.5)]
    dropped = " | ".join(b.shell_dropped)
    assert "unknown volume porch" in dropped and "opening 5" in dropped
    assert "further entrance" in dropped
    # The house is built with them.
    result = _from_reading(
        reading,
        PlanImage(b"", 800, 500),
        ImportOptions(),
        PROJECT,  # type: ignore[arg-type]
        "House",
        None,
    )
    assert result.model is not None and result.can_import


def test_failed_openings_read_keeps_the_shell_and_says_so() -> None:
    reading, _ = _read(_angled(_sheet(SHELL)), NO_WALLS, None, None)
    assert reading.sheet.building.shell is not None
    assert reading.sheet.building.shell.openings == []
    assert any("spaced evenly" in n for n in reading.notes)


def test_a_shell_with_no_house_on_the_ground_falls_back_and_says_why() -> None:
    """Regression (picture 06, 2026-12-23): the house read as starting on storey 1 above a
    small garage raised StopIteration in the builder, which hung the import's worker thread."""
    shell = {
        "volumes": [
            {"key": "main", "x_m": 0, "y_m": 0, "width_m": 11, "depth_m": 9, "storeys": 2,
             "base_storey": 1, "roof": {"type": "gable"}},
            {"key": "garage", "x_m": 7.8, "y_m": 0, "width_m": 3.2, "depth_m": 6,
             "garage": True, "roof": {"type": "flat"}},
        ],
        "entrance": "main",
    }  # fmt: skip
    b = SheetReading.model_validate(_sheet(shell, estimated_width_m=11)).building
    assert b.shell is None
    assert any("ground" in d for d in b.shell_dropped)
    result = _import(_sheet(shell, estimated_width_m=11, estimated_depth_m=9))
    assert result.model is not None
    assert any("not valid" in a and "ground" in a for a in result.sheet.applied)


def _variant(roof: str, *, garage: bool = True, chimney: bool = False) -> dict[str, Any]:
    shell: dict[str, Any] = json.loads(json.dumps(SHELL))
    shell["volumes"][0]["roof"] = {"type": roof, "pitch_deg": {"hip": 30, "gable": 40}[roof]}
    if not garage:
        shell["volumes"] = shell["volumes"][:1]
    if chimney:
        shell["chimneys"] = [{"volume": "main", "facade": "left"}]
    return _sheet(shell)


def test_three_readings_vote_fact_by_fact() -> None:
    from app.modules.plan_import.domain.consensus import vote

    sheets = [
        SheetReading.model_validate(_variant("gable", garage=False)),
        SheetReading.model_validate(_variant("hip", chimney=True)),
        SheetReading.model_validate(_variant("hip")),
    ]
    out = vote(sheets)
    shell = out.sheet.building.shell
    assert shell is not None
    # Reading 3 agrees with every majority (hip, garage, no chimney).
    assert out.chosen == 2
    assert [v.key for v in shell.volumes] == ["main", "garage"]
    assert shell.volumes[0].roof.type == RoofType.HIP
    assert shell.chimneys == []  # 1 of 3 saw a chimney: the majority did not
    assert "main roof hip (2/3)" in out.notes[0] and "garage yes (2/3)" in out.notes[0]


def test_the_kept_reading_gets_the_majority_roof() -> None:
    from app.modules.plan_import.domain.consensus import vote

    sheets = [
        SheetReading.model_validate(_variant("gable")),
        SheetReading.model_validate(_variant("hip", garage=False)),
        SheetReading.model_validate(_variant("hip", garage=False)),
    ]
    out = vote(sheets)
    shell = out.sheet.building.shell
    assert shell is not None and out.chosen == 1
    assert shell.volumes[0].roof.type == RoofType.HIP
    assert shell.volumes[0].roof.pitch_deg == 30


def test_a_pictures_only_sheet_is_read_three_times_then_its_openings() -> None:
    import asyncio

    from app.modules.ai.plan_reading import read_sheet
    from app.modules.ai.structured import AIImage, AITask
    from tests.ai.helpers import ScriptedAIProvider

    provider = ScriptedAIProvider(
        *(_angled(_variant(roof)) for roof in ("gable", "hip", "hip")), NO_WALLS, {"openings": []}
    )
    png = AIImage(media_type="image/png", data=b"\x89PNG fake")
    result = asyncio.run(
        read_sheet(provider, png, lambda box: png, max_tokens=4000, max_repairs=1, picture_reads=3)
    )
    tasks = [r.task for r in provider.requests]
    assert tasks.count(AITask.READ_DRAWING_SHEET) == 3
    assert tasks[-1] == AITask.READ_SHELL_OPENINGS
    shell = result.reading.sheet.building.shell
    assert shell is not None and shell.volumes[0].roof.type == RoofType.HIP
    assert any(n.startswith("Read 3 times") for n in result.reading.notes)


def test_low_eaves_are_voted_with_their_median_height() -> None:
    from app.modules.plan_import.domain.consensus import vote

    def read(*eaves: float | None) -> float | None:
        sheets = []
        for value in eaves:
            raw = _variant("gable")
            raw["building"]["shell"]["volumes"][0]["roof"]["eaves_m"] = value
            sheets.append(SheetReading.model_validate(raw))
        shell = vote(sheets).sheet.building.shell
        assert shell is not None
        return shell.volumes[0].roof.eaves_m

    assert read(None, 0.4, 0.8) == 0.6  # two of three saw them
    assert read(0.4, None, None) is None  # one of three did not convince


def test_a_failed_extra_read_is_left_out_of_the_vote() -> None:
    import asyncio

    from app.modules.ai.plan_reading import read_sheet
    from app.modules.ai.structured import AIImage
    from tests.ai.helpers import ScriptedAIProvider

    provider = ScriptedAIProvider(
        _angled(_variant("hip")), _angled(_variant("gable")), None, None, NO_WALLS, {"openings": []}
    )
    png = AIImage(media_type="image/png", data=b"\x89PNG fake")
    result = asyncio.run(
        read_sheet(provider, png, lambda box: png, max_tokens=4000, max_repairs=1, picture_reads=3)
    )
    shell = result.reading.sheet.building.shell
    assert shell is not None
    # Two readings vote (1:1): the tie goes to the first reading.
    assert shell.volumes[0].roof.type == RoofType.HIP
    assert any(n.startswith("Read 2 times") for n in result.reading.notes)


def test_refine_keeps_the_facts_the_readings_voted_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression (pictures 06 and 11, 2026-12-23): one comparison call removed the garage
    that three readings agreed on. Voted structure is kept; other corrections still apply."""
    import asyncio

    from app.modules.plan_import import service
    from tests.ai.helpers import ScriptedAIProvider

    # One correction drops the garage and adds bands; the next round rates the result.
    corrected = json.loads(json.dumps(SHELL))
    corrected["volumes"] = corrected["volumes"][:1]
    corrected["bands"] = [{"volume": "main", "facades": ["front", "left"], "storey": 0}]
    kept = json.loads(json.dumps(SHELL))
    kept["bands"] = corrected["bands"]
    provider = ScriptedAIProvider(
        {"match": 5, "differences": ["no garage", "bands"], "shell": corrected},
        {"match": 7, "differences": [], "shell": kept},
    )
    monkeypatch.setattr(service, "get_ai_provider", lambda: provider)
    monkeypatch.setattr(service, "crop_plan_image", lambda image, box: SimpleNamespace(png=b"x"))
    reading = ImportReading(
        sheet=SheetReading.model_validate(_sheet(SHELL)),
        notes=["Read 3 times; kept reading 1 (agrees on 8 of 8 facts). Agreed: ..."],
    )
    out = asyncio.run(
        service.refine_shell_reading(
            reading,
            PlanImage(b"", 800, 500),
            PROJECT,  # type: ignore[arg-type]
            "House",
        )
    )
    shell = out.reading.sheet.building.shell
    assert shell is not None
    assert [v.key for v in shell.volumes] == ["main", "garage"]  # the voted garage stays
    assert {f.value for f in shell.bands[0].facades} == {"front", "left"}  # bands corrected
    assert any("garage" in (r.rejected or "") for r in out.rounds)


def test_each_facade_view_is_marked_and_the_house_is_built_to_the_measured_size() -> None:
    from app.modules.ai.structured import AITask

    sheet = _sheet(SHELL)
    half = {"x0": 0.0, "y0": 0.0, "x1": 0.5, "y1": 1.0}
    sheet["views"] = [
        {**sheet["views"][0], "ref": "V1", "title": "FRONT VIEW", "box": half},
        {**sheet["views"][0], "ref": "V2", "title": "TOP VIEW (AERIAL)",
         "box": {**half, "x0": 0.5, "x1": 1.0}},
    ]  # fmt: skip
    # On the front crop (400 x 500 pixels) the main box is 5.8 m high over 200 grid steps of
    # 0.5 pixel; 450 steps of 0.4 pixel across are 10.44 m.
    marks = {
        "facade": "rear",  # the written title wins
        "ground_y": 800,
        "boxes": [{"volume": "main", "x0": 100, "x1": 550, "eaves_y": 600, "top_y": 520}],
        "openings": [{"kind": "window", "x0": 200, "x1": 260, "y0": 620, "y1": 660}],
    }
    reading, tasks = _read(sheet, marks)
    assert tasks == [AITask.READ_DRAWING_SHEET, AITask.MARK_PICTURE]
    assert [v.facade for v in reading.marks.views] == ["front"]
    result = _from_reading(
        ImportReading.model_validate_json(reading.model_dump_json()),  # as sent back
        PlanImage(b"", 800, 500),
        ImportOptions(),
        PROJECT,  # type: ignore[arg-type]
        "House",
        None,
    )
    assert result.model is not None and result.can_import
    assert result.sheet is not None
    assert any("main 10.4 x" in a and "front view" in a for a in result.sheet.applied)


def test_a_side_seen_at_an_angle_is_marked_as_a_wall_and_unseen_sides_are_guessed() -> None:
    from app.modules.ai.structured import AITask

    sheet = _sheet(SHELL)
    view = sheet["views"][0]
    half = {"x0": 0.0, "y0": 0.0, "x1": 0.5, "y1": 1.0}
    sheet["views"] = [
        {**view, "ref": "V1", "title": "FRONT VIEW", "box": half},
        {**view, "ref": "V2", "title": "LEFT VIEW", "box": {**half, "x0": 0.5, "x1": 1.0}},
    ]
    front = {
        "facade": "front",
        "ground_y": 800,
        "boxes": [{"volume": "main", "x0": 100, "x1": 550, "eaves_y": 600, "top_y": 520}],
        "openings": [{"kind": "window", "x0": 200, "x1": 260, "y0": 620, "y1": 660}],
    }
    corner = {"facade": None, "straight": False, "ground_y": 800}  # no facade straight on
    walls = {
        "walls": [
            {
                "volume": "main",
                "facade": "right",  # the title says left
                "left_x": 300, "left_top_y": 450, "left_bottom_y": 750,
                "right_x": 800, "right_top_y": 380, "right_bottom_y": 780,
                "openings": [{"kind": "window", "x0": 500, "x1": 560, "y0": 460, "y1": 540}],
            }
        ]
    }  # fmt: skip
    reading, tasks = _read(sheet, front, corner, walls)
    assert tasks == [AITask.READ_DRAWING_SHEET, *[AITask.MARK_PICTURE] * 3]
    assert [v.facade for v in reading.marks.views] == ["front"]
    assert [w.facade for a in reading.marks.angled for w in a.walls] == ["left"]
    result = _from_reading(
        ImportReading.model_validate_json(reading.model_dump_json()),  # as sent back
        PlanImage(b"", 800, 500),
        ImportOptions(),
        PROJECT,  # type: ignore[arg-type]
        "House",
        None,
    )
    assert result.model is not None and result.can_import
    assert result.sheet is not None
    assert {s.facade: s.basis for s in result.sheet.sides} == {
        "front": "measured",
        "left": "angled",
        "right": "guessed",
        "rear": "guessed",
    }
    assert {line.kind for line in result.sheet.lines} == {"wall", "roof", "opening"}
    assert any(a.startswith("Not seen on the pictures") for a in result.sheet.applied)
