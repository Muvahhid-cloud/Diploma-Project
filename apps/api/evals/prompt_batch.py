"""Quality batch (manual, paid AI; never in CI): run every prompt in a folder through the
real interpreter and the generation layout path (easing included, as generation/pipeline.py
does it)."""

import asyncio
import json
import os
import sys
import time
import traceback
import uuid
from pathlib import Path

from app.core.config import get_settings
from app.modules.ai.context import generation_context
from app.modules.ai.interpreter import InterpretationError, check_options, interpret
from app.modules.ai.providers import get_ai_provider
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import validate_model
from app.modules.generation.fallback import relaxations, widenings, wishes_missed
from app.modules.generation.pipeline import available_design_systems
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.layout.engine import LayoutError, LayoutResult, generate_layout
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile
from app.modules.rules.spec_checks import check_spec
from app.shared.data_files import material_ids, rules_profile

# Usage (apps/api, real provider in .env): python evals/prompt_batch.py evals/prompts [p01 ...]
# Writes <name>.spec.json, <name>.model.json and results.json into OUT (PROMPT_BATCH_OUT,
# default .tmp/prompts). Costs real money: ask the user first (about $0.002-0.15 per prompt).
DIR = Path(sys.argv[1])
OUT = Path(os.environ.get("PROMPT_BATCH_OUT", "../../.tmp/prompts"))
ONLY = set(sys.argv[2:])


def layout(
    spec: BuildingSpecification, profile: BuildingRulesProfile, mats: frozenset[str]
) -> tuple[LayoutResult | None, BuildingSpecification, list[str], str | None]:
    def run(sp: BuildingSpecification) -> LayoutResult:
        return generate_layout(
            sp, profile, id_namespace=uuid.UUID(int=7), seed=1, material_ids=mats
        )

    eased: list[str] = []
    r: LayoutResult | None
    try:
        r = run(spec)
    except LayoutError as e:
        r = None
        for o in relaxations(spec):
            try:
                r = run(o.spec)
                spec, eased = o.spec, [o.issue.message]
                break
            except LayoutError:
                continue
        if r is None:
            return None, spec, eased, f"{e.code}: " + "; ".join(i.message for i in e.issues[:3])
    assert r is not None  # noqa: S101 (manual script)
    missed = wishes_missed(r.warnings)
    for o in widenings(spec) if missed else ():
        try:
            b = run(o.spec)
        except LayoutError:
            continue
        if wishes_missed(b.warnings) < missed:
            spec, r, missed = o.spec, b, wishes_missed(b.warnings)
            eased.append(o.issue.message)
            if not missed:
                break
    return r, spec, eased, None


async def one(path: Path, sem: asyncio.Semaphore) -> dict:  # type: ignore[type-arg]
    async with sem:
        s = get_settings()
        profile = rules_profile(s.data_dir, "generic-residential@1")
        mats = material_ids(s.data_dir)
        designs = available_design_systems()
        out: dict = {"prompt": path.stem}  # type: ignore[type-arg]

        def validate(spec):  # type: ignore[no-untyped-def]
            return check_spec(
                spec, profile, floor_structure_m=DEFAULT_CONFIG.floor_slab_thickness
            ) + check_options(spec, None)

        t = time.time()
        try:
            it = await interpret(
                path.read_text("utf-8"),  # noqa: ASYNC240 (manual script)
                provider=get_ai_provider(),
                options=None,
                context=generation_context(
                    region_code="KZ-ALA", currency="KZT", profile=profile, design_systems=designs
                ),
                validate_spec=validate,
                max_repairs=1,
                max_tokens=16000,
            )
        except InterpretationError as e:
            out.update(
                stage="interpret",
                error=f"{e.code}: {e.message}",
                issues=[i.message for i in e.issues][:4],
            )
            return out
        except Exception as e:
            out.update(stage="interpret-crash", error=repr(e)[:300])
            return out
        out["ai_s"] = round(time.time() - t, 1)
        out["model"] = it.attempts[-1].model if it.attempts else None
        out["attempts"] = len(it.attempts)
        out["tokens_in"] = sum(a.input_tokens for a in it.attempts)
        out["tokens_out"] = sum(a.output_tokens for a in it.attempts)
        costs = [a.cost_usd for a in it.attempts if a.cost_usd is not None]
        out["cost_usd"] = float(sum(costs)) if costs else None
        out["warnings_ai"] = [w.message for w in it.warnings]
        if it.spec is None:
            out.update(stage="clarification", questions=list(it.draft.clarification_questions))
            return out
        (OUT / f"{path.stem}.spec.json").write_text(it.spec.model_dump_json(indent=1), "utf-8")
        t = time.time()
        try:
            r, _spec, eased, err = await asyncio.to_thread(layout, it.spec, profile, mats)
        except Exception:
            out.update(stage="layout-crash", error=traceback.format_exc()[-800:])
            return out
        out["layout_s"] = round(time.time() - t, 1)
        if r is None:
            out.update(stage="layout", error=err)
            return out
        out["eased"] = eased
        out["stage"] = "ok"
        out["errors"] = [
            i.message for i in validate_model(r.model, material_ids=mats) if i.severity == "error"
        ]
        out["findings"] = [i.message for i in check_model(r.model, profile)]
        out["warnings"] = [f"{w.code}: {w.message}" for w in r.warnings]
        rooms = [e for e in r.model.elements if e.type == "room"]
        out["rooms"] = sorted(f"{e.name} {e.dimensions.area:.0f}" for e in rooms)
        out["storeys"] = len(r.model.levels)
        (OUT / f"{path.stem}.model.json").write_text(r.model.model_dump_json(), "utf-8")
        return out


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 (manual script)
    sem = asyncio.Semaphore(4)
    paths = sorted(p for p in DIR.glob("p*.txt") if not ONLY or p.stem in ONLY)  # noqa: ASYNC240 (manual script)
    results = await asyncio.gather(*(one(p, sem) for p in paths))
    (OUT / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), "utf-8")
    for r in results:
        print(
            f"{r['prompt']}: {r['stage']}",
            r.get("error", ""),
            "| warn",
            len(r.get("warnings", [])),
            "| eased",
            len(r.get("eased", [])),
            "| err",
            len(r.get("errors", [])),
            "find",
            len(r.get("findings", [])),
        )


asyncio.run(main())
