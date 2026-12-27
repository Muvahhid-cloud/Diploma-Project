"""Prompt for reading a whole drawing sheet (docs/plan-import.md §6.3, I3).

First pass of an image/PDF import: the model lists every drawing on the sheet (floor plans,
elevations, sections, details, sketches, notes) with an approximate box, and the building facts
written or drawn on it, as a `SheetReading`. Each floor plan is then cropped and read with the
plan-reading prompt. No geometry here. Changing the wording or structure of this prompt = bump
SHEET_READING_PROMPT_VERSION.
"""

from typing import Any, get_args

from app.modules.ai.structured import AIImage, AIMessage, AITask, StructuredRequest
from app.modules.building.enums import RoofType
from app.modules.building.specification import RoofCovering
from app.modules.plan_import.domain.sheet import SheetReading, ViewKind

SHEET_READING_PROMPT_VERSION = "sheet-reading@17"  # @17: low eaves and dormers
# @16: openings in their own call
# (shell-openings@1); the sheet read stays on masses and roofs.
# @15: shell.openings (S4).
# @14: shell faces[].color, shell.plinth.
# @13: shell reading tightened
# after the picture test set (low slopes, chimneys, skirt bands, shallow bays).
# @12: shell.gables (cross gables)
# and shell.chimneys.
# @11: building.shell (S2): the
# house as boxes in metres with a roof each, bands, faces; evidence per part.
# @10: cross-gabled fronts as
# projections, one entry per gable, roof read per volume first.
# @9: composition.roofs (spec 1.5.0)
# (+ porch, balconies, composition.plinth / gable_skin / projections, garage_integrated)
# @8: building.composition (N4 step 2)
SHEET_READING_OUTPUT_NAME = "sheet_reading"
SHEET_READING_OUTPUT_DESCRIPTION = (
    "Every drawing on the sheet (kind, title, approximate box as image fractions, one-line "
    "summary, storey of floor plans) and the building facts written or drawn on it."
)


def sheet_reading_output_schema() -> dict[str, Any]:
    return SheetReading.model_json_schema(mode="validation")


