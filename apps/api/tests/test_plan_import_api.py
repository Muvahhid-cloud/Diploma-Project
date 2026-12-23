"""Floor-plan import API (docs/plan-import.md, I1d): preview → import as a version."""

import io
import json
from typing import Any

from ezdxf.filemanagement import new as new_dxf
from PIL import Image

from app.modules.ai.providers import use_ai_provider
from app.modules.plan_import.service import MAX_FILE_BYTES
from tests.ai.helpers import ScriptedAIProvider
from tests.conftest import bearer, register
from tests.plan_import.drawings import sample_house, to_dxf
from tests.plan_import.readings import (
    composite_sheet,
    single_plan_sheet,
    small_house,
    upper_floor,
    view,
)


async def _project(client: Any, email: str = "ada@example.com") -> tuple[dict[str, str], str]:
    client.cookies.clear()
    h = bearer((await register(client, email=email))["access_token"])
    pid = (await client.post("/api/v1/projects", json={"name": "House"}, headers=h)).json()["id"]
    return h, pid


def _file(data: bytes, name: str = "ground-floor.dxf") -> dict[str, Any]:
    return {"file": (name, data, "application/dxf")}


async def test_preview_shows_the_building_without_storing_anything(client: Any) -> None:
    h, pid = await _project(client)
    resp = await client.post(
        f"/api/v1/projects/{pid}/imports/preview", files=_file(to_dxf(sample_house())), headers=h
    )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["unit"] == "mm" and preview["file_name"] == "ground-floor.dxf"
    assert preview["counts"] == {"walls": 5, "doors": 2, "windows": 2, "rooms": 2}
    assert preview["can_import"] is True
    assert preview["model"]["metadata"]["source"] == "import"
    assert {i["code"] for i in preview["issues"]} == {"RULE_GLAZING_RATIO"}  # shown, not hidden
    versions = (await client.get(f"/api/v1/projects/{pid}/versions", headers=h)).json()
    assert versions["items"] == []


async def test_import_creates_a_version_from_the_file(client: Any) -> None:
    h, pid = await _project(client)
    resp = await client.post(
        f"/api/v1/projects/{pid}/imports",
        files=_file(to_dxf(sample_house())),
        data={"name": "Kazakh steppe house", "storey_height_m": "3.2"},
        headers=h,
    )
    assert resp.status_code == 201, resp.text
    version = resp.json()
    assert version["source"] == "import"
    assert version["label"] == "Imported · ground-floor.dxf"
    assert version["model"]["building"]["name"] == "Kazakh steppe house"
    assert version["model"]["levels"][0]["height"] == 3.2
    rooms = sorted(e["name"] for e in version["model"]["elements"] if e["type"] == "room")
    assert rooms == ["Living room", "Спальня"]


async def test_unsupported_and_unreadable_files_are_refused_with_a_clear_message(
    client: Any,
) -> None:
    h, pid = await _project(client)
    url = f"/api/v1/projects/{pid}/imports/preview"
    dwg = await client.post(url, files=_file(b"AC1032...", "plan.dwg"), headers=h)
    assert dwg.status_code == 415
    assert dwg.json()["error"]["code"] == "IMPORT_FORMAT_UNSUPPORTED"
    assert "DXF" in dwg.json()["error"]["message"]
    txt = await client.post(url, files=_file(b"walls", "plan.txt"), headers=h)
    assert txt.status_code == 415
    png = await client.post(url, files=_file(b"\x89PNG broken", "plan.png"), headers=h)
    assert png.status_code == 422 and png.json()["error"]["code"] == "IMPORT_FILE_UNREADABLE"
    bad = await client.post(url, files=_file(b"not a drawing"), headers=h)
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "IMPORT_FILE_UNREADABLE"
    big = await client.post(url, files=_file(b"0" * (MAX_FILE_BYTES + 1)), headers=h)
    assert big.status_code == 413 and big.json()["error"]["code"] == "IMPORT_FILE_TOO_LARGE"


async def test_a_drawing_without_a_building_is_not_imported(client: Any) -> None:
    doc = new_dxf("R2018")
    doc.modelspace().add_line((0, 0), (5000, 0))
    out = io.StringIO()
    doc.write(out)
    h, pid = await _project(client)
    preview = await client.post(
        f"/api/v1/projects/{pid}/imports/preview",
        files=_file(out.getvalue().encode()),
        headers=h,
    )
    assert preview.status_code == 200
    body = preview.json()
    assert body["model"] is None and body["can_import"] is False
    assert "NO_WALLS" in {w["code"] for w in body["warnings"]}
    resp = await client.post(
        f"/api/v1/projects/{pid}/imports", files=_file(out.getvalue().encode()), headers=h
    )
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "IMPORT_MODEL_INVALID"


async def test_only_the_owner_can_import(client: Any) -> None:
    _, pid = await _project(client, "owner@example.com")
    h_other, _ = await _project(client, "other@example.com")
    resp = await client.post(
        f"/api/v1/projects/{pid}/imports/preview",
        files=_file(to_dxf(sample_house())),
        headers=h_other,
    )
    assert resp.status_code == 404


