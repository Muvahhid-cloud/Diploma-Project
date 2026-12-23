"""One roof per volume (spec 1.5.0, design.composition.roofs, N4 step 6, docs/3d-engine.md
§16.22).

The engine gives the whole house the roof type of `style.roof` and the attached garage a flat
roof. A composition may ask for another roof on each volume — the main block, the wing of an
L/T plan, the garage — e.g. a hipped main block with a gabled garage, or a gable end toward the
street. On the chosen, valid model this module rebuilds the roof of each requested volume from
the walls that support it:

- the outline is the supporting walls' outer faces plus the overhang, except on a side that
  stands against the house (`abutting_sides`, shared with the geometric check), where the roof
  meets the wall without overhang;
- a gable's ridge runs away from such a wall (its gable end against the house), a shed rises
  toward it (a lean-to); a hip roof needs four free sides, so a hip against the house is refused;
- the eaves sit so the roof's underside meets the wall tops at their outer face (as `_roofs`).

Each roof is kept only if the model stays valid and adds no rules finding; otherwise the model
keeps the roof it had and `LAYOUT_ROOF_SKIPPED` says why. A roof for a volume the house does
not have (a wing on a rectangular plan, a garage that was not built) is reported the same way.
Pure: same model + spec + config = same result.
"""

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from shapely import unary_union
from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import Column, Element, Roof, Wall
from app.modules.building.enums import RelationshipKind, RoofType, WallKind
from app.modules.building.geometry import abutting_sides, wall_frame
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Vec2, Vec3
from app.modules.building.specification import BuildingSpecification, VolumeRoof
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.build import _shed_high_side
from app.modules.layout.config import LayoutConfig
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile

ROOF_KEYS: dict[str, str] = {"main": "roof:main", "wing": "roof:wing", "garage": "roof:garage"}
VOLUME_LABELS: dict[str, str] = {"main": "main block", "wing": "wing", "garage": "garage"}
_COMPASS: dict[str, Literal["N", "S", "E", "W"]] = {
    "north": "N",
    "south": "S",
    "east": "E",
    "west": "W",
}

Ridge = Literal["x", "y"]


@dataclass
class Roofed:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


class _RefusedError(Exception):
    pass


def _rnd(v: float) -> float:
    return round(v, 3)


def apply_roofs(
    model: BuildingModel,
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    materials: Iterable[str] | None,
) -> Roofed:
    composition = spec.design.composition
    if composition is None or not composition.roofs:
        return Roofed(model)
    result = Roofed(model)
    findings = {(i.code, i.path) for i in check_model(model, profile)}
    known = error_keys(validate_model(model, material_ids=materials))
    for i, request in enumerate(composition.roofs):
        path = f"/design/composition/roofs/{i}"
        what = f"The {request.type.value} roof on the {VOLUME_LABELS[request.volume]}"
        # Generated houses key their roofs roof:main / roof:wing / roof:garage; imported ones
        # may have several wings (roof:wing:1, roof:wing:2, ...): each gets the roof.
        key = ROOF_KEYS[request.volume]
        roofs = [
            el
            for el in result.model.elements
            if isinstance(el, Roof)
            and (el.semantic_key == key or (el.semantic_key or "").startswith(key + ":"))
            and not (el.semantic_key or "").startswith("roof:terrace")
        ]
        if not roofs:
            garage = spec.features.garage
            why = (
                "the garage is inside the house, under its roof"
                if request.volume == "garage" and garage is not None and garage.integrated
                else f"this house has no {VOLUME_LABELS[request.volume]}"
            )
            result.warnings.append(_skip(path, what, why))
            continue
        try:
            rebuilt = {r.id: _rebuild(result.model, r, request, spec, config) for r in roofs}
        except _RefusedError as exc:
            result.warnings.append(_skip(path, what, str(exc)))
            continue
        elements: list[Element] = [rebuilt.get(el.id, el) for el in result.model.elements]
        new_roof = rebuilt[roofs[0].id]
        candidate = result.model.model_copy(update={"elements": elements})
        bad = new_errors(validate_model(candidate, material_ids=materials), known)
        new = [f for f in check_model(candidate, profile) if (f.code, f.path) not in findings]
        if bad or new:
            result.warnings.append(_skip(path, what, (bad or new)[0].message))
            continue
        result.model = candidate
        findings = {(f.code, f.path) for f in check_model(candidate, profile)}
        result.notes.append(f"{what} was built ({_describe(new_roof)}).")
    return result