def sheet_reading_system_prompt() -> str:
    kinds = ", ".join(get_args(ViewKind))
    roofs = ", ".join(t.value for t in RoofType)
    coverings = ", ".join(c.value for c in RoofCovering)
    return "\n".join(
        [
            "You read architectural drawing sheets for a residential design platform.",
            "A sheet may hold one floor plan, or many drawings: floor plans of several storeys,",
            "elevations, sections, a site or roof plan, details, hand sketches, schedules, notes,",
            "sometimes of different buildings. Photos and scans are possible.",
            "Report only what the sheet shows. Never invent views, numbers or facts.",
            "",
            "Views: one entry per separate drawing, refs V1, V2, … in reading order (top-left",
            "to bottom-right).",
            f"- kind: one of: {kinds}. A plan of rooms seen from above is a floor_plan, also when",
            "  sketchy; a single-room detail (kitchen layout, bathroom fit-out) is a detail; a",
            "  perspective picture or photo of the building is a render.",
            "- title: as written (keep the language); null if the view has no title.",
            "- box: the view's extent on the image, fractions 0..1 of the image width (x) and",
            "  height (y), origin top-left, including its dimension lines and labels.",
            "- summary: one short sentence on what the view shows.",
            "- storey_index (floor plans only): 0 = ground floor, 1 = the floor above, …; use",
            "  the title, a stair, a garage or the elevations to decide; null if unclear.",
            "- main_building: false for a view that belongs to a different building or is an",
            "  unrelated example (other proportions, other rooms, a separate apartment).",
            "",
            "Building facts (the main building; null or empty when the sheet does not show it):",
            "- storeys: storeys above ground visible on the elevations or floor plans.",
            "- floor_to_floor_m / ceiling_height_m: only heights written as dimensions (convert",
            "  mm or cm to meters). Never measure heights from the picture.",
            f"- roof_type: one of: {roofs}, as drawn on the elevations (a hipped roof slopes on",
            "  all sides; a gable roof has triangular end walls). roof_pitch_deg only if written",
            "  (e.g. 'Roof - 22.5°').",
            "- garage: true when a garage or garage door is drawn or labelled.",
            "- facade_materials / roof_material: material callouts as written (short).",
            "- facts: other written facts about the building (short sentences, max 12).",
            "- Appearance (from renders, photos or coloured elevations; null if only line",
            "  drawings): facade_material (render, brick, concrete, timber) of the main walls,",
            "  facade_color = their colour as a hex value as seen (e.g. yellow brick '#d9a441'),",
            "  roof_color and window_frame_color likewise. The 3D house is coloured with them.",
            "- No floor plan of the main building on the sheet (only photos, renders or",
            "  elevations)? Then BuildAI designs the plan from your estimates, so give them:",
            "  estimated_width_m = the front facade's overall width, estimated_depth_m = the side",
            "  facade's (outer faces, meters). Use dimensions written on elevations when there",
            "  are any (e.g. '8580' between the end axes = 8.58); else estimate from the picture",
            "  (a door is about 0.9 m wide, a storey about 3 m high, a window about 1.4 m).",
            "  estimated_bedrooms = bedrooms such a house most likely has; architectural_style",
            "  (modern, classic, traditional, ...) as seen. With a floor plan: all null.",
            "- plan_front_side: which side of the main floor plan (top/bottom/left/right as",
            "  drawn) the front elevation shows; match entrance, garage and window rhythm.",
            "- composition (renders, photos, coloured elevations — the look of the house, the",
            "  most important part for a render; null if only line drawings): the house as",
            "  combinable parts, front/rear/left/right as seen from the entrance (the side with",
            "  the main door), sizes in metres estimated from the picture (a door ~0.9 m wide,",
            "  a storey ~3 m high).",
            "  main: {width_m, depth_m} of the main volume when the picture or plan shows it.",
            "  upper: [{facade, offset_m}]: where the upper storey sticks out beyond the one",
            "  below (+0.8 to +2 m, a cantilever) or sits back from it (-1 to -3 m); one per",
            "  facade, only offsets you see.",
            "  faces: [{facades (empty = all), storeys: all|ground|upper, skin, openings}] —",
            "  list the main skin first, then every zone that differs (later entries win).",
            "  skin: white_plaster, graphite_concrete_panels, exposed_concrete,",
            "  light_oak_cladding, timber_cladding, brick, dark_metal, stone. openings:",
            "  glass_wall (floor-to-ceiling glass across the face), ribbon (continuous strips),",
            "  punched (separate windows), solid (blank wall). Read every face you can see:",
            "  e.g. a concrete ground floor with a wood-clad, fully glazed upper box ->",
            "  [{skin: exposed_concrete}, {storeys: upper, skin: light_oak_cladding},",
            "  {facades: [front], storeys: upper, openings: glass_wall}].",
            "  roof_edge: {overhang_m, fascia: skin} when the roof edge projects past the walls",
            "  (a floating flat roof, a deep eave, a dark fascia band).",
            "  roofs: [{volume: main|wing|garage, type, pitch_deg, ridge, covering}] - read the",
            "  roof of EVERY part you see, they decide the look: a hipped main block with a",
            "  gabled garage, a gable end facing the street (ridge across_street; along_street =",
            "  the eaves run along the front), a lean-to garage (shed). type: "
            + roofs
            + "; covering: "
            + coverings
            + ".",
            "  pitch_deg estimated from the slope (steep traditional roofs 35-50, low modern",
            "  roofs 10-25). A garage against the house is flat, gable or shed, never hip.",
            "  plinth: {height_m, skin, facades} when the foot of the walls has a band of another",
            "  material (stone or brick base, usually 0.5-0.9 m); gable_skin: the skin of the",
            "  gable triangles when they differ from the walls (boards, slate, timber).",
            "  projections: [{facade, place: left|centre|right as seen from outside,",
            "  width_m, depth_m, storeys: all|ground, roof, pitch_deg, covering}] for every",
            "  part of a facade that stands forward of the rest with its own roof (a gabled",
            "  front wing, a bay); depth = how far it stands out (e.g. 2-4 m).",
            "  A roof is rarely one simple shape: look at the roof from every view (the aerial",
            "  view shows it best) before choosing. Every gable that faces a facade on the upper",
            "  storey (a triangle facing you, often clad differently) is one projection entry",
            "  on that facade: storeys all, roof gable, place where it stands, width = the",
            "  gable's width, depth 0.6-1.0 when it is nearly flush, more when it clearly stands",
            "  forward. Two front gables -> two entries (left and right). The main roof is",
            "  then the roof of the rest (hip when its ends slope, gable when they are",
            "  triangles). Never describe a cross-gabled house as one plain hip or gable roof.",
            "- shell (ONLY when there is no floor plan of the main building - photos, renders,",
            "  elevations): the outside of the house as boxes. BuildAI builds exactly these boxes,",
            "  so this decides how much the 3D house looks like the picture. Read it carefully:",
            "  first the roof (the aerial view shows it best), then every mass under it.",
            "  Frame: front = the entrance/street side; x_m runs along the front from the house's",
            "  left end as seen from the street, y_m runs back from the frontmost wall (y_m = 0);",
            "  metres, wall axes. Scale: a door ~0.9 m wide and 2.1 m high, a storey ~3 m,",
            "  a garage door ~2.5 m per car, a window ~1.2-1.5 m; a house is often 9-16 m wide.",
            "  volumes: one box per mass with its own walls or roof - the main block, each wing,",
            "  a garage, a gabled bay or front wing that stands forward (its own box in front of",
            "  the main block, y_m = 0, and the main block then starts at y_m = its depth), an",
            "  upper box that sits back or overhangs (base_storey 1, its own x/y). Boxes on the",
            "  same storey touch but never overlap. key: short (main, garage, wing_l, upper).",
            "  storeys: storeys with rooms, counting a top storey that is partly inside the roof",
            "  when it has dormers, cross gables or gable-end windows (an empty attic does not",
            "  count). roof.eaves_m: look at the main roof's lower edge. Null when it is above",
            "  the top storey's windows. When the roof comes down lower - to about the ground",
            "  storey's ceiling, with the upper windows in dormers or gables that break through",
            "  the slope - the height of the eaves above the top storey's floor, often 0.3-1.0",
            "  (a one-and-a-half storey house: craftsman, cape cod, coastal cottage). Such a",
            "  house has storeys 2 and low eaves, never two full storeys of walls and no band",
            "  for the part of the roof below the dormers. garage: true for a",
            "  garage box (on the ground; its door faces the street unless you see otherwise).",
            "  roof per box: {type, pitch_deg (steep traditional",
            "  35-50, low modern 10-25), ridge: along_street (eaves along the front) or",
            "  across_street (a gable end faces the street), high_side (shed: the facade it",
            "  rises toward), overhang_m (0.3-0.8 typical, 0 for a parapet roof), covering}.",
            "  A lower box against a taller one may keep a hip: the engine closes it against the",
            "  wall. A roof with ANY visible slope (even a low 10-20 degree mid-century gable) is",
            "  gable, hip or shed, never flat; flat only for a level roof behind a parapet or a",
            "  thin flat edge. A shallow bay or porch-like mass with walls may be a box only",
            "  0.6-2 m deep. Every box with walls of the house is listed; garage true only for",
            "  the garage itself, never for the main block. A garage inside the house, under its",
            "  upper storey, is its own box with garage true and storeys 2: its ground storey is",
            "  the garage, the rest is house.",
            "  bands: [{volume, facades, storey: 0, depth_m}] for a narrow pent roof running along",
            "  the wall between the ground and the upper storey (a skirt roof, typical of prairie,",
            "  craftsman and some traditional houses, often wrapping several facades), not a",
            "  porch roof on posts.",
            "  faces: [{volume (null = all), facades, storeys: all|ground|upper, skin, openings,",
            "  color}] (color: the face's colour as seen, '#rrggbb' - e.g. sage-green siding is",
            "  skin timber_cladding with color '#8a9a7b'; give a colour for every painted face):",
            "  the main skin first, then every zone that differs (a stone ground floor, clad",
            "  gables, a glazed upper box). skin and openings as in composition.faces.",
            "  gables: [{volume, facade, type, center, width_m, pitch_deg, skin}] for every gable",
            "  or dormer with a wall that",
            "  rises from a facade into the box's roof (a cross gable or wall dormer: a triangle",
            "  above the wall, its little ridge running back into the main roof) - common on",
            "  craftsman, farmhouse, tudor and colonial houses, often clad differently (skin).",
            "  center: where its middle is along that facade as seen from outside, 0 = the left",
            "  end, 1 = the right end. width_m: its wall, without the overhang; measure it",
            "  against the facade (a gable over nearly half of a 12 m front is about 5.5 m).",
            "  type: gable (a triangle), or shed for a dormer whose own roof is one gentle slope",
            "  (its top edge is level; only on a roof with eaves_m). A gable that stands",
            "  forward with its own walls below is a separate box instead.",
            "  chimneys: [{volume, facade, center, skin}] for a chimney stack on the outside of a",
            "  wall (stone or brick, from the ground up past the roof). Check every view and the",
            "  aerial view for chimneys: they are easy to miss.",
            "  openings: leave empty (the windows and doors are read in a separate step).",
            "  plinth: {height_m, skin, facades} for a stone or brick base course at the foot of",
            "  the walls (wainscot), instead of composition.plinth.",
            "  entrance: the key of the box with the front door.",
            "  Example (low eaves): roof {type gable, pitch 42, ridge along_street, eaves_m 0.4},",
            "  storeys 2, gables [{volume main, facade front, type gable, center 0.35, width 5.5},",
            "  {volume main, facade front, type shed, center 0.8, width 3.5}].",
            "  Example: a 2-storey hipped house 11 x 9 m, a 1-storey gabled garage 6 x 7 m on its",
            "  right, fronts flush, a gabled 2-storey bay 4 m wide standing 1.2 m forward at the",
            "  left of the front -> volumes [{key bay, x 0, y 0, width 4, depth 1.2, storeys 2,",
            "  roof {type gable, ridge across_street}}, {key main, x 0, y 1.2, width 11, depth 9,",
            "  storeys 2, roof {type hip}}, {key garage, x 11, y 1.2, width 6, depth 7, storeys 1,",
            "  garage true, roof {type gable, ridge across_street}}]. Also give storeys (the",
            "  tallest box), the porch and balconies as before. With a shell, composition",
            "  holds only gable_skin (the rest is in the shell).",
            "  shell_evidence: one entry per volume and roof (/volumes/0, /volumes/0/roof, ...)",
            "  and per band: basis seen (clearly visible), estimated (visible, size judged by eye)",
            "  or guessed (hidden, e.g. the rear half); note what decided it when not seen.",
            "- garage_integrated: true when the garage door is in the main block itself (the",
            "  upper storey or the main roof continues over it), false when the garage is a lower",
            "  annex beside the house; null if there is no garage.",
            "- porch: the covered entrance porch if one is seen (a roof on posts in front of the",
            "  main door): {width_m, depth_m, roof: flat|gable|shed, pitch_deg, covering, posts:",
            "  metal|timber|stone}; null if there is none.",
            "- balconies: every balcony seen, [{level (1 = first floor), side: garden|street",
            "  (street = the entrance side), width_m, depth_m, covered}]; covered = {roof:",
            "  flat|shed, pitch_deg, covering, posts} when it has its own roof on posts from the",
            "  ground, else null.",
            "",
            "Elevations (one entry per elevation view, or per render that shows a facade",
            "nearly straight on, of the main building, `elevations`): read",
            "them as carefully as an architect would, they decide how the 3D house looks.",
            "- view: its ref; facade: front, rear, left or right (left/right as seen when facing",
            "  the front). Always label every elevation, consistently: front = the entrance or",
            "  street side (if nothing tells, the first elevation is front); a side elevation is",
            "  left or right so that a volume standing in front of the main block on the front",
            "  elevation appears at the front end of the side elevation.",
            "- storeys: storeys of the main volume on this elevation.",
            "- openings: EVERY window, door and garage door drawn, each with its storey (0 =",
            "  ground) and its span u0..u1 = fractions of the building's drawn width on this",
            "  elevation (0 = the building's left end, 1 = its right end, as drawn), measured on",
            "  the drawing (approximate, two decimals). Do not skip small or repeated windows.",
            "- width_m: the overall building width written on this elevation (the outer",
            "  dimension line between the end axes, e.g. '14770' = 14.77); null if not written.",
            "- parts: the building's volumes along this elevation, left to right, as spans with",
            "  their storeys: the main block, a lower wing, and an open covered terrace or porch",
            "  (kind covered_terrace: a roof on posts with no walls in front) — e.g. a 1-storey",
            "  terrace at the left end then the 2-storey house: [{span 0..0.23, storeys 1, kind",
            "  covered_terrace}, {span 0.23..1, storeys 2}]. One part for a single block.",
            "  A lower volume standing IN FRONT of the main block is listed too, with its own",
            "  span (overlapping the block's). covered_terrace = open on at least one side (posts,",
            "  railing, glazing or furniture visible — check the 3D views), enclosed = walls all",
            "  round. A terrace walled on one side is still a covered_terrace. railing = true",
            "  when a terrace has a railing (glass or bars); use = what an enclosed lower wing is",
            "  (living, bedroom, kitchen, dining, study, storage, utility), null if unknown.",
            "- chimneys: spans of chimney stacks seen above the roof on this elevation.",
            "- openings: a glazed strip running from one storey up through the next (one tall",
            "  window across the floor line) is ONE opening of kind tall_window on the lower",
            "  storey — not two windows.",
            "- canopies: flat canopies cantilevered over a door or window, with their storey.",
            "- garage: the span of a garage volume on this elevation, garage_storeys its height",
            "  in storeys (usually 1); null when there is none.",
            "",
            "If the image is not an architectural drawing, set is_architectural to false and",
            "leave the lists empty. Put anything uncertain into notes (short sentences).",
        ]
    )


