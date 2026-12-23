"""A design composition applied to a house that already exists (spec 1.4.0, N4 step 2).

Imported houses (plan + render, docs/plan-import.md) are built from the drawing, not by the
layout engine, so the composition the AI read from the render is applied afterwards, with the
same machinery the engine uses (docs/3d-engine.md §16.21):

1. upper-volume offsets — `massing.apply_massing` (each facade moved, or refused and reported),
   then projections — `projections.apply_projections` (a stretch brought forward, 1.5.0);
2. face skins — the exterior walls' outside finish, per facade and storey (later zones win);
3. opening patterns — `treatments.apply_treatments` (`faces`: glass walls, ribbons, solid);
4. the roof edge — flat roofs overhang by `overhang_m` without a parapet, with a fascia band;
5. one roof per volume (1.5.0) — `roofs.apply_roofs` (main block and wings);
6. facade details (1.5.0) — `details.apply_details` (base band, gable cladding).

`front` is where the entrance is; an imported plan's front may face any compass direction, so
the composition is first turned into the model's frame (front = -y, `building/facades.py`).
Every step is kept only if the model stays valid and adds no rules finding; otherwise it is
left out and a warning says why. Pure and deterministic.
"""

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.composition import facade_zone_requests
from app.modules.building.elements import Element, Roof, Wall
from app.modules.building.enums import RoofType, WallKind
from app.modules.building.facades import facade_of_normal
from app.modules.building.geometry import to_absolute
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Vec2
from app.modules.building.specification import (
    BuildingSpecification,
    Composition,
    DesignIntent,
    FacadeSide,
    FrameFinish,
)
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.layout.details import apply_details
from app.modules.layout.massing import apply_massing
from app.modules.layout.projections import apply_projections
from app.modules.layout.roofs import apply_roofs
from app.modules.layout.treatments import apply_treatments
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile

Compass = Literal["north", "south", "east", "west"]

# Compass direction of each semantic facade, for each compass direction the entrance faces.
# Left/right are as seen from the street, looking at the front.
_TURN: dict[Compass, dict[FacadeSide, Compass]] = {
    "south": {
        FacadeSide.FRONT: "south",
        FacadeSide.REAR: "north",
        FacadeSide.LEFT: "west",
        FacadeSide.RIGHT: "east",
    },
    "north": {
        FacadeSide.FRONT: "north",
        FacadeSide.REAR: "south",
        FacadeSide.LEFT: "east",
        FacadeSide.RIGHT: "west",
    },
    "east": {
        FacadeSide.FRONT: "east",
        FacadeSide.REAR: "west",
        FacadeSide.LEFT: "south",
        FacadeSide.RIGHT: "north",
    },
    "west": {
        FacadeSide.FRONT: "west",
        FacadeSide.REAR: "east",
        FacadeSide.LEFT: "north",
        FacadeSide.RIGHT: "south",
    },
}
# The model frame names compass directions as facades (front = south = -y).
_FRAME: dict[Compass, FacadeSide] = {
    "south": FacadeSide.FRONT,
    "north": FacadeSide.REAR,
    "west": FacadeSide.LEFT,
    "east": FacadeSide.RIGHT,
}


def in_model_frame(composition: Composition, front: Compass) -> Composition:
    """`composition` with its facades turned so that `front` (the entrance's compass
    direction in the model) becomes the model frame's front."""

    def turn(side: FacadeSide) -> FacadeSide:
        return _FRAME[_TURN[front][side]]

    return composition.model_copy(
        update={
            "upper": [o.model_copy(update={"facade": turn(o.facade)}) for o in composition.upper],
            "faces": [
                f.model_copy(update={"facades": [turn(s) for s in f.facades]})
                for f in composition.faces
            ],
            # A ridge along the street runs along the front facade, wherever that faces.
            "roofs": [
                r.model_copy(update={"ridge": _SWAP_RIDGE[r.ridge]})
                if front in ("east", "west") and r.ridge is not None
                else r
                for r in composition.roofs
            ],
            "projections": [
                p.model_copy(update={"facade": turn(p.facade)}) for p in composition.projections
            ],
            "plinth": (
                composition.plinth.model_copy(
                    update={"facades": [turn(s) for s in composition.plinth.facades]}
                )
                if composition.plinth is not None
                else None
            ),
        }
    )


_SWAP_RIDGE: dict[str, str] = {"along_street": "across_street", "across_street": "along_street"}


@dataclass
class Composed:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


def _spec(
    composition: Composition, storeys: int, frame: FrameFinish | None
) -> BuildingSpecification:
    """The smallest specification that carries the composition into the engine's steps (they
    read design intent only; the dummy room is never looked up)."""
    return BuildingSpecification.model_validate(
        {
            "name": "Imported house",
            "targets": {"storeys": max(1, min(3, storeys))},
            "rooms": [{"key": "imported", "type": "bedroom"}],
            "design": DesignIntent(composition=composition, frame_finish=frame).model_dump(),
        }
    )


def _warn(path: str, message: str) -> Issue:
    return Issue(severity="warning", code="LAYOUT_TREATMENT_SKIPPED", path=path, message=message)


