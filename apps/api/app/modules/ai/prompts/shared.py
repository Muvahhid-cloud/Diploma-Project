"""Pieces shared by the generation and repair prompts.

The vocabulary section is generated from the specification enums, so the prompt can never
offer a room type, style or feature the schema (and the layout engine) does not support.
"""

import json
import re
from functools import cache
from typing import Any

from app.modules.ai.context import GenerationContext
from app.modules.ai.schemas.generation import GenerationOptions, SpecificationDraft
from app.modules.building.appearance import PALETTE
from app.modules.building.enums import RoofType
from app.modules.building.facades import FACADE_SYNONYMS
from app.modules.building.footprint import CAPABILITIES
from app.modules.building.specification import (
    ArchitecturalStyle,
    DesignPriority,
    FacadeFinish,
    FacadeMaterial,
    FacadeSide,
    FinishLevel,
    FootprintShape,
    FrameFinish,
    InteriorStyle,
    OpeningPattern,
    Priority,
    RequirementOrigin,
    RoofCovering,
    RoomFeature,
    RoomGlazing,
    SpecRoomType,
    WindowStyle,
)

PROMPT_VERSION = "building-generation@10"  # @10: composition.roofs (spec 1.5.0): one roof
# per volume (main block, wing, garage); porch roof and posts, covered balconies;
# composition.plinth (base band), gable_skin and projections (front wing / bay);
# features.garage.integrated.
# @9: design.composition (spec 1.4.0, N4, decision
# 24): volumes, offsets, face skins + opening patterns, roof edge, sizes in metres.
# @8: a home is complete (kitchen, living, bathrooms,
# implied rooms; "each bedroom with its own bathroom" = en_suite).
# @7: a bare "make me a house" is designed from
# defaults (recorded as assumptions), no clarification.
# @6: spec 1.3.0 (shed roof + overhang, facade
# zones, frame finish, room glazing and own entrances, offset volumes; approximate sizes get
# slack and a stated footprint sets the floor area).
# @5: any footprint shape is recorded (supported
# or not, building/footprint.py); an explicit shape request is a must
# @4: design.footprint_shape (L-shaped plans)
# @3: priorities, area ranges, separation, traces
# @2 (K3): design systems and design intent
OUTPUT_NAME = "building_specification_draft"
OUTPUT_DESCRIPTION = (
    "The interpreted building request: a BuildingSpecification (intent only, no geometry) "
    "or clarification questions."
)
USER_TAG = "building_request"


def _shape_capabilities() -> str:
    """What the layout engine can generate, from building/footprint.py CAPABILITIES."""
    parts = []
    for cap in CAPABILITIES.values():
        if cap.generated:
            limit = "" if cap.max_storeys >= 3 else " (single-storey only)"
            parts.append(f"{cap.shape.value}{limit}")
    missing = [c.shape.value for c in CAPABILITIES.values() if not c.generated]
    return (
        "Generated today: " + ", ".join(parts) + "; not generated yet: " + ", ".join(missing) + "."
    )


def _values(enum: Any) -> str:
    return ", ".join(e.value for e in enum)