def _skip(path: str, what: str, why: str) -> Issue:
    return Issue(
        severity="warning",
        code="LAYOUT_ROOF_SKIPPED",
        path=path,
        message=f"{what} was not built: {why}. The previous roof was kept.",
    )


def _describe(roof: Roof) -> str:
    pr = roof.properties
    if pr.roof_type == RoofType.FLAT:
        return "flat"
    ridge = "along the street" if pr.ridge_axis == "x" else "across the street"
    if pr.roof_type == RoofType.SHED:
        return f"{pr.pitch_deg:g}°, rising to the {pr.high_side} side"
    return f"{pr.pitch_deg:g}°, ridge {ridge}"


def _rebuild(
    model: BuildingModel,
    roof: Roof,
    request: VolumeRoof,
    spec: BuildingSpecification,
    config: LayoutConfig,
) -> Roof:
    bearers = [
        el
        for el in model.elements
        if isinstance(el, Wall | Column)
        and any(
            r.kind == RelationshipKind.SUPPORTS and r.target_id == roof.id for r in el.relationships
        )
    ]
    if not bearers:
        raise _RefusedError("no wall carries it")
    if any(isinstance(b, Column) for b in bearers):
        raise _RefusedError("it stands on posts")
    walls = [b for b in bearers if isinstance(b, Wall)]
    elevation = {lvl.id: lvl.elevation for lvl in model.levels}

    def at(level: uuid.UUID | None) -> float:
        if level is None or level not in elevation:
            raise _RefusedError("it is not on a storey")
        return elevation[level]

    roof_base = at(roof.level_id)
    tops = {_rnd(at(w.level_id) + w.position.z + w.dimensions.height - roof_base) for w in walls}
    if len(tops) != 1:
        raise _RefusedError("the walls under it have different heights")
    top = tops.pop()

    bodies = {w.id: ShapelyPolygon(wall_frame(w).footprint()) for w in walls}
    supports = {w.id for w in walls}
    # Walls the roof could stand against rise beside its walls; the storeys below them (same
    # plan, their tops at most the supporting walls' base) are not beside it.
    base = min(at(w.level_id) + w.position.z for w in walls)
    others = [
        ShapelyPolygon(wall_frame(w).footprint())
        for w in model.elements
        if isinstance(w, Wall)
        and w.id not in supports
        and w.properties.wall_kind == WallKind.EXTERIOR
        and at(w.level_id) + w.position.z + w.dimensions.height > base + 0.01
    ]
    bx0, by0, bx1, by1 = unary_union(list(bodies.values())).bounds
    abutting = abutting_sides((bx0, by0, bx1, by1), others)

    roof_type = request.type
    style = spec.style.roof
    edge = spec.design.composition.roof_edge if spec.design.composition is not None else None
    t = config.roof_thickness
    covering = (
        config.roof_coverings[request.covering]
        if request.covering is not None and roof_type != RoofType.FLAT
        else config.roof_coverings[style.covering]
        if style.covering is not None and roof_type != RoofType.FLAT
        else config.roof_materials[roof_type]
    )

    if roof_type == RoofType.FLAT:
        parapet = config.parapet_height * (0.7 if request.volume == "garage" else 1.0)
        over = 0.0
        thickness = t
        fascia: str | None = None
        if edge is not None and request.volume != "garage":
            # The composition's roof edge (1.4.0) on the house's own flat roofs.
            over, parapet, thickness = edge.overhang_m, 0.0, config.fascia_depth
            fascia = config.fascia_finish(edge.fascia) if edge.fascia is not None else None
        outline = _outline((bx0, by0, bx1, by1), over, abutting)
        return _roof_like(
            roof,
            outline,
            _rnd(top + thickness),
            RoofType.FLAT,
            0.0,
            over,
            "x",
            parapet,
            None,
            covering,
            thickness,
            fascia,
        )

    shed = roof_type == RoofType.SHED
    default_pitch = config.shed_pitch_deg if shed else config.roof_pitch_deg
    style_pitch = style.pitch_deg if style.type == roof_type else None
    pitch = request.pitch_deg or style_pitch or default_pitch
    over = (
        edge.overhang_m
        if shed and edge is not None and edge.overhang_m > 0
        else style.overhang_m or config.roof_overhang
    )
    wanted: Ridge | None = (
        None if request.ridge is None else ("x" if request.ridge == "along_street" else "y")
    )
    high: Literal["N", "S", "E", "W"] | None = None
    if abutting:
        if roof_type == RoofType.HIP:
            raise _RefusedError(
                "a hipped roof slopes down on all four sides, and this volume stands against "
                "the house (a gable or a lean-to shed roof fits)"
            )
        axes = {"x" if s in ("west", "east") else "y" for s in abutting}
        if len(axes) > 1:
            raise _RefusedError("it stands against the house on two sides")
        # A gable's ridge runs away from the house wall (its gable end against it); a shed's
        # eaves run along that wall, rising toward it (a lean-to).
        across_wall: Ridge = axes.pop()  # type: ignore[assignment]
        along_wall: Ridge = "y" if across_wall == "x" else "x"
        ridge = along_wall if shed else across_wall
        if wanted is not None and wanted != ridge:
            raise _RefusedError(
                "its ridge would run along the house wall it stands against"
                if not shed
                else "its slope must rise toward the house wall it stands against"
            )
        if shed:
            high = _COMPASS[sorted(abutting)[0]]
    else:
        ridge = wanted or ("x" if bx1 - bx0 >= by1 - by0 else "y")
        if shed:
            high = _shed_high_side(spec, ridge)
            if (high in ("N", "S")) != (ridge == "x"):
                ridge = "x" if high in ("N", "S") else "y"
    outline = _outline((bx0, by0, bx1, by1), over, abutting)
    eave_z = _rnd(top - over * math.tan(math.radians(pitch)) + t)
    return _roof_like(
        roof, outline, eave_z, roof_type, pitch, over, ridge, 0.0, high, covering, t, None
    )