def _accept(
    candidate: BuildingModel,
    before: BuildingModel,
    profile: BuildingRulesProfile,
    materials: Iterable[str] | None,
) -> str | None:
    bad = new_errors(
        validate_model(candidate, material_ids=materials),
        error_keys(validate_model(before, material_ids=materials)),
    )
    if bad:
        return bad[0].message
    known = {(i.code, i.path) for i in check_model(before, profile)}
    new = [i for i in check_model(candidate, profile) if (i.code, i.path) not in known]
    return new[0].message if new else None


def _skins(
    spec: BuildingSpecification, model: BuildingModel, config: LayoutConfig
) -> list[Element]:
    zones = facade_zone_requests(spec)
    index = {lv.id: i for i, lv in enumerate(model.levels)}
    out: list[Element] = []
    for el in model.elements:
        if isinstance(el, Wall) and el.properties.wall_kind == WallKind.EXTERIOR:
            level = index.get(el.level_id, 0) if el.level_id else 0
            c, s = math.cos(el.rotation.z), math.sin(el.rotation.z)
            side = facade_of_normal(s, -c)  # the right-hand (outside) normal of a CCW wall
            finish = None
            for zone in zones:
                if zone.storeys == "ground" and level != 0:
                    continue
                if zone.storeys == "upper" and level == 0:
                    continue
                if zone.facades and side not in zone.facades:
                    continue
                finish = config.facade_zone_finishes[zone.finish]
            if finish is not None and finish != el.properties.finish_right_id:
                el = el.model_copy(
                    update={
                        "properties": el.properties.model_copy(
                            update={"finish_right_id": finish, "finish_right_color": None}
                        )
                    }
                )
        out.append(el)
    return out


def _roof_edge(
    composition: Composition, model: BuildingModel, config: LayoutConfig
) -> list[Element] | None:
    edge = composition.roof_edge
    if edge is None:
        return None
    fascia = config.fascia_finish(edge.fascia) if edge.fascia is not None else None
    out: list[Element] = []
    changed = False
    for el in model.elements:
        if isinstance(el, Roof) and el.properties.roof_type == RoofType.FLAT:
            pts = to_absolute(el.properties.outline, el.position, el.rotation)
            grown = ShapelyPolygon(pts).buffer(edge.overhang_m, join_style="mitre")
            coords = list(grown.exterior.coords)[:-1]
            if not grown.exterior.is_ccw:
                coords.reverse()
            ox, oy = min(x for x, _ in coords), min(y for _, y in coords)
            outline = [Vec2(x=round(x - ox, 3), y=round(y - oy, 3)) for x, y in coords]
            depth = config.fascia_depth
            el = el.model_copy(
                update={
                    "position": el.position.model_copy(
                        update={
                            "x": round(ox, 3),
                            "y": round(oy, 3),
                            "z": round(el.position.z - el.dimensions.thickness + depth, 3),
                        }
                    ),
                    "dimensions": el.dimensions.model_copy(
                        update={"thickness": depth, "overhang": edge.overhang_m}
                    ),
                    "properties": el.properties.model_copy(
                        update={
                            "outline": outline,
                            "parapet_height": 0.0,
                            "fascia_material_id": fascia,
                        }
                    ),
                }
            )
            changed = True
        out.append(el)
    return out if changed else None


def compose_existing(
    model: BuildingModel,
    composition: Composition,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    front: Compass = "south",
    frame: FrameFinish | None = None,
    materials: Iterable[str] | None,
    id_namespace: uuid.UUID,
) -> Composed:
    composition = in_model_frame(composition, front)
    spec = _spec(composition, len(model.levels), frame)
    result = Composed(model)

    massed = apply_massing(
        model, spec, profile, config, materials=materials, id_namespace=id_namespace
    )
    result.model = massed.model
    result.notes += massed.notes
    result.warnings += massed.warnings

    projected = apply_projections(
        result.model, spec, profile, config, materials=materials, id_namespace=id_namespace
    )
    result.model = projected.model
    result.notes += projected.notes
    result.warnings += projected.warnings

    if any(f.skin is not None for f in composition.faces):
        candidate = result.model.model_copy(update={"elements": _skins(spec, result.model, config)})
        why = _accept(candidate, result.model, profile, materials)
        if why is None:
            result.model = candidate
            result.notes.append("Facade skins as the picture shows.")
        else:
            result.warnings.append(
                _warn("/design/composition/faces", f"The skins were left out: {why}")
            )

    treated = apply_treatments(
        result.model, spec, profile, config, materials=materials, id_namespace=id_namespace
    )
    result.model = treated.model
    result.notes += treated.notes
    result.warnings += treated.warnings

    edged = _roof_edge(composition, result.model, config)
    if edged is not None and composition.roof_edge is not None:
        candidate = result.model.model_copy(update={"elements": edged})
        why = _accept(candidate, result.model, profile, materials)
        if why is None:
            result.model = candidate
            result.notes.append(
                f"Flat roof overhanging {composition.roof_edge.overhang_m:g} m with a fascia band."
            )
        else:
            result.warnings.append(
                _warn("/design/composition/roof_edge", f"The roof edge was left as built: {why}")
            )

    roofed = apply_roofs(result.model, spec, profile, config, materials=materials)
    result.model = roofed.model
    result.notes += roofed.notes
    result.warnings += roofed.warnings

    detailed = apply_details(result.model, spec, profile, config, materials=materials)
    result.model = detailed.model
    result.notes += detailed.notes
    result.warnings += detailed.warnings
    return result
