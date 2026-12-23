"""Picture test set and fidelity score (S6; manual — never in CI).

Every `evals/pictures/<name>.(png|jpg|jpeg|webp|pdf)` with a `<name>.json` checklist (version 2,
`evals/checklist.py`) is a test picture. Two modes:

- `read`   — PAID: the real AI reads each picture (as the app's import preview does); the reading
             is saved, then built and scored. Prints the number of AI calls and refuses to run
             without `--yes` (ask the user first: real AI calls cost money).
- `refine` — PAID: S5, the AI rates the built house (a six-view render) against the picture
             and corrects the shell, up to 3 calls; the best-rated reading replaces the saved
             one (the first is kept in `readings-unrefined/`), then it is scored.
- `replay` — FREE: rebuilds every picture from its last saved reading with the current engine and
             scores it. Run it after every engine step; only a new reading prompt needs `read`.

Usage (apps/api; keep temp files off C:):
    python evals/picture_batch.py replay [name ...]
    python evals/picture_batch.py read --yes [--parallel=4] [name ...]

Writes to PICTURE_BATCH_OUT (default ../../.tmp/pictures, on the project drive):
`readings/<name>.json` (the last reading), `<name>.model.json`, `results.json` (this run) and
appends one line per run to `history.jsonl`; prints each picture's score, what it missed, and the
change against the previous run.
"""

import asyncio
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.modules.ai.prompts.sheet_reading import SHEET_READING_PROMPT_VERSION
from app.modules.layout.config import ENGINE_VERSION
from app.modules.plan_import.domain.sheet import ImportReading
from app.modules.plan_import.schemas import ImportOptions
from app.modules.plan_import.service import (
    _build_safely,
    _image,
    _read_with_ai,
    refine_shell_reading,
)
from evals.checklist import Checklist, Fidelity, score
from evals.fidelity_facts import measure_house

PICTURES = Path(__file__).resolve().parent / "pictures"
OUT = Path(os.environ.get("PICTURE_BATCH_OUT", "../../.tmp/pictures"))
SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".pdf")
COST_PER_PICTURE_USD = (0.04, 0.12)  # 3 voted sheet reads + the openings read (estimate)
REFINE_COST_PER_PICTURE_USD = (0.01, 0.04)  # up to 3 shell checks with two images each


def pictures(only: set[str], *, scored: bool) -> list[Path]:
    """The test pictures (`scored`: only those with a checklist; a reading needs none)."""
    return sorted(
        p
        for p in PICTURES.iterdir()
        if p.suffix.lower() in SUFFIXES
        and (not scored or p.with_suffix(".json").exists())
        and (not only or p.stem in only)
    )


def checklist(path: Path) -> Checklist:
    return Checklist.model_validate_json(path.with_suffix(".json").read_text("utf-8"))


def _build(path: Path, reading: ImportReading, ai_model: str | None) -> tuple[Any, bool, Any]:
    image = _image(path.read_bytes(), path.name)
    project: Any = SimpleNamespace(id=uuid.UUID(int=99), rules_profile_id="generic-residential@1")
    result = _build_safely(reading, image, ImportOptions(), project, path.stem, ai_model)
    return result.model, result.can_import, result


async def one(path: Path, mode: str) -> dict[str, Any]:
    saved = OUT / "readings" / f"{path.stem}.json"
    if mode == "refine":
        if not saved.exists():
            return {"picture": path.name, "skipped": "no saved reading (run `read` once)"}
        doc = json.loads(saved.read_text("utf-8"))
        backup = OUT / "readings-unrefined" / saved.name
        if not backup.exists():
            backup.write_text(json.dumps(doc), "utf-8")
        image = _image(path.read_bytes(), path.name)  # noqa: ASYNC240
        project: Any = SimpleNamespace(
            id=uuid.UUID(int=99), rules_profile_id="generic-residential@1"
        )
        refined = await refine_shell_reading(
            ImportReading.model_validate(doc["reading"]), image, project, path.stem
        )
        reading, ai_model = refined.reading, refined.ai_model or doc.get("ai_model")
        saved.write_text(
            json.dumps({"ai_model": ai_model, "reading": json.loads(reading.model_dump_json())}),
            "utf-8",
        )
        rounds = [{"match": r.match, "differences": r.differences[:6]} for r in refined.rounds]
    elif mode == "read":
        image = _image(path.read_bytes(), path.name)  # noqa: ASYNC240 (manual script)
        reading, ai_model = await _read_with_ai(image)
        saved.write_text(
            json.dumps({"ai_model": ai_model, "reading": json.loads(reading.model_dump_json())}),
            "utf-8",
        )
    else:
        if not saved.exists():
            return {"picture": path.name, "skipped": "no saved reading (run `read` once)"}
        doc = json.loads(saved.read_text("utf-8"))
        reading = ImportReading.model_validate(doc["reading"])
        ai_model = doc.get("ai_model")
    if mode != "refine":
        rounds = []
    model, importable, result = await asyncio.to_thread(_build, path, reading, ai_model)
    facts = measure_house(model).to_dict() if model is not None else None
    if model is not None:
        (OUT / f"{path.stem}.model.json").write_text(model.model_dump_json(), "utf-8")
    if not path.with_suffix(".json").exists():
        return {"picture": path.name, "skipped": "read and built; no checklist yet"}
    fidelity: Fidelity = score(facts, importable, checklist(path).expect)
    return {
        "picture": path.name,
        "ai_model": ai_model,
        "score": fidelity.score,
        "earned": fidelity.earned,
        "total": fidelity.total,
        "missed": [i.model_dump() for i in fidelity.missed],
        "facts": facts,
        "applied": result.sheet.applied if result.sheet else [],
        "rounds": rounds,
        "errors": [i.message for i in result.issues if i.severity == "error"][:5],
    }


