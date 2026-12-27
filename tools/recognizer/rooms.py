"""The app's plan code (plan_import/domain/plan_map.py) for the training programs: the same rooms,
openings and furniture, as the JSON-like values the exams write."""

import sys
from pathlib import Path

import numpy as np

sys.path.append(str(Path(__file__).parents[2] / "apps" / "api"))

from app.modules.plan_import.domain import plan_map
from app.modules.plan_import.domain.plan_map import (  # noqa: F401
    DOOR,
    SIZES,
    grown,
    metre,
    rooms,
    widest,
)


def reading(parts: np.ndarray) -> tuple[dict, dict[str, list[dict]], list[list]]:
    """The plan as the app's `PlanReading`, the further boxes of angled rooms and the spots."""
    plan = plan_map.find_plan(parts)

    def box(b: plan_map.Fractions) -> dict:
        return dict(zip(("x0", "y0", "x1", "y1"), b, strict=True))

    return (
        {
            "is_floor_plan": bool(plan.rooms),
            "rooms": [
                {"ref": r.ref, "name": f"Room {r.ref[1:]}", "box": box(r.boxes[0])}
                for r in plan.rooms
            ],
            "doors": [{"a": a, "b": b} for a, b in sorted({(d.room, d.other) for d in plan.doors})],
            "windows": [
                {"room": a, "side": b} for a, b in sorted({(w.room, w.other) for w in plan.windows})
            ],
        },
        {r.ref: [box(b) for b in r.boxes[1:]] for r in plan.rooms if len(r.boxes) > 1},
        [[o.room, o.other, o.x, o.y, o.width] for o in (*plan.doors, *plan.windows)],
    )


def things(names: np.ndarray, scale: float | None = None) -> list[dict]:
    """What stands on the plan, as the app's `Seen`."""
    return [{"what": t.what, "box": list(t.box)} for t in plan_map.find_things(names, scale)]
