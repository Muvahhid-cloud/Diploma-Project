"""Proof of concept for the riskiest assumption of the project (docs/pa2/05_proof_of_concept.md):

    An interpreter that states only intent, plus a deterministic engine that places everything,
    turns an ordinary sentence into a valid building model, the same one every time.

Each prompt of the design benchmark goes: text -> offline interpreter (no paid model call)
-> validated specification -> layout engine -> BuildingModel -> validation. Every house is
built twice; both models must be the same byte for byte.

    python -m evals.proof_of_concept            # all prompts
    python -m evals.proof_of_concept --first 5
"""

import argparse
import hashlib
import json
import statistics
import sys
import time
from dataclasses import dataclass

from app.modules.ai.providers.mock_interpreter import interpret_offline
from app.modules.ai.schemas.generation import SpecificationDraft
from app.modules.building.issues import errors
from app.modules.building.validation import validate_model
from app.modules.layout.config import DEFAULT_CONFIG, ENGINE_VERSION
from app.modules.layout.engine import LayoutError, generate_layout
from app.modules.rules.loader import load_rules_profile
from app.modules.rules.model_checks import check_model
from app.modules.rules.spec_checks import check_spec
from evals.design_benchmark import DATA_DIR, NAMESPACE, RULES_REF, load_cases


@dataclass(frozen=True)
class Proof:
    case: str
    outcome: str  # "built", or why no house was built
    valid: bool = False  # no validation error
    findings: int = 0  # advice of the rules profile that is not followed (a small window)
    same: bool = False  # the second build gives the same model
    elements: int = 0
    seconds: float = 0.0  # specification -> validated model


def prove(case: str, prompt: str) -> Proof:
    spec = SpecificationDraft.model_validate(interpret_offline(prompt)).specification
    if spec is None:
        return Proof(case, "asked a question")
    profile = load_rules_profile(DATA_DIR, RULES_REF)
    if errors(check_spec(spec, profile, floor_structure_m=DEFAULT_CONFIG.floor_slab_thickness)):
        return Proof(case, "refused: the request breaks a rule")
    library = json.loads((DATA_DIR / "materials" / "library.json").read_text("utf-8"))
    materials = {m["id"] for m in library["materials"]}
    prints = []
    start = time.perf_counter()
    try:
        for _ in range(2):
            model = generate_layout(
                spec, profile, id_namespace=NAMESPACE, seed=0, material_ids=materials
            ).model
            wrong = errors(validate_model(model, material_ids=materials))
            findings = check_model(model, profile)
            prints.append(hashlib.sha256(model.model_dump_json().encode()).hexdigest())
    except LayoutError as exc:
        return Proof(case, f"refused: {exc.code}")
    seconds = (time.perf_counter() - start) / 2
    return Proof(
        case,
        "built",
        valid=not wrong,
        findings=len(findings),
        same=prints[0] == prints[1],
        elements=len(model.elements),
        seconds=round(seconds, 2),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first", type=int, default=None, help="only the first N prompts")
    args = parser.parse_args()
    proofs = [prove(c["id"], c["prompt"]) for c in load_cases()[: args.first]]
    print(f"{'prompt':32} {'outcome':34} valid same  advice elements seconds")
    for p in proofs:
        row = f"{p.case:32} {p.outcome:34} {p.valid!s:5} {p.same!s:5} {p.findings:6}"
        print(f"{row} {p.elements:8} {p.seconds:7}")
    built = [p for p in proofs if p.outcome == "built"]
    times = sorted(p.seconds for p in built)
    print(
        f"\n{ENGINE_VERSION}: {len(proofs)} prompts, {len(built)} houses built, "
        f"{sum(p.valid for p in built)} valid, {sum(p.same for p in built)} reproduced exactly, "
        f"{sum(p.findings > 0 for p in built)} with advice of the rules profile not followed"
    )
    if times:
        p95 = times[max(0, -(-len(times) * 95 // 100) - 1)]
        print(f"specification -> model: median {statistics.median(times):.2f} s, p95 {p95:.2f} s")
    return 0 if built and all(p.valid and p.same for p in built) else 1


if __name__ == "__main__":
    sys.exit(main())