def _outline(
    bounds: tuple[float, float, float, float], over: float, abutting: set[str]
) -> list[tuple[float, float]]:
    x0, y0, x1, y1 = bounds
    w = x0 - (0.0 if "west" in abutting else over)
    e = x1 + (0.0 if "east" in abutting else over)
    s = y0 - (0.0 if "south" in abutting else over)
    n = y1 + (0.0 if "north" in abutting else over)
    return [(_rnd(w), _rnd(s)), (_rnd(e), _rnd(s)), (_rnd(e), _rnd(n)), (_rnd(w), _rnd(n))]


def _roof_like(
    roof: Roof,
    outline: list[tuple[float, float]],
    z: float,
    roof_type: RoofType,
    pitch: float,
    overhang: float,
    ridge: Ridge,
    parapet: float,
    high_side: Literal["N", "S", "E", "W"] | None,
    material: str,
    thickness: float,
    fascia: str | None,
) -> Roof:
    """The same roof element (id, name, level, relationships) with a new shape."""
    ox = min(p[0] for p in outline)
    oy = min(p[1] for p in outline)
    return roof.model_copy(
        update={
            "position": Vec3(x=ox, y=oy, z=z),
            "material_id": material,
            "dimensions": roof.dimensions.model_copy(
                update={"thickness": thickness, "overhang": _rnd(overhang)}
            ),
            "properties": roof.properties.model_copy(
                update={
                    "roof_type": roof_type,
                    "outline": [Vec2(x=_rnd(x - ox), y=_rnd(y - oy)) for x, y in outline],
                    "pitch_deg": float(pitch),
                    "ridge_axis": ridge,
                    "parapet_height": _rnd(parapet),
                    "high_side": high_side,
                    "fascia_material_id": fascia,
                }
            ),
        }
    )