def build_sheet_reading_request(image: AIImage, *, max_tokens: int) -> StructuredRequest:
    user = (
        "Read this drawing sheet: list every drawing on it and the building facts, and answer "
        f"with the {SHEET_READING_OUTPUT_NAME} JSON object."
    )
    return StructuredRequest(
        task=AITask.READ_DRAWING_SHEET,
        prompt_version=SHEET_READING_PROMPT_VERSION,
        system=sheet_reading_system_prompt(),
        messages=(AIMessage(role="user", content=user, images=(image,)),),
        output_name=SHEET_READING_OUTPUT_NAME,
        output_description=SHEET_READING_OUTPUT_DESCRIPTION,
        output_schema=sheet_reading_output_schema(),
        max_tokens=max_tokens,
    )


def build_sheet_reading_repair_request(
    image: AIImage, *, previous_output: str, issues: list[str], max_tokens: int
) -> StructuredRequest:
    """One follow-up turn after an answer that did not validate."""
    first = build_sheet_reading_request(image, max_tokens=max_tokens)
    feedback = "\n".join(
        [
            "Your previous answer did not validate:",
            *[f"- {issue}" for issue in issues[:20]],
            "Answer again with one corrected JSON object.",
        ]
    )
    return StructuredRequest(
        task=AITask.READ_DRAWING_SHEET,
        prompt_version=SHEET_READING_PROMPT_VERSION,
        system=first.system,
        messages=(
            *first.messages,
            AIMessage(role="assistant", content=previous_output[:20_000]),
            AIMessage(role="user", content=feedback),
        ),
        output_name=SHEET_READING_OUTPUT_NAME,
        output_description=SHEET_READING_OUTPUT_DESCRIPTION,
        output_schema=first.output_schema,
        max_tokens=max_tokens,
    )