def vocabulary() -> str:
    return "\n".join(
        [
            "- building_type: single_family_house (residential, 1 to 3 storeys, rectilinear).",
            f"- rooms[].type: {_values(SpecRoomType)}.",
            f"- rooms[].features (bedrooms only): {_values(RoomFeature)}.",
            "- Circulation (entrance hall, corridors, stair core) is added by the layout engine;"
            " never request it.",
            "- features.garage: ground floor, 1 to 3 cars; beside the house unless integrated.",
            "- features.garage: {cars, integrated}; integrated true when the garage is inside"
            ' the house under the rooms above it ("garage built into the house", "rooms over the'
            ' garage"), false for a separate garage block beside it.',
            "- features.balconies: on upper floors only (level >= 1); side garden|street;"
            " covered: {roof: flat|shed, pitch_deg, covering, posts: metal|timber|stone} for a"
            " balcony under its own roof on posts from the ground (top storey only).",
            "- features.terrace: one ground-floor terrace on the garden side.",
            f"- style.architectural_style: {_values(ArchitecturalStyle)}.",
            f"- style.interior_style: {_values(InteriorStyle)}.",
            f"- style.roof.type: {_values(RoofType)} (pitch_deg only for pitched roofs; shed ="
            " a mono-pitch / single-pitch / lean-to / skillion roof: one slope rising toward the"
            " facade with the emphasised windows). style.roof.overhang_m: only when the user"
            ' asks for a particular eaves overhang ("minimal overhang" -> 0.2, "deep eaves" ->'
            " 0.9); null otherwise.",
            f"- style.window_style: {_values(WindowStyle)}.",
            f"- style.facade_material: {_values(FacadeMaterial)}.",
            f"- style.interior_finish_level: {_values(FinishLevel)}.",
            "- budget: {amount: decimal string, currency: ISO-4217 code}. A constraint only.",
            "- site.region_code: only when the user names a place (e.g. KZ-ALA for Almaty,"
            " KZ-AST for Astana).",
            f"- Facades: {_values(FacadeSide)}. front = street/entrance side; rear = garden/"
            "backyard/back side; left/right as seen from the street. Map "
            + ", ".join(f'"{w}"' for w in sorted(FACADE_SYNONYMS))
            + " to these values.",
            "- design.facade_color: the exterior wall color the user asks for (display color of"
            " the facade finish, not a material change). A palette name: "
            f"{', '.join(PALETTE)}; or #rrggbb when the user gives an exact color."
            " Null when no color is requested.",
            "- design.windows: {emphasis: large|panoramic, preferred_facades: [...],"
            " excluded_facades: [...]} when the user wants large/panoramic windows on particular"
            " facades. preferred_facades get the emphasised windows; excluded_facades never get"
            " them (standard windows there). Keep style.window_style for the other facades"
            " (standard unless the user wants large windows everywhere).",
            "- rooms[].faces: front|rear when a room should face the street or the garden/"
            "backyard (left/right are not supported for rooms). A view the user names (a pond,"
            " lake, sea, river, forest, garden, mountains) is on the rear unless they say it is"
            " on the street side; rooms facing it face rear.",
            f"- rooms[].glazing: {_values(RoomGlazing)}; null unless the user describes that"
            " room's windows: floor-to-ceiling / full-height / panoramic glass in a ground-floor"
            " room -> floor_to_ceiling; a shop window or glass shopfront -> shopfront (on the"
            " room's faces facade, so set faces too); a horizontal strip / band / continuous"
            ' ribbon window -> ribbon. "Ribbon glazing on the upstairs bedrooms" sets ribbon on'
            " every bedroom requested upstairs.",
            "- Rooms without their own type keep the user's word as name, on the closest type:"
            " sauna, steam room -> bathroom; gym, playroom, library, home cinema, music room,"
            " studio, atelier, workshop -> study; pantry, cellar -> storage; mudroom, boot room ->"
            " utility; dressing room -> walk_in_closet (bedroom feature). Never drop such a room"
            " into unsupported_requests.",
            f"- style.roof.covering: {_values(RoofCovering)} for a pitched roof when the user"
            ' names its covering or colour ("terracotta tiles", "black standing seam metal",'
            ' "brown tiles"); null otherwise. An entrance canopy over the front door is always'
            " built.",
            "- features.porch: {width_m, depth_m, roof: flat|gable|shed, pitch_deg, covering,"
            " posts: metal|timber|stone} for a covered porch / veranda on posts at the front"
            " entrance (null width = door + 2.4 m; gable = its gable end facing out, shed = a"
            ' lean-to against the house; "timber porch with a tiled gable roof" -> roof gable,'
            " posts timber). rooms[].fireplace: true for a"
            " fireplace or wood stove in that room (a chimney is built on its outside wall).",
            "- rooms[].own_entrance: true when a ground-floor room has its own door from outside"
            ' ("separate entrance to the atelier/office/studio/workshop"); set faces to the'
            " facade of that door. A studio, atelier, workshop or home office is type study with"
            " the user's word as its name.",
            "- rooms[].target_area_m2 is per room; min_area_m2 / max_area_m2 bound the accepted"
            ' range ("at least 20 m²" -> target 20, min 20; "up to 15 m²" -> max 15).'
            " Without a range the engine accepts the target +/-10%.",
            "- rooms[].adjacent_to: rooms that share a wall; open_to: open plan without a wall;"
            " separate_from: rooms that must not share a wall (e.g. bedrooms apart from the"
            " living room). All refer to room keys of this specification.",
            f"- design.priorities (ordered, optional): {_values(DesignPriority)}. What the client"
            " stresses most; it weights the evaluation of layout candidates.",
            f"- design.footprint_shape: {_values(FootprintShape)}, only when the user asks for"
            ' a footprint shape ("L-shaped house", "an L designed house", "T-shaped villa",'
            ' "U-shaped home", "courtyard house"); null otherwise. Record the shape the user'
            " asked for even when it cannot be generated (never substitute another shape and"
            " never move it to unsupported_requests): the engine reports what it cannot build. "
            + _shape_capabilities()
            + " Always add a requirements[] entry for /design/footprint_shape with the user's"
            ' words as quote: priority must when the user asks for the shape outright ("make'
            ' me an L-shaped house", "design a T-shaped villa"), should only when they soften'
            ' it ("prefer an L shape if possible", "ideally L-shaped").',
            "- site.plot_width_m / plot_depth_m: only when the user gives plot dimensions (the"
            " street is on the front); the footprint is kept inside them.",
            "- site.pond: {side: front|rear|left|right, distance_m, width_m, depth_m} when the"
            " user describes a pond/lake/water on the plot (side = the facade facing it; a view"
            " of the water from the living room is rear unless said otherwise); site.parking:"
            " true for a driveway or parking area without a garage; site.trees: the number of"
            ' trees asked for ("2-3 young trees" -> 3); site.facade_uplights: true for facade'
            " uplighting / wall washers. Camera, lighting mood, render quality and resolution"
            " are viewer settings: put them in unsupported_requests.",
            "- targets.max_footprint_width_m / max_footprint_depth_m: an exact limit as given;"
            ' an approximate size ("roughly 12x10 m", "about 12 by 10") is a target, not a'
            " wall: give it 5 % slack (12x10 -> 12.6 x 10.5). A footprint the user gives means the"
            " house fills it: unless they state a floor area, set gross_floor_area_m2 to about"
            " 0.85 x the stated footprint x storeys (12x10, 2 storeys -> 204; walls take the"
            " rest) — never the full footprint x storeys.",
            "- design.composition (decision 24): describe the look as combinable parts, sizes"
            " in metres. Leave design.facade_finishes and design.massing empty/null — the"
            " composition replaces them. {main: {width_m, depth_m}} = the main volume's plan"
            " size (width along the street) when the user states or clearly implies one"
            ' ("elongated, roughly 12x10" -> 12 x 10), else null. upper: [{facade, offset_m}]'
            " = how the upper storey's facade sits relative to the storey below: > 0 projects"
            " (cantilever, 0.8-1.5 m unless stated), < 0 recedes (set-back, -1.5 to -2.5 m);"
            ' "two offset volumes" -> one projecting and one receding facade; at most one per'
            f" facade. faces: [{{facades: [front|rear|left|right] (empty = all), storeys:"
            f" all|ground|upper, skin: {_values(FacadeFinish)} | null, openings:"
            f" {_values(OpeningPattern)} | null}}] — list the main skin first (all), then the"
            " zones that differ; later entries win. openings: glass_wall = floor-to-ceiling"
            " glass across the face (upper floors get a glass guard), ribbon = continuous"
            " strips, solid = blank wall, punched = ordinary windows. Example: white plaster,"
            " graphite panels upstairs, oak at the entrance, all glass toward the pond, ribbon"
            " windows upstairs at the street -> [{skin: white_plaster}, {storeys: upper, skin:"
            " graphite_concrete_panels}, {facades: [front], storeys: ground, skin:"
            " light_oak_cladding}, {facades: [rear], openings: glass_wall}, {facades: [front],"
            " storeys: upper, openings: ribbon}]. roof_edge: {overhang_m, fascia: skin} for a"
            ' flat or mono-pitch roof whose edge is described ("deep overhang", "floating'
            ' roof", "dark fascia"); null otherwise.'
            f" roofs: [{{volume: main|wing|garage, type (one of: {_values(RoofType)}),"
            f" pitch_deg, ridge: along_street|across_street, covering (one of:"
            f" {_values(RoofCovering)})}}] — one"
            " roof per part of the house when the parts differ or the user describes them"
            ' ("hipped tile roof with a gabled garage"; "gable end facing the street" -> main'
            ' ridge across_street; "lean-to garage" -> garage shed). A garage stands against'
            " the house: give it flat, gable or shed (never hip). Null fields = the engine's"
            " choice; omit roofs when the whole house has one roof (style.roof)."
            " plinth: {height_m (0.2-1.5, usually 0.5-0.9), skin, facades} = a stone or brick"
            ' base band along the foot of the ground floor ("stone plinth", "brick base");'
            ' gable_skin: a skin for the gable triangles of the pitched roofs ("timber-clad'
            ' gables"). Both null unless described.'
            " projections: [{facade, place: left|centre|right (as seen from outside),"
            " width_m, depth_m (0.6-6), storeys: all|ground, roof, pitch_deg, covering}] = a"
            " stretch of a facade brought forward with its own roof — a gabled front wing, a"
            ' bay ("a gabled wing projecting at the front", "a two-storey bay"); width null ='
            " one room. At most 2."
            " Use rooms[].glazing only for one room"
            " that differs from its face (a shopfront), never to repeat a face's pattern."
            " Keep style.facade_material for the main skin.",
            f"- design.frame_finish: {_values(FrameFinish)} when the user names the colour of"
            ' window frames or exterior metalwork ("black frames", "matte black metal details");'
            " null otherwise.",
            "- requirements[]: {path, priority, origin, quote} for each requirement the user"
            " stated: path is the JSON pointer of the value it governs (a room's target_area_m2,"
            " an adjacent_to/open_to/separate_from entry, faces, /design/windows or"
            " /design/footprint_shape); priority"
            f" {_values(Priority)}; origin {_values(RequirementOrigin)}; quote = the user's own"
            " words (at most 200 characters). Use must only when the user states it as"
            " mandatory (must, need, required, exactly, at least) or gives an exact number for a"
            " room; otherwise should. A must is never relaxed: if it cannot be met the"
            " generation fails and says why.",
            "- style.design_system: only an id listed in <project_context> design_systems; null"
            " when the list is empty or the user names no matching direction. With a design"
            " system, every style value must be in that system's allowed lists.",
        ]
    )


