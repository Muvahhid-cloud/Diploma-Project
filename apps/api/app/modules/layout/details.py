"""Facade details of a design composition (spec 1.5.0, docs/3d-engine.md §16.24): a base band
(`composition.plinth`) along the foot of the ground storey's outside walls and the cladding of
the pitched roofs' gable ends (`composition.gable_skin`).

Both are appearance only — the walls' cores, finishes, openings and the roofs' shapes are
unchanged: a wall gets `plinth_height` + `plinth_material_id` (the web wall builder draws the
band on its outer face, slightly proud), a gable or shed roof gets `gable_material_id` (the web
roof builder clads its derived end walls with it). Each is kept only if the model stays valid
and adds no rules finding, otherwise `LAYOUT_DETAIL_SKIPPED` says why. Applied by the layout
engine and to imported houses (`compose.py`). Pure.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

from app.modules.building.elements import Element, Roof, Wall
from app.modules.building.enums import RoofType, WallKind
from app.modules.building.facades import facade_of_wall
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.rules.model_checks import check_model
from app.modules.rules.profile import BuildingRulesProfile


@dataclass
class Detailed:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


def apply_details(
    model: BuildingModel,
    spec: BuildingSpecification,
    profile: BuildingRulesProfile,
    config: LayoutConfig,
    *,
    materials: Iterable[str] | None,
) -> Detailed:
    composition = spec.design.composition
    result = Detailed(model)
    if composition is None or (composition.plinth is None and composition.gable_skin is None):
        return result
    findings = {(i.code, i.path) for i in check_model(model, profile)}
    known = error_keys(validate_model(model, material_ids=materials))

    def keep(elements: list[Element], path: str, what: str, done: str) -> None:
        nonlocal findings
        candidate = result.model.model_copy(update={"elements": elements})
        bad = new_errors(validate_model(candidate, material_ids=materials), known)
        new = [f for f in check_model(candidate, profile) if (f.code, f.path) not in findings]
        if bad or new:
            result.warnings.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_DETAIL_SKIPPED",
                    path=path,
                    message=f"{what} was not built: {(bad or new)[0].message}.",
                )
            )
            return
        result.model = candidate
        findings = {(f.code, f.path) for f in check_model(candidate, profile)}
        result.notes.append(done)

    plinth = composition.plinth
    if plinth is not None:
        ground = result.model.levels[0].id
        material = config.facade_zone_finishes[plinth.skin]
        sides = set(plinth.facades)
        count = 0
        elements: list[Element] = []
        for el in result.model.elements:
            if (
                isinstance(el, Wall)
                and el.level_id == ground
                and el.properties.wall_kind == WallKind.EXTERIOR
                and (not sides or facade_of_wall(el.properties.wall_kind, el.rotation.z) in sides)
            ):
                height = min(plinth.height_m, round(el.dimensions.height - 0.1, 3))
                el = el.model_copy(
                    update={
                        "properties": el.properties.model_copy(
                            update={"plinth_height": height, "plinth_material_id": material}
                        )
                    }
                )
                count += 1
            elements.append(el)
        if count == 0:
            result.warnings.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_DETAIL_SKIPPED",
                    path="/design/composition/plinth",
                    message="The base band was not built: no outside wall on those facades.",
                )
            )
        else:
            keep(
                elements,
                "/design/composition/plinth",
                "The base band",
                f"A {plinth.skin.value.replace('_', ' ')} base band {plinth.height_m:g} m high "
                "along the foot of the ground floor.",
            )

    skin = composition.gable_skin
    if skin is not None:
        material = config.facade_zone_finishes[skin]
        pitched = (RoofType.GABLE, RoofType.SHED)
        elements = [
            el.model_copy(
                update={
                    "properties": el.properties.model_copy(update={"gable_material_id": material})
                }
            )
            if isinstance(el, Roof) and el.properties.roof_type in pitched
            else el
            for el in result.model.elements
        ]
        if not any(isinstance(el, Roof) and el.properties.roof_type in pitched for el in elements):
            result.warnings.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_DETAIL_SKIPPED",
                    path="/design/composition/gable_skin",
                    message="The gable cladding was not built: the house has no gable or "
                    "mono-pitch roof.",
                )
            )
        else:
            keep(
                elements,
                "/design/composition/gable_skin",
                "The gable cladding",
                f"Gable ends clad in {skin.value.replace('_', ' ')}.",
            )
    return result