# --- Images and PDFs: AI reading (scripted, never a paid API) -> deterministic fitter ---


def _plan_image(fmt: str = "PNG") -> bytes:
    """A blank picture with the plan's proportions (the scripted AI does the reading)."""
    out = io.BytesIO()
    Image.new("RGB", (650, 411), "white").save(out, format=fmt)
    return out.getvalue()


async def test_image_preview_reads_with_ai_and_import_reuses_the_reading(client: Any) -> None:
    h, pid = await _project(client)
    reading = upper_floor().model_dump(mode="json")
    ai = ScriptedAIProvider(single_plan_sheet(), reading)
    with use_ai_provider(ai):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_plan_image(), "upper-floor.png"),
            headers=h,
        )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["source"] == "ai_reading" and preview["ai_model"] == "scripted-model"
    assert preview["can_import"] is True
    assert preview["counts"]["rooms"] >= 9 and preview["counts"]["windows"] == 7
    assert any("BALCONY" in n for n in preview["notes"])  # not built yet, and said so
    image_part = ai.requests[0].messages[0].images[0]
    assert image_part.media_type == "image/png" and image_part.data.startswith(b"\x89PNG")
    # One plan filling the sheet: read from the whole image (no crop).
    assert ai.requests[1].messages[0].images[0].data == image_part.data
    assert preview["sheet"]["plan_view"] == "V1" and preview["sheet"]["summary"] == "1 floor plan"

    # Import: the reading goes back with the file; no AI call (the scripted AI has no answers).
    with use_ai_provider(ScriptedAIProvider()):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports",
            files=_file(_plan_image(), "upper-floor.png"),
            data={"reading": json.dumps(preview["reading"])},
            headers=h,
        )
    assert resp.status_code == 201, resp.text
    version = resp.json()
    names = {e["name"] for e in version["model"]["elements"] if e["type"] == "room"}
    assert {"MASTER'S BEDROOM", "FAMILY", "BEDROOM 1"} <= names


async def test_pdf_plans_are_read_from_their_first_page(client: Any) -> None:
    h, pid = await _project(client)
    ai = ScriptedAIProvider(single_plan_sheet(), upper_floor().model_dump(mode="json"))
    with use_ai_provider(ai):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_plan_image("PDF"), "plans.pdf"),
            headers=h,
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["source"] == "ai_reading"
    assert ai.requests[0].messages[0].images[0].data.startswith(b"\x89PNG")


async def test_an_image_that_is_not_a_plan_and_an_import_without_reading(client: Any) -> None:
    h, pid = await _project(client)
    with use_ai_provider(ScriptedAIProvider({"is_architectural": False})):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_plan_image("JPEG"), "cat.jpg"),
            headers=h,
        )
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "IMPORT_NOT_A_PLAN"
    resp = await client.post(
        f"/api/v1/projects/{pid}/imports", files=_file(_plan_image(), "plan.png"), headers=h
    )
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "IMPORT_READING_INVALID"


async def test_an_invalid_ai_answer_is_repaired_once_then_refused(client: Any) -> None:
    h, pid = await _project(client)
    bad = {"is_floor_plan": True, "rooms": [{"ref": "R1", "name": "x", "box": {"x0": 1}}]}
    ai = ScriptedAIProvider(single_plan_sheet(), bad, bad)
    with use_ai_provider(ai):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_plan_image(), "plan.png"),
            headers=h,
        )
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "IMPORT_READING_INVALID"
    assert len(ai.requests) == 3  # the sheet, the plan's first answer and one repair


def _sheet_image() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1600, 1000), "white").save(out, format="PNG")
    return out.getvalue()


async def test_a_whole_sheet_is_read_view_by_view_and_its_facts_shape_the_house(
    client: Any,
) -> None:
    """Elevations, details, a sketch of another flat and the ground-floor plan on one sheet:
    the plan is cropped and read on its own; written heights and the roof are used."""
    h, pid = await _project(client)
    ai = ScriptedAIProvider(composite_sheet(), small_house().model_dump(mode="json"))
    with use_ai_provider(ai):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_sheet_image(), "working-drawing.png"),
            headers=h,
        )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert len(ai.requests) == 2  # the sheet, then its one main-building floor plan
    crop = ai.requests[1].messages[0].images[0].data
    assert crop != ai.requests[0].messages[0].images[0].data
    assert "Ground floor" in ai.requests[1].messages[0].content
    sheet = preview["sheet"]
    assert sheet["plan_view"] == "V3"
    assert {v["ref"]: v["readable"] for v in sheet["views"]}["V5"] is False
    assert sheet["building"]["roof_type"] == "hip"
    assert any("Hip roof" in a for a in sheet["applied"])
    assert any("2 storeys" in a for a in sheet["applied"])
    model = preview["model"]
    assert model["levels"][0]["height"] == 2.9  # 2.7 m ceiling as written + the 0.2 m floor
    roofs = [e for e in model["elements"] if e["type"] == "roof"]
    assert roofs[0]["properties"]["roof_type"] == "hip"
    assert preview["can_import"] is True

    # Import: the same reading back, nothing read again.
    with use_ai_provider(ScriptedAIProvider()):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports",
            files=_file(_sheet_image(), "working-drawing.png"),
            data={"reading": json.dumps(preview["reading"])},
            headers=h,
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["model"]["levels"][0]["height"] == 2.9