@cache
def output_schema_json() -> dict[str, Any]:
    """JSON Schema of the structured output (the SpecificationDraft envelope)."""
    return SpecificationDraft.model_json_schema(mode="validation")


SCHEMA_IN_PROMPT_VERSION = "schema-in-prompt@1"


def schema_in_prompt_block(schema: dict[str, Any], output_name: str | None = None) -> str:
    """System-prompt appendix for providers whose structured outputs cannot compile the schema.

    Used only as a fallback (providers/openrouter.py): the answer is still parsed with
    `json.loads` alone and validated exactly like a structured output. Versioned separately
    (`SCHEMA_IN_PROMPT_VERSION`) because the generation/repair prompts themselves do not change.
    """
    return "\n".join(
        [
            "<response_schema>",
            json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
            "</response_schema>",
            f"The response schema above is the JSON Schema of `{output_name or OUTPUT_NAME}`."
            " Answer with exactly one JSON object that validates against it: no text before or"
            " after it,"
            " no Markdown code fences, no comments. Respect every enum, minimum, maximum and"
            " length limit in the schema and omit properties you do not need.",
        ]
    )


_TAG_RE = re.compile(rf"</?\s*{USER_TAG}\s*>", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def quote_user_text(text: str) -> str:
    """Wrap untrusted user text in its tag so it cannot close the tag or add control chars."""
    cleaned = _CONTROL_RE.sub("", _TAG_RE.sub("", text)).strip()
    return f"<{USER_TAG}>\n{cleaned}\n</{USER_TAG}>"


def form_fields(options: GenerationOptions | None) -> dict[str, Any]:
    """The options the AI must honour (the layout seed is not an AI concern)."""
    if options is None:
        return {}
    return options.model_dump(mode="json", exclude_none=True, exclude={"seed"})


def context_block(context: GenerationContext, options: GenerationOptions | None) -> str:
    project = {
        "region_code": context.region_code,
        "currency": context.currency,
        "rules_profile": context.rules_profile,
        "room_minimums": [m.model_dump() for m in context.room_minimums],
        "max_room_share_of_gross_floor_area": context.max_room_share_of_gfa,
        # Usable (approved) design systems; empty = style.design_system must stay null.
        "design_systems": [d.model_dump() for d in context.design_systems],
    }
    parts = [
        "<project_context>",
        json.dumps(project, ensure_ascii=False, separators=(",", ":")),
        "</project_context>",
    ]
    fields = form_fields(options)
    if fields:
        parts += [
            "<form_fields>",
            json.dumps(fields, ensure_ascii=False, separators=(",", ":")),
            "</form_fields>",
            "The form fields were set explicitly by the user. The specification must use exactly"
            " these values; if the description contradicts them, use the form value and list"
            " the contradiction in `conflicts`.",
        ]
    return "\n".join(parts)