def _previous() -> dict[str, float]:
    history = OUT / "history.jsonl"
    if not history.exists():
        return {}
    lines = [ln for ln in history.read_text("utf-8").splitlines() if ln.strip()]
    if not lines:
        return {}
    last: dict[str, float] = json.loads(lines[-1])["scores"]
    return last


async def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("read", "replay", "refine"):
        print(__doc__)
        return 2
    mode, rest = argv[0], argv[1:]
    yes = "--yes" in rest
    only = {a for a in rest if not a.startswith("--")}
    chosen = pictures(only, scored=mode == "replay")
    if not chosen:
        print(f"No pictures with a checklist in {PICTURES}")
        return 1
    if mode == "read":
        lo, hi = (len(chosen) * c for c in COST_PER_PICTURE_USD)
        print(f"`read` sends {len(chosen)} picture(s) to the real AI: about ${lo:.2f}-${hi:.2f}.")
        if not yes:
            print("Not run. Ask the user, then repeat with --yes.")
            return 3
    (OUT / "readings").mkdir(parents=True, exist_ok=True)
    (OUT / "readings-unrefined").mkdir(parents=True, exist_ok=True)
    before = _previous()
    parallel = next((int(a.split("=", 1)[1]) for a in rest if a.startswith("--parallel=")), 1)
    gate = asyncio.Semaphore(max(1, parallel))

    async def guarded(p: Path) -> dict[str, Any]:
        async with gate:
            try:
                out = await one(p, mode)
            except Exception as exc:  # a failed reading must not stop the paid batch
                cause = exc.__cause__ or exc
                issues = getattr(exc, "issues", None) or getattr(cause, "issues", None) or []
                out = {
                    "picture": p.name,
                    "skipped": f"failed: {exc!s}"[:300],
                    "issues": [str(i)[:300] for i in issues][:20],
                }
            print(f"done: {p.name}", flush=True)
            return out

    results = list(await asyncio.gather(*(guarded(p) for p in chosen)))
    (OUT / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), "utf-8")
    scores = {r["picture"]: r["score"] for r in results if "score" in r}
    for r in results:
        if "skipped" in r:
            print(f"{r['picture']}: skipped ({r['skipped']})")
            for issue in r.get("issues", []):
                print(f"    {issue}")
            continue
        old = before.get(r["picture"])
        delta = f"  ({r['score'] - old:+.1f})" if old is not None else ""
        missed = ", ".join(f"{m['id']}" for m in r["missed"]) or "-"
        print(f"{r['picture']}: {r['score']:.1f}{delta}  missed: {missed}")
        if r.get("rounds"):
            print("    AI match per round: " + " -> ".join(str(x["match"]) for x in r["rounds"]))
    if scores:
        mean = round(sum(scores.values()) / len(scores), 1)
        old_mean = round(sum(before.values()) / len(before), 1) if before else None
        trend = f" (was {old_mean})" if old_mean is not None else ""
        print(f"mean fidelity: {mean}{trend} over {len(scores)} picture(s)")
        entry = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "mode": mode,
            "engine": ENGINE_VERSION,
            "reading_prompt": SHEET_READING_PROMPT_VERSION,
            "mean": mean,
            "scores": scores,
        }
        with (OUT / "history.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