async def test_another_floor_plan_of_the_sheet_can_be_chosen_without_reading_again(
    client: Any,
) -> None:
    h, pid = await _project(client)
    sheet = {
        "is_architectural": True,
        "views": [
            view("V1", "floor_plan", (0.0, 0.0, 0.5, 1.0), "Ground floor", 0),
            view("V2", "floor_plan", (0.5, 0.0, 1.0, 1.0), "Upper floor", 1),
        ],
        "building": {"storeys": 2},
    }
    ai = ScriptedAIProvider(
        sheet, small_house().model_dump(mode="json"), upper_floor().model_dump(mode="json")
    )
    with use_ai_provider(ai):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_sheet_image(), "two-floors.png"),
            headers=h,
        )
    assert resp.status_code == 200, resp.text
    first = resp.json()
    assert first["sheet"]["plan_view"] == "V1" and first["counts"]["rooms"] == 3
    with use_ai_provider(ScriptedAIProvider()):  # no AI call: the reading is sent back
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_sheet_image(), "two-floors.png"),
            data={"reading": json.dumps(first["reading"]), "plan": "V2"},
            headers=h,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["sheet"]["plan_view"] == "V2"
        assert resp.json()["counts"]["rooms"] >= 9
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports",
            files=_file(_sheet_image(), "two-floors.png"),
            data={"reading": json.dumps(first["reading"]), "plan": "V7"},
            headers=h,
        )
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "IMPORT_READING_INVALID"


async def test_a_sheet_without_a_floor_plan_gets_a_designed_plan(client: Any) -> None:
    """User request (2026-11-16, §6.6): elevations or photos alone make a house; the layout
    engine designs the plan from what was read. (Before: NO_FLOOR_PLAN, not importable.)"""
    h, pid = await _project(client)
    sheet = {
        "is_architectural": True,
        "views": [
            view("V1", "elevation", (0.0, 0.0, 0.5, 1.0), "Front"),
            view("V2", "section", (0.5, 0.0, 1.0, 1.0), "Section A-A"),
        ],
        "building": {"storeys": 2, "roof_type": "gable"},
    }
    with use_ai_provider(ScriptedAIProvider(sheet)):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_sheet_image(), "elevations.png"),
            headers=h,
        )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["can_import"] is True and preview["warnings"] == []
    assert len(preview["model"]["levels"]) == 2 and preview["counts"]["rooms"] > 0
    assert preview["sheet"]["summary"] == "1 elevation and 1 section"
    assert preview["sheet"]["applied"][0].startswith("No floor plan on the sheet")
    resp = await client.post(
        f"/api/v1/projects/{pid}/imports",
        files=_file(_sheet_image(), "elevations.png"),
        data={"reading": json.dumps(preview["reading"])},
        headers=h,
    )
    assert resp.status_code == 201, resp.text
    # The review is kept with the version (2026-12-22): what was read and what it became.
    report = resp.json()["report"]
    assert report["notes"][0].startswith("No floor plan on the sheet")
    assert report["metrics"]["source"] == "ai_reading"
    assert report["metrics"]["reading"]["roof_type"] == "gable"


async def test_a_sheet_without_any_view_of_the_house_is_described_but_not_imported(
    client: Any,
) -> None:
    h, pid = await _project(client)
    sheet = {
        "is_architectural": True,
        "views": [view("V1", "detail", (0.0, 0.0, 1.0, 1.0), "Eaves detail")],
        "building": {},
    }
    with use_ai_provider(ScriptedAIProvider(sheet)):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_sheet_image(), "detail.png"),
            headers=h,
        )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["model"] is None and preview["can_import"] is False
    (warning,) = preview["warnings"]
    assert warning["code"] == "NO_FLOOR_PLAN"


async def test_a_floor_plan_that_cannot_be_read_is_left_out_and_said_so(client: Any) -> None:
    h, pid = await _project(client)
    sheet = {
        "is_architectural": True,
        "views": [
            view("V1", "floor_plan", (0.0, 0.0, 0.5, 1.0), "Ground floor", 0),
            view("V2", "floor_plan", (0.5, 0.0, 1.0, 1.0), "Upper floor", 1),
        ],
    }
    bad = {"is_floor_plan": True, "rooms": [{"ref": "R1"}]}
    ai = ScriptedAIProvider(sheet, small_house().model_dump(mode="json"), bad, bad)
    with use_ai_provider(ai):
        resp = await client.post(
            f"/api/v1/projects/{pid}/imports/preview",
            files=_file(_sheet_image(), "two-floors.png"),
            headers=h,
        )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["can_import"] is True
    assert any("'Upper floor' could not be read" in n for n in preview["notes"])
