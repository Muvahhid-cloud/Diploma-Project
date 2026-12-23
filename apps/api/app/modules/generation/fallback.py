"""Size targets an AI derived, eased just enough to lay out (docs/ai-pipeline.md §6.2).

The interpreter turns words like "roughly 12x10 m" into hard footprint limits and often sets
the gross floor area to exactly footprint x storeys. Walls take part of that area, so such a
specification has no feasible layout and the generation fails although the request is
perfectly buildable. For specifications made by the AI only, `relaxations` lists eased
variants to try in order — the gross area lowered to what the footprint holds, the footprint
limits widened a little (within the plot), finally the gross area left to the room program.
Each comes with the sentence the review shows. MUST requirements, room programs and rules
limits are never changed; numbers the user typed into the form are never eased (the caller
uses this for AI generations only). Pure.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from app.modules.building.issues import Issue
from app.modules.building.specification import BuildingSpecification

#: Share of a footprint left for rooms once walls are taken out (conservative).
USABLE_SHARE = 0.86
#: Footprint widening steps (fractions of the stated limit): "roughly" is a few percent.
WIDEN = (0.05, 0.10)


@dataclass(frozen=True)
class Relaxation:
    spec: BuildingSpecification
    issue: Issue


def _warn(message: str, path: str) -> Issue:
    return Issue(severity="warning", code="LAYOUT_TARGET_EASED", path=path, message=message)


def _plot_limits(spec: BuildingSpecification) -> tuple[float | None, float | None]:
    site = spec.site
    if site is None:
        return None, None
    w = site.plot_width_m - 2 * site.setback_side_m if site.plot_width_m else None
    d = (
        site.plot_depth_m - site.setback_front_m - site.setback_rear_m
        if site.plot_depth_m
        else None
    )
    return w, d


#: Warnings that mean a wish of the request was not met; a slightly looser "roughly" footprint
#: is tried when an AI generation has any (`widenings`), and kept only if it misses fewer.
WISH_CODES = frozenset({"ROOM_FACADE_UNMET", "LAYOUT_TREATMENT_SKIPPED"})


def wishes_missed(warnings: list[Issue]) -> int:
    return sum(1 for w in warnings if w.code in WISH_CODES)


def widenings(spec: BuildingSpecification) -> Iterator[Relaxation]:
    """The footprint limits widened 5 % and 10 % (never beyond the plot's buildable area)."""
    t = spec.targets
    w, d = t.max_footprint_width_m, t.max_footprint_depth_m
    if not (w or d):
        return
    pw, pd = _plot_limits(spec)
    for step in WIDEN:
        nw = round(w * (1 + step), 2) if w else None
        nd = round(d * (1 + step), 2) if d else None
        if (pw and nw and nw > pw) or (pd and nd and nd > pd):
            return
        yield Relaxation(
            spec.model_copy(
                update={
                    "targets": t.model_copy(
                        update={"max_footprint_width_m": nw, "max_footprint_depth_m": nd}
                    )
                }
            ),
            _warn(
                f"The footprint was given as roughly {w or '-'} x {d or '-'} m; it is up to "
                f"{nw or '-'} x {nd or '-'} m so the rooms fit as asked.",
                "/targets",
            ),
        )


def relaxations(spec: BuildingSpecification) -> Iterator[Relaxation]:
    t = spec.targets
    gross, w, d = t.gross_floor_area_m2, t.max_footprint_width_m, t.max_footprint_depth_m
    storeys = t.storeys or 1
    if gross is None and w and d:
        # A footprint without a floor area: the house fills the footprint (a program-sized
        # house can be too small for its stair and corridors).
        fills = round(w * d * USABLE_SHARE * storeys)
        if 20 <= fills <= 2000:
            yield Relaxation(
                spec.model_copy(
                    update={"targets": t.model_copy(update={"gross_floor_area_m2": float(fills)})}
                ),
                _warn(
                    f"The rooms alone are too small for a {w:g} x {d:g} m house with a stair;"
                    f" designed to fill the footprint (about {fills} m²).",
                    "/targets/gross_floor_area_m2",
                ),
            )
    if gross is not None and w and d:
        fits = round(w * d * USABLE_SHARE * storeys)
        if fits < gross and fits >= 20:
            yield Relaxation(
                spec.model_copy(
                    update={"targets": t.model_copy(update={"gross_floor_area_m2": float(fits)})}
                ),
                _warn(
                    f"About {gross:.0f} m² does not fit a {w:g} x {d:g} m footprint once walls "
                    f"are counted; designed for about {fits} m².",
                    "/targets/gross_floor_area_m2",
                ),
            )
    yield from widenings(spec)
    if gross is not None:
        yield Relaxation(
            spec.model_copy(update={"targets": t.model_copy(update={"gross_floor_area_m2": None})}),
            _warn(
                f"No layout reaches {gross:.0f} m² with these rooms and limits; the size follows "
                "the room program instead.",
                "/targets/gross_floor_area_m2",
            ),
        )
