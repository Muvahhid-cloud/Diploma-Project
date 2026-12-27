# Floor-plan import — drawing → BuildingModel → 3D

Status: **I1 done; I2 done (AI reading); I2.1 done (whole sheets); I2.2 done (elevations → building); I2.3 done (appearance, completion)** (2026-11-16) — DXF, PDF, PNG/JPG plans import end to end. This file is the working plan: design, decisions,
step checklist and progress. Update the checklist as steps land; it is how a new session picks
the work up.

## 1. Goal

The user uploads a 2D floor-plan drawing; the platform recognises walls, doors, windows and rooms,
shows the result over the drawing for review, and turns it into a normal BuildingModel version
(origin `import`) that opens in 3D with the construction animation. After that it is an ordinary
project (Modify with AI, plan editing, versions, compare, exports).

## 2. Principles (how it fits CLAUDE.md)

- **Geometry comes from a deterministic recognizer, never from an AI.** Rule 2 ("AI produces
  intent, never geometry") holds: the recognizer turns line segments into walls/openings/rooms with
  fixed rules. An AI may later read *meaning* only (room names, scale text, door vs window symbol)
  — the same role it has in generation.
- **Recognition is pure** (`modules/plan_import/recognize/`): input segments + arcs + texts in
  meters → `ImportedPlan`. No I/O, no randomness, no wall-clock; domain-purity contract like
  `building`/`layout`. File parsing (DXF, images) lives in adapters next to it.
- **Never guess silently.** Anything that cannot be matched (non-orthogonal walls, open outlines,
  unknown symbols) becomes a warning with the element's position; the review shows it.
- **Rectilinear, ≤ 3 storeys** (rule 15): walls are snapped to the axes within a tolerance;
  anything beyond is refused with the reason, never bent.
- **Dimensions are not invented:** wall heights, sill heights and storey height come from the
  rules profile / `LayoutConfig` defaults (same numbers the layout engine uses), never hard-coded
  in the importer.
- The result passes the same checks as a generated model (`validate_model`, `rules.model_checks`)
  before it becomes a version; findings are shown, not hidden.

## 3. Pipeline

```
file ─► adapter ─► Drawing (segments, arcs, texts; meters)
                       │  DXF: exact vectors ($INSUNITS → m)        (I1)
                       │  PNG/PDF: vectorised + user scale          (I2)
                       ▼
             recognize (pure) ─► ImportedPlan
                 1. walls: pairs of parallel lines at a plausible wall thickness
                    → centerline + thickness; snapped to axes; collinear pieces merged
                 2. openings: gaps between collinear wall pieces; an arc whose
                    radius ≈ gap width at the gap → door (swing side), otherwise window
                 3. junctions: wall ends extended to meet (L, T, X)
                 4. rooms: polygonize the wall centerlines → closed regions;
                    a text inside names the room → room type by keyword
                 5. outline: the outer boundary → exterior walls, floor slab, roof
                 6. warnings: dangling walls, unclosed rooms, gaps of odd width, …
                       ▼
             build (pure) ─► BuildingModel (levels, walls, rooms, doors, windows,
                              slab, flat roof; ids uuid5 of semantic keys)
                       ▼
             validate_model + rules.model_checks ─► preview (review) ─► confirm → version
```

## 4. Data contracts (to be implemented)

- `Drawing`: `segments: [(x0,y0,x1,y1)]`, `arcs: [(cx,cy,r,a0,a1)]`, `texts: [(x,y,text)]`,
  all in meters, plan coordinates (x east, y north).
- `ImportedPlan`: `walls[{key, start, end, thickness, exterior}]`,
  `openings[{key, wall_key, offset, width, kind: door|window, swing?}]`,
  `rooms[{key, polygon, name, room_type}]`, `warnings[{code, message, at}]`, `scale_m_per_unit`.

### 4.1 Implemented (I1a)

- Code: `apps/api/app/modules/plan_import/domain/` — `drawing.py` (`Drawing`, `Segment`, `Arc`,
  `Text`, optional `hint` per line: wall/window/door/other, from CAD layer names in the adapter),
  `recognize.py` (`recognize(drawing, RecognizeConfig) -> ImportedPlan` with `RecognizedWall`,
  `RecognizedOpening` (offset from the wall start to the near jamb, width, kind, `hinge`
  start/end, `double`), `RecognizedRoom` (CCW centerline polygon, name, `RoomType`, `labeled`),
  `PlanWarning` (code, message, position)). In the domain-purity import-linter contract.
- Conventions recognised: walls = two parallel face lines 0.05–0.6 m apart with no line between;
  window = gap with glazing lines (3 lines across the wall, or lines hinted "window"); door = gap
  with an arc centred at a jamb, radius ≈ width (or two arcs ≈ width/2: double door); an empty
  gap = door + warning `OPENING_WITHOUT_SYMBOL`. Two short caps (jambs) never pair into a wall.
- Known limit: a window drawn as only the two face lines (no middle line, no hint) is read as
  wall — the DXF adapter's layer hints cover CAD files that do this.
- Room words: English + Russian (`_ROOM_WORDS`); unknown/unlabeled → `RoomType.HALL` + warning
  (`ROOM_UNLABELED` / `ROOM_TYPE_UNKNOWN`). Warning codes so far: LINE_NOT_ORTHOGONAL,
  GAP_TOO_SMALL, WINDOW_OUTSIDE_WALL, NO_WALLS, NO_ROOMS, OPENING_WITHOUT_SYMBOL, NO_ENTRANCE.
- Tests: `apps/api/tests/plan_import/` (`drawings.py` = synthetic CAD-style house used by every
  later step; `test_recognize.py`).
### 4.2 Implemented (I1b)

- `domain/build.py`: `build_model(plan, BuildOptions(id_namespace, name, storey_height), config)`
  → BuildingModel (`metadata.source = "import"`, `engine_version = IMPORTER_VERSION
  "plan-import@1"`, element origin `user`, ids uuid5(namespace, semantic key)). One level;
  rooms as polygons (zone via `room_zone`, floor finish via `layout.build.FLOORS` + generic
  finishes); walls with `bounds` (+ exterior `supports` the roof); exterior walls re-oriented
  counter-clockwise (outside on the right) and their openings' offsets/hinges flipped with them;
  doors (entrance on exterior walls, garage when ≥ 2.2 m wide, interior otherwise; hinge
  start/end → swing left/right, two half arcs → double; `connects` the rooms at the door);
  windows with the STANDARD window preset (sill/height); ground slab = outline buffered by half
  the exterior thickness (mitre, CCW); flat roof with parapet over it.
- Schema: `ModelMetadata.source` gained `"import"` (additive; stored models unchanged, no schema
  version bump); `pnpm schema` regenerated; docs/building-model.md updated.
- Tests `tests/plan_import/test_build.py`: the imported sample passes `validate_model` with no
  errors; the rules profile reports its real glazing shortfall (RULE_GLAZING_RATIO ×2) — findings
  are shown in the review, never hidden; CCW exterior walls; deterministic.
### 4.3 Implemented (I1c)

- `adapters/dxf.py`: `read_dxf(bytes, unit=None) -> DxfReadResult(drawing, unit,
  meters_per_unit, origin, notes)`; raises `DxfReadError` (code `IMPORT_FILE_UNREADABLE`).
  `ezdxf.recover.read` (ASCII + binary, repairs minor damage); `$INSUNITS` (in/ft/mm/cm/m),
  unitless → mm when the drawing spans > 200 units (noted); INSERT blocks and polylines exploded
  (block entities on layer "0" take the reference's layer, depth ≤ 4); `layer_hint()` maps
  English/Russian layer names to wall/window/door/other; plan moved to the origin; ≤ 200k entities.
- Dependency added: `ezdxf>=1.3` (installed 1.4.5, pulls fonttools + pyparsing); ADR-017 in
  docs/architecture.md.
- Tests `tests/plan_import/test_dxf.py` (19 plan-import tests in total pass): mm far from origin,
  unitless, metres + override, door blocks, two-line windows on a window layer ("Окна"), layer
  hints, non-DXF and empty files.
### 4.4 Implemented (I1d)

- `plan_import/{schemas,service,router}.py`, router registered in `app/main.py`:
  - `POST /api/v1/projects/{project_id}/imports/preview` — multipart `file` (+ optional form
    fields `unit` mm|cm|m|in|ft, `storey_height_m` 2.4–4.0, `name`) → `ImportPreviewOut`
    {file_name, unit, notes, counts{walls,doors,windows,rooms}, warnings[{code,message,at}],
    model|null, issues (validate_model + rules check_model), can_import}. Nothing stored.
  - `POST /api/v1/projects/{project_id}/imports` — same fields → 201 `VersionOut`
    (source `import`, label `Imported · <file name>`, model name = `name` or the file stem;
    ids namespaced by the project id). Recognised again from the file (a client model is never
    trusted); refused with `IMPORT_MODEL_INVALID` when nothing was recognised or the model has
    errors (rules findings are warnings and do not block).
  - Errors: `IMPORT_FORMAT_UNSUPPORTED` 415 (`.dwg` → "save as DXF" message; other types →
    "only DXF for now"), `IMPORT_FILE_TOO_LARGE` 413 (20 MB, read at most limit+1 bytes),
    `IMPORT_FILE_UNREADABLE` 422, `IMPORT_MODEL_INVALID` 422; non-owners 404.
- Dependency: `python-multipart` (FastAPI form/file parsing). CPU work runs in
  `asyncio.to_thread`.
- Tests: `tests/test_plan_import_api.py` (5) + `tests/plan_import/*` (19); the DXF writer for
  tests is `tests/plan_import/drawings.py::to_dxf`.
### 4.5 Implemented (I1e)

- Web: `features/plan-import/{api.ts, components/PlanImportPanel.tsx}`; the third design mode
  "From a drawing" (`DesignMode "drawing"`) in `ProjectEditor` — on an empty project and in the
  New design drawer. Panel: drop zone (.dxf), unit (from the file / mm / cm / m / in / ft),
  floor-to-floor height (2.4–4.0), optional name; the preview is requested on file choice
  ("Read again with these settings" after changing options); shows counts, the recognised plan
  drawn by the plan engine (`parseBuildingModel` → `buildPlanDrawing` → `renderPlanSvg`; texts are
  XML-escaped — room names come from the file), notes, recognition warnings, model errors and
  rules findings; "Import as a new version" is disabled while there are errors.
- After import: `onImported` queues a pending reveal with `build: true` → the editor opens the
  version and plays the full construction (like a generation); the banner says "Imported vN".
- `lib/api/client.ts` sends `FormData` bodies as multipart; `importPreviewSchema` in
  `lib/api/schemas.ts` mirrors `ImportPreviewOut`.
- Tests: `PlanImportPanel.test.tsx` (4). Verified end to end in a browser with
  `data/fixtures/plan-import/sample-house.dxf` (generated from `tests/plan_import/drawings.py`
  with `to_dxf`): preview → import → construction → finished house.

## 6.1 Findings and changes (2026-11-15, after the first user test)

- The user's DXF (`Downloads/LztsRV…dxf`, 684 KB) is **not a CAD drawing**: R12, 608 POLYLINEs
  on layer "0", no units, 625 x 400 units = pixel outlines produced by an online JPG→DXF
  converter from a marketing floor plan (the matching JPG is in Downloads; also a PDF
  `small-modern-family-home-floor-plans.pdf`). Real need: image/PDF plans (I2).
- The user's plan image (`user-plan.jpg`, 650 x 411): upper floor of a house — rooms labelled
  with their sizes ("BEDROOM 1 3.6M X 3.2M", "MASTER'S BEDROOM 5.7M X 4.5M", "FAMILY 6.0M X 4.0M",
  "BALCONY 5.7M X 2.4M"), furniture and fixtures drawn, a stair, door arcs. Fixed rules alone are
  weak on such drawings; the user wants the AI to read the drawing ("let the AI take care of it").
- UI: after choosing a file the drop zone becomes a file card (icon, truncated name, size,
  "Remove the file"); accepts .dxf/.pdf/.png/.jpg/.jpeg/.webp (the server still refuses non-DXF
  until I2 lands); landing page has "Import a floor plan" under the prompt → creates a project
  "Imported plan" → `/projects/{id}?start=drawing` (ProjectEditor `startWithDrawing`).
- **Decided 2026-11-15 (user, roadmap decision 21): AI reads, code builds** — an AI vision "plan reading" for images/PDFs. Proposed design:
  the model returns a structured `PlanReading` (rooms: name, type, the dimensions written on the
  drawing, an approximate box as fractions of the image; doors between rooms/outside; windows per
  room side; storey) — never wall coordinates; a deterministic *fitter* turns it into exact
  geometry (written sizes are the true sizes, rooms snapped onto a shared grid so walls line up,
  gaps closed), then the existing builder, validation and the review. This needs an explicit,
  recorded exception to rule 2 (AI-read approximate positions as hints), like decision 16.
  PDF pages need a renderer (`pypdfium2`, new dependency). One AI call with an image per import.

## 6.2 Implemented (I2, AI reading — roadmap decision 21)

- `domain/reading.py` `PlanReading` (rooms: ref, name, room_type, written_size, width_m/depth_m
  as written, box in image fractions; doors a–b/outside; windows room+side; notes;
  is_floor_plan). `domain/fit.py` `fit_reading(reading, aspect)` → CAD-style `Drawing` + room
  types + notes: scale = median of written sizes (axis swap by box aspect; no sizes → estimated
  and noted); box edges clustered in image space (`snap` 0.045 of the image — AI boxes are a few
  percent off), scaled, 5 cm grid; enclosed rectangular unread spaces become "Unlabeled space"
  rooms; balconies/terraces skipped with a note; doors on the shared wall (widths from
  LayoutConfig), windows on the named side's exterior wall, ≥ 0.35 m from junctions;
  `apply_room_types` restores the AI's types after recognition.
- Recognizer additions (also benefit DXF): a gap with another collinear wall of different
  thickness in it is no opening (`_occupied`); collinear walls stretched into each other are
  trimmed (`_trim_collinear`, thicker wins, ties by position); zero-length walls dropped;
  `empty_gaps_are_doors=False` for fitted drawings; "family" → living. Builder: slab/roof outline
  = rooms ∪ wall footprints (every wall on the slab, under the roof); slab area from the outline.
- AI: `AIImage` + `AIMessage.images` (OpenRouter data URL, Anthropic base64 block),
  `AITask.READ_FLOOR_PLAN`, `ai/prompts/plan_reading.py` (`PLAN_READING_PROMPT_VERSION =
  "plan-reading@1"`, room-type vocabulary from the enum), `ai/plan_reading.py` (`read_plan`, one
  repair call, `PlanReadingError`). Mock provider refuses image reading.
- `adapters/image.py`: Pillow (PNG/JPG/WebP) and pypdfium2 (PDF page 1) → PNG ≤ 1800 px.
- Service/API: `.pdf/.png/.jpg/.jpeg/.webp` accepted; preview runs the AI (timeout, errors
  AI_UNAVAILABLE 503, AI_TIMEOUT 504, IMPORT_READING_INVALID 422, IMPORT_NOT_A_PLAN 422) and
  returns `source: "ai_reading"`, `reading`, `ai_model`; import requires the `reading` form
  field back (validated + fitted again, no second AI call).
- Web: file card with Remove, accepts DXF/PDF/PNG/JPG, "Read by AI" badge, the uploaded image
  shown above the recognised plan, AI status text; the landing page has "Import a floor plan".
- Verified with the user's real JPG and the real model (OpenRouter Claude): 11 rooms, 19 walls,
  7 doors, 8 windows, no model errors; imported and built in 3D. The AI's answer is a regression
  fixture: `tests/plan_import/fixtures/ai-reading-upper-floor.json` (`test_fit.py`).
- Angled rooms: `fit_reading(..., parts={ref: [Box, ...]})` gives a room further boxes; no wall stands between boxes of
  one room, and its name is written once. The AI's `PlanReading` is unchanged; only our own plan recognizer
  (docs/recognizer.md) fills it. Its reading
  also carries `more_boxes`, `openings`, `seen` and `width_m` on `SheetPlan`, and walls closer than 0.6 m stay two walls
  (`service.OWN_WALLS`).
- Openings where they are drawn: `fit_reading(..., spots={(room, room|"outside"|side): [(x, y, width)]})`; without it an
  opening stands in the middle of its wall (AI readings give no positions). A window is as wide as drawn, up to what the
  recognizer accepts as an opening.
- Fixed 2026-12-25: the arc of a door near a wall's end made the open stretch beside it a 2-3 m wide door. An arc now
  belongs to a gap only when it is as wide as the gap (or two leaves of half its width).
- Furniture seen on a plan: `domain/things.py` (room types, storeys, placing); not wired into the import service yet.

## 6.3 Implemented (I2.1, whole-sheet reading)

User request (2026-11-15): a real upload is often a whole working-drawing sheet — elevations,
several floor plans, a section, details, hand sketches, notes, sometimes a plan of another
building — not one clean floor plan. The AI now reads the whole sheet first.

- Two passes, one preview: `ai/prompts/sheet_reading.py` (`SHEET_READING_PROMPT_VERSION =
  "sheet-reading@1"`, `AITask.READ_DRAWING_SHEET`) → `SheetReading` (`plan_import/domain/sheet.py`):
  every view (V1…: kind floor_plan/elevation/section/site_plan/roof_plan/foundation_plan/detail/
  sketch/schedule/notes/other, title, approximate box as image fractions, one-line summary,
  storey of floor plans, `main_building`) and `BuildingFacts` (storeys, written floor-to-floor /
  ceiling heights, roof type and written pitch, garage, facade/roof material callouts, other
  written facts). Then every main-building floor plan (≤ 3, lowest storey first) is cropped with a
  3 % margin (`adapters/image.py crop_plan_image`, enlarged to ≥ 1400 px) and read with the plan
  prompt (`plan-reading@3`: the crop's title is named, neighbouring drawings at the edges are
  ignored) — in parallel. A single plan covering ≥ 60 % of the sheet is read from the whole image
  (the I2 behaviour). A plan that cannot be validated is left out with a note; if none can, the
  reading is refused as before. Timeout: twice `AI_TIMEOUT_SECONDS` (two rounds of calls).
- `ImportReading` = sheet + plan readings (+ their crop boxes) + notes; returned with the preview
  and sent back with the import (re-validated, no second AI call). The fitter uses the crop's
  pixel aspect (`crop_aspect`), so preview and import fit identically.
- Plan choice: form field `plan` (view ref) on preview and import; default = lowest storey with
  rooms. Choosing another plan re-previews with the reading (no AI call).
- Facts → build options (`sheet_choices`, pure): the user's storey height wins; else a written
  floor-to-floor height, else a written ceiling height + `floor_slab_thickness`, only inside
  2.4–4.0 m (otherwise reported, never clamped). Roof type/pitch from the elevations: the builder
  makes the pitched roof (overhang and default pitch from `LayoutConfig`) only over a rectangular
  outline (`pitched_roof_fits`); otherwise flat, and the review says so. Each use is listed in
  `sheet.applied`; one storey is built and the review says when the sheet shows more.
- No floor plan on the sheet → preview with `model: null`, warning `NO_FLOOR_PLAN` naming what
  the sheet does show. Not an architectural drawing → `IMPORT_NOT_A_PLAN`.
- Preview DTO: `sheet` (`SheetOut`: summary "2 floor plans, 2 elevations, …", views with
  `readable`, building facts, `plan_view`, `applied`). Web: `SheetOverview` — the upload with every
  view outlined (the built plan highlighted), the list of drawings, "Read from the sheet" facts,
  "Build this" radios when several plans were read.
- Fitter/recognizer fixes found on the user's sheet (also benefit I2): a room-sized rectangular
  recess of the outline closed by rooms on three sides (≥ `min_room`, ≤ 8 m²) becomes an
  "Unlabeled space" like an enclosed hole (an AI box that ended short); slivers keep the old
  behaviour. The recognizer no longer drops short wall stubs beside a door as "jambs": two short
  lines are jambs only when they lie at least as far apart as they are long.
- Verified with the user's sheet (626 × 390 px, real model via OpenRouter, ~37 s): 7 views found
  (2 elevations, the house plan, a foundation section, a stair detail, an unrelated flat flagged
  as another building, a hand note); facts: 2 storeys, hip roof 40°, garage; the plan imports
  with 10 rooms and no model errors (flat roof, since its outline is not rectangular — said so).
  Its dimension texts (2.50 / 2.60 across a ~10 m house) are not used as a scale. Regression
  fixture: `tests/plan_import/fixtures/ai-reading-composite-sheet.json` (`test_fit.py`).
- Second user test (2026-11-16, another real answer for the same sheet): two doors facing each
  other across a 1.6 m corridor — a jamb cap paired with the opposite wall face into a 0.49 m
  false wall holding the entrance (all rooms unreachable, model error). The recognizer now never
  makes a wall from lines that overlap by less than they lie apart (a wall is longer than thick).
  Doors that do not fit a short shared wall with the 0.35 m margin get a second try at
  `min_door_margin` 0.12 m. Empty strips ≤ `max_sliver` 0.6 m between facing rooms are closed by
  stretching a room (misread box edge). `plan-reading@3` asks the model to check that every room
  is reachable and look again for a missed opening (listed only if drawn). Fixture:
  `ai-reading-composite-sheet-2.json`.
- Not yet: several storeys from one sheet (I4: register the plans on each other, stairs, floor
  slabs), dimension chains as a scale source (only when they agree with the room boxes), pitched
  roofs over L/T outlines from an import.

## 6.4 Implemented (I2.2, the building of the elevations)

User request (2026-11-16): the 3D result must look like the house on the sheet — the import
built one flat-roofed storey of the floor plan although the elevations show a two-storey house
with a hipped roof and a single-storey garage. "Let the AI inspect the whole photo, then create
it." **Decision 22 (user, 2026-11-16), extends the recorded exception of decision 21:** on
elevations the AI may also report approximate positions as fractions of the drawn building width
(each window/door/garage door with its storey, the garage's span) and which plan side is the
front — never coordinates; deterministic code places everything and the model checks decide.

- Reading (`sheet-reading@2`): `SheetReading.elevations[]` (`ElevationReading`: view, facade
  front/rear/left/right, storeys, every opening with storey + span u0..u1, garage span and
  storeys) and `BuildingFacts.plan_front_side`. Small sheets are enlarged (≥ 1400 px) before the
  sheet pass.
- `domain/elevations.py build_hints` (pure): front side → compass (`domain/frame.py`); storeys
  (max of elevations/facts; only when the chosen plan is the ground floor); garage side and width
  ratio from the front elevation (only when the plan has no garage room); window spans per
  compass facade.
- Fitter: `GarageHint` → a garage room beside the house on that side, flush with the front, width
  = ratio × house width (one-car minimum, two-car maximum from `LayoutConfig`), depth
  `garage_min_depth` (or the house side's length), garage door (`garage_door_width_per_car`) on
  its front wall; noted.
- `domain/complete.py complete_building` (pure; the builder runs with `with_roof=False` first):
  upper storeys on the house outline (rooms minus the garage) with exterior walls, one open room
  per storey named "Floor n (rooms not on the sheet)", a floor slab (outer faces) with an opening
  over the stair; a straight flight in the plan's staircase room (`layout.planner.design_stair`,
  rules-profile limits; omitted with a note when the room is too small); upper windows from the
  elevation spans mapped onto the facade (facades without an elevation: stacked above the
  ground-floor windows, noted); roofs over what each storey leaves uncovered — pitched: one per
  rectangle of the outline (`rectangles`, largest first), walls split where rectangles meet so
  each roof bears on its own walls (outline = supports' outer bounds + overhang, as
  `roof.overhang` checks); flat: one per outline; furniture in rectangular ground rooms
  (`layout.furnish.furnish_rooms`, same templates as generated houses). Pitched roofs now work
  over any rectilinear outline (not only rectangles).
- Service: the completed model is validated; on any model error (or an exception) the plan alone
  is built as before and the review says why — completion never blocks an import.
- Verified with the user's sheet (plan reading = real AI answer, elevation readings written by
  hand from the sheet, fixture `sheet-2-with-elevations.json`): 2 storeys, 4 hip roofs incl. a
  garage roof, garage + garage door on the right, upper windows on the front and right facades,
  22 furniture items, no model errors; seen in the 3D viewer's front view.
- Not yet: rooms of upper floors (needs their plan: I4), dormers/balconies/porches from
  elevations, roof pitch measured on elevations (only written pitches are used), a stair when the
  stair room is too small for one straight flight (needs landings/turns).

## 6.5 Implemented (I2.3, looks like the renders; unfinished drawings completed)

User test (2026-11-16): a single-storey Russian brick house — two renders and a plan with written
room areas and overall dimensions 15 210 x 12 110 mm. The import was valid but white, grey-roofed,
with several small roofs and estimated sizes; earlier uploads failed with errors. User request:
the same design and colours as the picture; the AI must fill what a drawing leaves unfinished.

- Errors fixed: (1) OpenRouter returned "Schema is too complex." **inside an HTTP 200 body**; the
  schema-in-prompt fallback only looked at 400s → "AI generation is temporarily unavailable"
  (`_schema_too_complex` now checks the body too; regression test). (2) The sheet pass with the
  richer schema takes ~230 s: per-request `StructuredRequest.timeout_s` (both providers),
  `AI_DRAWING_TIMEOUT_SECONDS` (default 300) for drawing reads, overall wait = that x (2 rounds +
  repairs); the web dev proxy timeout is 900 s (`next.config.ts`).
- Reading (`sheet-reading@3`, `plan-reading@4`): view kind `render` (perspective pictures/photos;
  may also give facade readings); `BuildingFacts.facade_material/facade_color/roof_color/
  window_frame_color` (hex as seen, lower-cased); plan `overall_width_m/overall_depth_m` (written
  outer dimensions) and room `area_m2` (written areas).
- Scale: both overall dimensions written → each axis scaled to its own (AI box proportions are a
  few percent off; the written sizes are true); one → that; else room sizes and areas (median);
  else the estimate (noted).
- Appearance (`domain/elevations.py appearance`, pure): facade material → `LayoutConfig` core and
  finish; colour → `finish_right_color` on every exterior wall and the model's `design.facade_color`
  (`EffectiveColor`, source user — the K3 appearance check requires them equal); roof colour →
  the closest pitched-roof covering (`roof`, `roof_brown`, `roof_terracotta`); frame colour → the
  closest frame material. New library materials: `roof_brown`, `roof_terracotta`,
  `window_frame_brown` (existing CC0 roof texture with a tint; no new assets). Every textured
  material now records its measured albedo `average`; the viewer applies a display colour as
  target / average per linear channel (`colorOverAverage`), so a red brick texture reads as the
  yellow brick asked for. A map too strongly coloured for that (orange cedar has almost no blue: sage
  green came out lime) has a hue-free copy, `paint_albedo`, used only under a display colour (before: the colour was multiplied into the red texture → orange-red).
- One roof: a single-storey outline filling ≥ 85 % of its outer rectangle gets one pitched roof
  over the rectangle; the recesses under it become covered-terrace ground slabs
  (`slab:terrace:n`, never overlapping the ground slab); posts are not modelled yet (noted).
- Completing unfinished drawings (`fit._complete_openings`, each addition noted): an entrance into
  a hall/corridor/entrance/living room when no door leads outside (not for plans with a stair:
  they may be upper floors); a door from every unreachable room to a reachable neighbour
  (circulation rooms first); a window in every habitable room without one; windows shrink beside
  a door before they are given up. A recess in front of an entrance/hall/corridor with an outside
  door — or one the reading marks as terrace/balcony — is a porch and stays outdoors.
- Verified live (real model, the user's picture): brick `#e3a552`, roof `#3a1f1e` → roof_brown,
  frames → window_frame_brown, 11 rooms with their written areas, 15.21 x 12.11 m; no model errors,
  no rules findings; one hip roof, porch and terraces, 20 furniture items; seen in the viewer.
  Fixture `ai-reading-brick-house.json` (`test_brick_house.py`).
- Not yet: plinth/corner accent bricks, gables and dormers on a hip roof, porch steps and
  railings, chimneys, posts under the roof; room shapes are the AI's boxes snapped together, so
  built areas differ from the written ones by up to ~30 % for some rooms (fitting rooms to their
  written areas is the next step).

## 6.6 Implemented (I2.4, a house from pictures alone)

User test (2026-11-16): a render of a two-storey red-brick house, and an elevation sheet (two
elevations + axonometry, overall sizes 8 580 / 14 770 mm written), neither with a floor plan —
both were refused with NO_FLOOR_PLAN. User request: create the house from the photo anyway.

- Reading (`sheet-reading@4`): when the sheet has no floor plan of the main building the AI also
  gives `architectural_style`, `estimated_width_m` / `estimated_depth_m` (front / side facade,
  written elevation dimensions first, else estimated from door/storey/window sizes) and
  `estimated_bedrooms`. Optional fields: older readings stay valid.
- `plan_import/domain/from_picture.py` (pure): the facts become a `BuildingSpecification` —
  intent only, rule 2 unchanged — storeys, roof (via `sheet_choices`), facade material and
  colour, garage, rectangular footprint, gross area = width x depth x storeys (minus a garage),
  a typical program (living, kitchen next to dining, WC/storage, bedrooms upstairs, a study and
  a second bathroom when the house is spacious). Every estimate is an `Assumption` and listed in
  `sheet.applied`. The deterministic layout engine (`generate_layout`, seed `PICTURE_SEED`, no
  type set — like the golden reference) designs the plan; tried with the estimated footprint
  limits, then area only, then the program alone (the review says when it had to loosen). Roof
  covering and frames are then set from the colours (`apply_look`). Same checks as every import.
- Sheets with no picture of the building at all are still refused (NO_FLOOR_PLAN).
- Tests: `test_from_picture.py` (both user pictures as scripted readings; import = preview).
- Not yet: the engine designs its own windows and porch; the elevations' openings, gables, porch
  and terrace volumes are not reproduced, and the footprint follows the engine's grid (the
  elevation-sheet house: 10.4 x 12.9 m for 8.6 x 14.8 m).

## 6.7 Implemented (I2.5, the massing of the elevations)

User test (2026-11-16): the elevation sheet (facades 7-1 and И-А, 8 580 / 14 770 mm, axonometry)
imported as a plain two-storey box; the user wants it as drawn — the one-storey covered terrace
with its own hip roof and posts, the windows where they are drawn — "I am going to publish this
so architects use it".

- Reading (`sheet-reading@6`): per elevation `width_m` (written overall width), `parts` (volumes
  along it: span, storeys, `enclosed` / `covered_terrace`; a volume in front of the block is listed
  with its own span) and `canopies`; every elevation labelled, consistently.
- `plan_import/domain/massing.py` (pure): front/rear elevation → widths, side elevation → depths;
  the tallest enclosed volume is the main block, lower volumes at its ends become terraces/wings.
  Unlabelled elevations: the first is the front, the next its right side (said so). Consistency:
  a lower volume in front of the block on the front elevation must sit at the front end of the
  side elevation, else the side elevation was read mirrored and is turned (said so).
- The layout engine designs the main block (its centreline size + 0.3 m slack, then looser; the
  engine's grid gives about ±3 %); `plan_import/domain/dress.py` then adds, scaled to the block
  actually built: covered terraces (terrace floor, square posts — the new `column` element,
  BuildingModel 1.4.0 — and a hip roof on them, overhanging the posts like a roof its walls),
  the drawn windows/doors per storey (engine windows on that facade give way; partitions and
  other openings are kept clear; wide drawn doors become glazed sliding doors, never from wet
  rooms; a habitable room left dark keeps its engine window, said so) and canopies over drawn
  entrance doors. A dressing that fails `validate_model` falls back to the plain block (said so).
- Verified live (real model, the user's sheet): front labelled, the terrace read in front and on
  the side; 2 storeys, 8.4 x 3.4 m terrace on 6 posts with its own roof, 6 drawn openings, no
  errors, no rules findings; seen in the viewer. Fixture `ai-reading-elevations-terrace.json`
  (`test_massing.py`).
- Knowledge: `core@2` (a new pack version, `supersedes: core@1`, knowledge.md rule 7) binds
  `class.column` and adds `class.chimney`; `core.v1` is unchanged on disk (owner's decision,
  2026-11-16).
- Superseded by §6.8 and §6.9: everything on this list but the cross-hip is now built.

## 6.8 Implemented (I2.6, the drawn size exactly)

The layout engine plans on its own grid (±3 % on the user's sheet). `plan_import/domain/stretch.py`
(pure) stretches the designed block to the written size: a piecewise-linear map per axis whose
knots are the wall lines — every wall moves rigidly with its thickness band, only the space
between walls stretches, everything outside the outer walls is translated (overhangs, canopies)
— so thicknesses, overhangs, doors, windows, stairs and furniture keep their sizes; rooms, slabs
and stair wells are re-outlined and their areas recomputed on the 1 mm grid; wall directions are
snapped to quarter turns (stored rotations carry 1e-6 noise). Tried on both axes, then on each
one; kept only if it adds no model error and no rules finding (rules are never relaxed to match a
drawing); corrections over 12 % are not a grid effect and are refused. On the user's sheet: the
depth is exactly 11.37 m; the width stays 8.85 m because 8.58 m would make Bedroom 4 2.66 m wide
(< 2.7 m) — the review says so.

## 6.9 Implemented (I2.7, wings, railings, strip windows, chimneys)

User request (2026-11-16): do all of the remaining items — "make it a real thing, I am going to
publish it".

- Reading (`sheet-reading@7`): parts carry `use` (enclosed wings) and `railing` (terraces);
  `tall_window` openings (one strip through two storeys); `chimneys` (spans per elevation).
  Verified live: the AI reports the terrace railing, the chimney and the И-А strip window itself.
- Enclosed one-storey wings beside a taller block (`dress.wing`): three outer walls (T-joined to
  the block's wall on its centreline), a floor slab, a room of the drawn use, a gable roof whose
  ridge runs away from the house (a hip would dip into the side walls at the house end), meeting
  the house wall (`roof.overhang` abutting rule, building-model §4.1). The block's wall behind
  the wing is inside now: its windows go, its doors lead into the wing (a front door there moves
  to the wing's outer wall), a canopy there is removed; a door is added if none connects. Taller
  lower wings are noted, not built.
- Covered terraces stand on posts only on their open sides (no row along the house); with
  `railing` they get a glass railing along the posts, open 1.2 m at the front.
- Tall strip windows: one window per storey, aligned, same width; the ground part from a 0.3 m
  sill to its wall head, the upper part from the profile's guard sill (`RULE_WINDOW_GUARD`, never
  relaxed).
- Chimneys (`chimney`, 1.4.0): from the ground up to 0.6 m above the main ridge; the position
  from both elevations, else just inside the facade it is seen on; masonry in the facade colour.
- Daylight: rooms the profile wants daylight for get the profile's glazing ratio — windows
  widened, then added on free outside walls, then a door into a wing glazed (sliding).
- Openings: a drawn opening whose centre falls on a partition moves to the nearest free stretch
  (at most its own width away) instead of being dropped; every wall meeting a wall (partitions,
  wing walls) is kept clear.
- Robustness: the dressing runs step by step (terraces/wings, openings, railings, canopies,
  daylight, chimneys); a step that would add a model error is left out and the review names it
  and why.
- Tests: `test_massing.py` (the real reading: railing, chimney, tall window, no posts along the
  house, the depth fitted; an enclosed dining wing with its room, gable roof and door — no
  errors, no findings), `test_stretch.py`, catalog supersession tests.
- Not yet: the main roof's cross-hip / projecting two-storey bay (the layout engine generates
  two-storey blocks only as rectangles — a projecting bay is the next step), multi-storey lower
  wings, a lean-to roof type (the drawing's terrace roof is a hip, as built), facade trims and
  plinth colours.

## 7. Next steps (I2 and later)

- I2 raster plans: PNG/JPG/PDF → vectorise (OpenCV: binarise, wall mask by thickness via
  morphology, contours/Hough → axis segments), scale calibration (user draws a reference line and
  types its length; or reads a dimension text), the drawing as an overlay in the review, then the
  same recognizer/builder. AI (vision) only for labels/scale text (rule 2).
- Improvements for I1: multi-storey (one drawing per level, I4), stairs, furniture by room type
  (reuse `layout/furnish.py`), pitched roof choice, editing the recognition in the review before
  import (now: import, then fix with the plan editor), more DXF conventions (hatched walls, wall
  polylines with thickness, double-line windows without a middle line and no layer).
- Earlier note (I1e plan): "From a drawing" option where a design starts (New design drawer / projects
  page): file drop zone (.dxf), unit + storey height options, preview call → show counts, notes,
  warnings, issues and the model in the existing viewer/plan; "Import as new version" → POST
  imports → open the project/version with the construction animation (reveal `play("build")`
  like a generation). Zod schema for `ImportPreviewOut` in `apps/web/src/lib/api/schemas.ts`
  (hand-written like the modification DTOs, or generate). Keep the design tokens/kit (CLAUDE.md
  UI rules). A sample DXF for manual tests: write one from `tests/plan_import/drawings.py`.
- Earlier note (I1d plan): `POST /api/v1/projects/{project_id}/imports/preview` (multipart `file`,
  optional `unit`, `storey_height_m`) → recognition + model + validate_model/rules findings,
  nothing stored; `POST …/imports` (same file + options + `name`) → recognise again server-side
  (never trust a client model) and save a version `source: import` (check how
  `versions`/`generation.pipeline` save versions and what `source` values the DB allows — may
  need a migration). Size limit (e.g. 20 MB), only .dxf for now (.dwg → clear message: export
  as DXF). Errors in the standard envelope.
- Earlier note (I1c plan): needs a new dependency — `ezdxf` (MIT): ask/record in
  docs/architecture.md before adding. Map layer names to hints (WALL/A-WALL → wall,
  WINDOW/GLAZ → window, DOOR → door, FURN/DIM/TEXT-only layers → other), $INSUNITS → meters
  (mm default for unitless CAD plans when coordinates are large), LINE/LWPOLYLINE/POLYLINE
  (explode), ARC, TEXT/MTEXT (plain text), INSERT blocks (explode, doors are often blocks).
  Produce a sample DXF fixture from `tests/plan_import/drawings.py` with a small script.
- Earlier note (I1b plan): modelled on
  `building/fixtures/demo_house.py` (uuid5 ids from semantic keys, rooms as polygons, walls with
  bounds relationships, openings hosted with `hosting.py` offsets, ground slab + flat roof);
  wall/sill/storey heights from the rules profile or `LayoutConfig` defaults; zones via the
  room-type → zone mapping already used by `set_room_type` (`building/operations/rooms.py`).
- API (draft): `POST /api/v1/projects/{id}/imports` (multipart file + options) → recognition
  result + preview model + findings; `POST …/imports/confirm` with the reviewed plan → version
  (`source: import`). Recognition of DXF is fast enough to run in the request; raster (I2) as a job.

## 5. Steps

| Step | Content | Status |
|---|---|---|
| I1a | Pure recognizer: segments → walls, openings, rooms, warnings; tests on synthetic plans | ☑ 2026-11-15 |
| I1b | Pure builder: ImportedPlan → BuildingModel (+ slab, flat roof); passes validate_model; tests | ☑ 2026-11-15 |
| I1c | DXF adapter (units, LINE/LWPOLYLINE/ARC/TEXT/MTEXT, blocks, layer hints) | ☑ 2026-11-15 |
| I1d | API: upload → preview → confirm (version `source: import`); tests | ☑ 2026-11-15 |
| I1e | Web: "From a drawing" in New design; review screen (plan + warnings); confirm → 3D build | ☑ 2026-11-15 |
| I2  | Image/PDF plans: AI plan reading (decision 21) → deterministic fitter → same recognizer/builder | ☑ 2026-11-15 |
| I2.1 | Whole sheets: every view (plans, elevations, sections, details) and building facts read; each plan cropped and read; facts → storey height, roof | ☑ 2026-11-15 |
| I2.2 | The building of the elevations: storeys, garage, elevation windows, roofs per rectangle, stair, furniture (decision 22) | ☑ 2026-11-16 |
| I2.3 | Looks like the renders (facade/roof/frame colours and materials), written overall sizes and areas, one roof with terraces, unfinished drawings completed | ☑ 2026-11-16 |
| I2.4 | A house from pictures alone: no floor plan → specification from the facts read → layout engine | ☑ 2026-11-16 |
| I2.5 | The massing of the elevations: main block + covered terraces on posts (`column`, 1.4.0), drawn openings, canopies | ☑ 2026-11-16 |
| I2.6 | The drawn size exactly: the designed block stretched to the written dimensions (rules kept) | ☑ 2026-11-16 |
| I2.7 | Enclosed wings, terrace railings, tall strip windows, chimneys (`chimney`, 1.4.0), daylight; `core@2` | ☑ 2026-11-16 |
| I3  | Scans/photos: perspective, noise | ☐ |
| I4  | Several floors: one drawing per level, alignment, stairs | ☐ |

## 6. Decisions and open points

- 2026-11-15: started by the user's request ("upload a 2D drawing → 3D building"); order I1 → I2
  (CAD/DXF first, then clean digital images).
- Dependencies: I1 DXF parsing — prefer `ezdxf` (MIT) over a hand-written parser (robust units,
  polylines, blocks); I2 — `opencv-python-headless` (Apache-2.0). Each added with a note here and
  in `docs/architecture.md`.
- Open: can a version with model findings be saved as a draft so the user fixes it in the plan
  editor? (Generation never saves invalid models.) Decide in I1d; default: show findings in the
  review and block confirm on errors, allow warnings.
- Open: furniture for imported rooms (reuse `layout/furnish.py` by room type?) — after I1e.


## 6.10 The render's look as a design composition (N4 step 2, 2026-12-16)

Before: a render or photo only coloured the imported house (facade, roof, frames); glass walls,
offset volumes, cladding zones and roof edges were lost, and the house came out as a plain box.
Now the sheet reading (prompt `sheet-reading@8`) also returns `building.composition` — the same
`Composition` a text prompt produces (spec 1.4.0: main volume size, upper-volume offsets, face
skins and opening patterns, roof edge), front/rear/left/right as seen from the entrance.

- Plan + render: `layout/compose.py compose_existing` applies it to the fitted, completed house —
  offsets (`massing`), skins (exterior walls' outside finish), opening patterns (`treatments`),
  the flat roof's overhang and fascia — after turning the facades to the plan's entrance side
  (`in_model_frame`, `BuildHints.front`). Each part is kept only if it adds no *new* model
  error (`validation.new_errors`: an imported plan may already have some) and no new rules
  finding; the review lists "From the render: …" and "Not built from the render: … (why)".
- Pictures only (§6.6): the composition goes into the designed spec; the layout engine builds it.
- A drawn plan that does not make a valid house (overlapping or unreachable rooms, a door in a
  wall junction — common on AI-made concept sheets with garbled text) no longer blocks the
  import when the sheet shows the house: BuildAI designs one with the rooms the plan names
  (`program_from_plan`: day rooms on the ground floor, bedrooms/bathrooms free to go upstairs,
  missing essentials added, the garage's car count from its name), the plan's overall size and
  the picture's composition (§6.6 path). The review says the drawn plan could not be built and
  why; the drawn plan's own build notes are dropped. Regression: the user's concept sheet
  (2026-12-16), `tests/plan_import/test_composition_import.py`.
- Steps 3-5 (2026-12-16): §6.11.
- Roofs per volume (2026-12-21, `sheet-reading@9`, spec 1.5.0): the reading also gives
  `composition.roofs` — the roof of every part seen (a hipped main block with a gabled garage,
  a gable end facing the street, a lean-to). Plan + render: `compose_existing` rebuilds the
  main and wing roofs (`layout/roofs.py`, docs/3d-engine.md §16.22); pictures only: the
  designed spec carries them to the engine. A roof that cannot be built is listed under "Not
  built from the render".
- Porch and balconies (2026-12-22, `sheet-reading@9`): the reading also gives the covered
  entrance porch (roof type, pitch, covering, posts) and every balcony (level, side, covered
  by its own roof on posts); pictures only: they go into the designed spec's `features`
  (balconies only on storeys that are built) and are listed in the review.
- Base band, gable cladding and projections (2026-12-22, `sheet-reading@9`): the
  composition also carries `plinth`, `gable_skin` and `projections` (a front wing or bay
  with its own roof); `compose_existing` applies them to plan + render imports
  (`details.py`, `projections.py`), pictures only: the engine builds them.


## 6.11 Self-check against the picture, assets, picture test set (N4 steps 3-5, 2026-12-16)

- **Self-check (step 4).** In the import review, *Compare with the picture (AI)*: the app renders
  the previewed house offscreen from the front-left corner (`features/plan-import/snapshot.ts`:
  the viewer's engine and materials, one frame, resources released) and posts it with the file
  and the reading to `POST …/imports/refine`. The server crops the sheet's render view and asks
  the AI (`ai/prompts/composition_check.py`, `composition-check@1`, task `check_composition`)
  to compare picture and house and answer a `CompositionCheck`: the differences in sentences and
  a corrected `Composition` — intent only, validated, one repair at most. The reading with the
  new composition goes back to the preview, which rebuilds the house deterministically through
  the same checks; the review lists what was corrected. About 1 cent per round with GPT-6 Luna.
  Tests: scripted provider (`tests/plan_import/test_composition_check.py`) and the panel flow
  with the snapshot mocked (no WebGL in tests).
- **Assets (step 3).** CC0 Poly Haven textures for the composition skins (`data/materials/ASSETS.md`):
  facade panels (graphite panels), box-profile metal relief (dark metal, new
  `cladding_metal_dark`), grey stone blocks (new `cladding_stone`), vertical cedar boards
  (`cladding_timber`); light oak keeps the tinted horizontal boards.
- **Picture test set (step 5).** `apps/api/evals/picture_batch.py` over `evals/pictures/` (a
  picture + a checklist JSON each: importable, storeys, garage, roof, overhang, floor-level glass
  per storey, skins, rooms) reads each picture with the real AI and scores the built house.
  Manual and paid (ask first), never in CI. Seeded with the user's concept sheet.

## 6.12 Shell-first from pictures (S2, decision 25, 2026-12-23)

Pictures without a floor plan are read as the house's **outside shell** (`sheet-reading@12`,
`BuildingFacts.shell`): every mass as a box in metres (front = entrance side, `x_m` along the
front from its left end, `y_m` back from the frontmost wall), its storeys and own roof, roof
bands, skins and window patterns per face, cross gables, outside chimneys and the entrance box,
with `shell_evidence` per part (seen / estimated / guessed — guessed parts are listed as
assumptions). Decision 25 lets the AI give these positions; the engine still places every wall,
opening, stair and room (`layout/shell.py`, docs/3d-engine.md §16.27) and validates the house.

- Tolerant reading: each volume, band, face, gable and chimney is validated on its own
  (`sheet.sanitize_shell`); an invalid part, or one naming a dropped volume, is left out and
  named in `shell_dropped` and the review — one bad part never fails the whole reading.
- Build: `from_picture.spec_from_shell` turns the shell into the spec's `shell` with the same
  room program, porch, balconies and look as the facts path; the import builds it first. If the
  shell cannot be built or is not valid, the facts-based design (§6.6-6.9) is used and the review
  says why.
- One known size (`ImportOptions.known_width_m`, the overall width along the street) scales the
  whole shell; the review says by how much.
- Measured on the picture test set (`apps/api/evals/pictures`, S6): the fidelity score of the
  house built from each picture, before (`@10`, rooms first) and after (shell first).

## 6.13 Render and compare (S5, 2026-12-23)

The house built from a picture's shell is drawn by the server as a six-view sheet like the
user's pictures (`plan_import/domain/views.py render_sheet`: front, rear, left, right
elevations at one scale, the aerial roof plan and a front-left perspective; flat library
colours; deterministic). `service.refine_shell_reading` sends the picture and that render with
the current shell to the AI (`shell-check@1`, `ShellCheck`: `match` 0-10, `differences`, a
corrected `shell` - intent in metres, decision 25; invalid parts left out one by one). The
corrected shell is rebuilt by the shell builder, rendered and rated again; up to 3 calls, and
the best-rated shell is kept, so a correction stays only when the rating rises. Every build
goes through the same checks as the import. The rating is the AI's judgement, not a measure;
progress is measured on the picture test set (`picture_batch.py refine`, then `replay`).

## 6.14 Openings where the picture shows them (S4, 2026-12-23)

A pictures-only read with a shell makes a second, focused call (`shell-openings@1`,
`ShellOpeningsReading`): given the picture and the shell's boxes, the AI lists every window,
glass door and the entrance as `shell.openings` entries `{volume, facade, storey, center 0-1
along the box's facade seen from outside, width_m, height_m, kind}`. Keeping it out of the
sheet read (`sheet-reading@16`) stopped the long list from crowding out garages, bands and
base courses (seen on the test set with `@15`). Invalid entries, entries on unknown boxes and
extra entrances are left out and named; if the call fails, the shell keeps its even pattern
and the review says so. The shell builder places listed openings first (`listed_windows`,
the entrance in `doors`), replacing the pattern on that facade and storey only, and still keeps
margins, clearances and guard sills (a low upper-storey window gets a glass guard); what it
cannot place is reported. If listed openings make the shell unbuildable (e.g. no stair place
left), the shell is built without them and that is reported.

## 6.15 Several readings vote (S2.1, 2026-12-23)

One reading of a picture-only sheet varies from run to run (on the test set the same picture
scored 62-94: roof type, ridge, storeys and garage read differently). Such sheets are now read
`AI_PICTURE_READS` times (default 3, in parallel; drawings with a floor plan are read once).
`plan_import/domain/consensus.vote` (pure) takes the majority of each fact — storeys, house
volumes, garage, the main roof's type and ridge, its roof bands, chimney, base course — keeps
whole the reading that agrees with the most majorities (ties: the earlier one), and sets its
main roof (type, ridge, median pitch of the agreeing readings), bands, chimneys and base course
to the majority. A failed extra reading is left out of the vote. The openings are read once, on
the agreed shell. The review lists what was agreed and by how many readings.
The refine round (§6.13) keeps the structure a vote settled: a correction that changes the
storeys, the house volumes, the garage or the main roof's type or ridge keeps the current
volumes and takes only its other corrections (bands, faces, gables, chimneys, openings, base
course). Before this rule, one comparison call removed a garage three readings agreed on
(pictures 06 and 11).

## 6.16 Shape score (S6 score version 2, 2026-12-23)

`evals/shape.py` measures how closely the built elevations match the picture. A person traces each
straight elevation of a test picture once (skyline, visible roof surfaces, openings; format in
`evals/pictures/README.md`); the model's exterior (`views.element_faces`) is drawn in the same
view, and three parts are compared:

| Part | Weight | Measure |
|---|---|---|
| Skyline | 35 % | overlap of the silhouettes; 60 % overlap or less scores 0, since unrelated houses overlap that much |
| Roof | 35 % | intersection / union of the visible roof surfaces (left out when neither shows roof) |
| Openings | 30 % | paired by position and size; missing and extra openings earn nothing |

Each view is compared at its own width because a picture has no scale, so wrong proportions cost.
A photo's perspective is not the house's fault: the model is drawn from six camera distances and
the best match counts. The front counts double. Chimneys, railings, outside stairs, colours and surface detail are
not measured here.

Checked against wrong houses (every picture against every built house, 2026-12-23): the picture's
own house comes first for 7 of 11 and second for 01 and 06. It comes fifth for 04 and seventh for
03, whose houses were built much too low for their width; a better-proportioned stranger matches
those pictures better. So a low score is a real difference, but the measure is not proof of
likeness on its own: read it with the `<name>.shape.png` comparison.

**Ceiling test of the roofs (`shell@2`, 2026-12-23).** Picture 01 (craftsman) described by hand with
low eaves, dormers and openings measured from its trace builds a house with shape 59.2 (its saved AI
reading: 37.6). That is what the builder can reach with a good description, not what the AI reads
today. `sheet-reading@17` and `shell-check@4` ask for `eaves_m` and `gables[].type`; this has not been
tried on a real AI yet. The saved readings do not have these fields, so their replay stays at 68.6
(parts 93.3, shape 43.9).

Earlier saved houses, same measure: rooms first (`@10`) 30.1, shell first with openings (`@16`, one
reading) 38.2, three voted readings 43.9, plus the AI's refine round 43.8. Shell first and voting
helped; the refine round did not move the shape.

## 6.17 Sizes measured from marks (decision 26, 2026-12-23)

The AI judged every size in metres by eye while storey heights are fixed, so houses came out with
wrong proportions (picture 03 and 04 much too low for their width). Now the AI only **marks** where
things are and code measures.

- **Marking** (`picture-marks@2`, `ai/plan_reading.mark_picture`): after the vote, each facade view of
  the sheet is cropped and marked in its own call (at most 4; titled aerial and perspective views
  are left out; a written title such as REAR VIEW decides the side). Marks are positions on a 0-1000
  grid: ground line, each box's wall edges, eaves and roof top, cross gables, openings, porch. On the
  whole sheet in one call a model ran boxes across neighbouring views. The marks replace the
  separate openings read (§6.14), which remains for pictures without a facade view.
- **Measuring** (`plan_import/domain/marks.py measure_shell`, pure; at build time, so a better rule
  helps saved readings too): known wall heights and doors (2.2 m) give each view's scale. All views
  show one roof top, so they vote on the height of the house and marks that disagree are not used.
  Widths and x come from front/rear, depths and y from left/right, gable slopes from the gable end;
  hidden edges move with their neighbours. Openings are placed as shares of their box's facade. Upper
  windows above low-lying eaves of a gabled box mean low eaves (`eaves_m`).
- **Limits.** Marks never add or remove a box. A box measured at under half or over twice the read
  size, a view that makes the house under 4 m or over 40 m, or boxes that would overlap are not used
  and the read sizes are kept; the review says what was measured. Angled views give openings only.
- **Cost:** about four small image calls per picture instead of one openings call (paid providers).

**Measured** (the saved voted readings, marks by a free small model, `gemini-3.5-flash-lite`, two
independent trials; `.tmp/pictures-marks2` with `@1` prompt, `pictures-marks3` with `@2`):

| | Overall | Parts | Shape |
|---|---|---|---|
| Sizes by eye | 68.6 | 93.3 | 43.9 |
| Marks, trial 1 | 71.2 | 92.1 | 50.3 |
| Marks, trial 2 | 71.9 | 92.3 | 51.4 |

Picture 03 rose most in shape (14.5 to about 43), then 04 (40 to about 62). The measuring rules were
adjusted on these same 11 pictures, so new pictures may gain less. Still limiting: a misread
structure (01 read as a hip, garage boxes of 03 and 04 without the storey over them), which marks
cannot correct. Not run yet: a full new reading with the current prompts on a paid model.

## 6.18 The house scan: angled walls, unseen sides, no setbacks (2026-12-23)

**Walls at an angle** (`domain/angled.py`, prompt `angled-marks@1`). When straight views leave sides
of the house unmarked, up to 2 more views are marked: a side view that turned out to be taken at
an angle, then the views titled as a corner or perspective (a single street photo is this case). The AI
marks each whole wall's two vertical edges and its openings. A wall's near edge is drawn taller than
its far edge in proportion to distance, which gives the true place of every opening. The two edges
are believed only if the wall's top and bottom lines meet at the height of a camera (0.3-6 m); else
the openings keep their number, order and storey, sized by their own rows (two rows of windows are
one storey apart, a door is about 2.1 m). A side wall is named by where it stands beside the front
or rear, not by the AI. Tried and rejected on the test pictures: the length of a wall from an angled
view (small errors of the edges change it too much), and depth scaled by the whole house's width.
Openings by eye (§6.14) are now the fallback when no wall could be marked.

**Unseen sides** (`domain/hidden.py`). A facade no view shows is designed to match the seen ones:
their usual window per storey, the front's rhythm at the rear with a garden door, fewer windows on the
sides, windows above each other, none behind a garage or under low eaves. A pattern that was read
(glazed, ribbon, blank) wins. These are habits of house design, not facts; the review says so.

**The scan in the review** (`domain/scan.py`, `SheetOut.sides` and `lines`): every side of the house as
measured, seen at an angle, read by eye, guessed or not seen, and the marks drawn over the picture.

**No setbacks** (`evals/picture_guard.py`, `tests/evals/test_picture_guard.py`): the saved readings of
all 11 houses, from the whole sheet (`pictures/readings`) and from the one corner photo
(`pictures/readings-corner`), are rebuilt in every test run; a house that loses more than 1 point
against `evals/picture_baseline.json` fails the test. A new problem picture is added to the set
before it is fixed. A new baseline (`--accept`) needs a reason in the commit.

**Measured** (free small model; openings score 0-100, mean of the traced sides):

| | Before | After |
|---|---|---|
| Whole sheet, overall score | 71.9 | 71.9 |
| Only the front marked: unseen rear (5 houses not used for tuning) | 26 | 39 |
| Only the front marked: all unseen sides | 21 | 22 |
| One corner photo: front / rear openings | 27 / 22 | 30 / 26 |

Before, for one corner photo, = evenly spaced windows; the boxes of the house still came from the
reading of the whole sheet, so a real single photo will do worse. The limit is the marked wall
edges: the small model finds almost every window but often draws a wall's outline wrong (where
it was right, house 09 went from 27 to 68). The user can put them right (§6.19).

## 6.19 Correcting the photo (2026-12-23)

"Correct the photo" in the import review opens the picture with the scanner's lines
(`PhotoEditor.tsx`): drag wall corners, roof lines, windows and doors (mouse, touch, or arrow keys on a
focused dot), add or remove walls and windows, say which part and side a wall is, and choose each part's
roof and number of floors. "Rebuild the house" sends the corrected reading to the preview endpoint:
no AI call, the server validates it like any reading. `marks-edit.ts` is pure and changes only the
marks and the volumes' roof and storeys; a move that would turn a mark inside out is refused.

- `checked` (on `WallMark` and `ViewMarks`) is set when the user moves a wall's or view's edges, never by
  the AI (it is not in the schema the AI answers). A checked wall is believed as it is; a checked
  straight view weighs 4 times in the vote on the house's height.
- After a correction every opening belongs to the wall it now lies on (`angled.regrouped`).
- Images only: a PDF has no picture in the browser to draw over.

**Measured** on five corner photos whose wall corners were put right by hand (windows as the AI found
them): front openings 37 to 46, left side 23 to 29, overall 69.2 to 70.1. House 09 lost 0.7. They
are in the guard (`pictures/readings-corrected`).

Not yet: zooming in further, lengths of walls from checked angled edges.

## 6.20 Adding and removing parts of the house (2026-12-23)

The photo editor shows the parts of the house (`shell.volumes`) from above, the street at the bottom
(`HousePlan.tsx`, rules in `parts-edit.ts`, pure). The user adds a garage, a wing or a room on top, removes
a part, drags it, drags its corners or types its width and depth. The editor is offered only when the
house is built from the pictures (no floor plan is used).

- The plan starts from the **measured** sizes (`sheet.building.shell` of the preview). The first change
  writes them into the reading and sets `marks.placed`: from then on the places and sizes are the
  user's and `measure_shell` keeps them; the marks still give openings, eaves and roof slopes.
  "Measure on the photo again" clears it. "Known house width" still scales the whole house.
- A new part takes the main house's roof type, covering and facade skins, at the first free side
  (right, left, back, front); a room on top goes over the lowest part
  (in a one-storey house over the main house, where a stair fits).
- Removing a part removes its bands, faces, gables, chimneys, openings, walls and boxes on the photo,
  and renumbers `shell_evidence`. The last part with rooms on the ground cannot be removed.
- Edges within 0.4 m join; a moved part is pushed out of the parts it runs into. A part that stands
  loose, hangs in the air or is inside another is named, and the house cannot be rebuilt until it is
  put right. A one-storey garage may go under the house (§6.21).
- If placed parts still cannot be built (no room for a stair), the server answers with the reason
  (`ImportReadingInvalidError`); it never designs another house instead.

**Checked** on all 11 test houses, both readings (22): adding each kind of part and removing each part
that can be removed builds a valid house.

## 6.21 The garage under the house, and every window counted (2026-12-23)

Found by drawing the built house next to the picture and counting windows and doors per side: on
the saved marks the scanner had them right (203 marked, 198 really there), the builder did not.

- **Garage under the house.** When the front view shows the garage door starting at least 1 m inside
  the front of the house, the garage reaches under it (`marks.under_the_house`): it takes the ends the
  marks show, one storey. If its own roof ends below the house's eaves it stands in front of the wall:
  `FORWARD` = 1.2 m, an assumption, because no single view gives that distance. Its slope is measured
  across its depth. The builder: docs/3d-engine.md §16.27, step 1a.
- **Garage door** where and as wide as marked (`ShellOpening.kind: garage_door`).
- **A gable below the eaves is the porch's roof**, not a cross gable of the house.
- **The front door is the one on the front**, also when it is up an outside stair (built on the
  ground); a door marked on another side never replaces it.
- **Blank walls stay blank** on a side seen straight on (`_blank_where_seen`). A side seen at an angle, or a
  part the user added, keeps its usual windows.
- **Shown windows are kept**: one higher than the walls (in a gable) is built as high as the wall goes,
  one slightly too wide for its place is made up to 45 % narrower. A window marked on a garage that
  stands behind the house on that side is in the house's wall.

**Measured** (11 houses, whole sheets, 40 sides): 193 of 198 windows and doors built, 29 sides with
exactly the right number. Mean score 71.9 to 72.4; house 03 +3.4, 01 +2.2. House 06 lost about 3 points: its
garage and roof are right now, but the AI also read narrow roofs along its sides that the picture
does not have, and the wrong garage box used to hide one of them. House 04 lost 0.9: its checklist says the
garage is not under the upper storey (never edited to match a result).

(Shutters and windows in a gable: §6.22; raised ground floors: §6.23.)

## 6.22 Shutters, false narrow roofs, windows in a gable (2026-12-24)

Marking prompts `picture-marks@3` and `angled-marks@2` ask two more things of each view.

- **Shutters.** `OpeningMark.shutters` per window and one `shutter_color` per view (an unreadable
  colour is left out; without any, dark). The house gets one colour, the one most views show, the
  front first. It becomes `ShellOpening.shutters` and then `Window.properties.shutter_color`
  (building-model.md). The photo editor has a "Shutters beside it" box per window.
  A model asked about shutters tends to mark the window *with* them (twice too wide), so the prompt
  says that x0 and x1 are the shutters' inner edges.
- **False narrow roofs.** The first read takes a porch or garage roof seen from its end for a roof
  band along the wall. `ViewMarks.skirt_roof` asks each facade seen straight on; a band is dropped
  where the answer is no, but only when the marks found such a roof on another facade. A free model
  answered no on house 10, which has real ones: marks that find none anywhere overrule nothing.

**Tried** with the free `gemini-3.5-flash-lite`: house 04 8 of 8 shuttered windows, none false on
houses 01, 03, 06, 08, 10 and 11; house 06 without its false side roofs scores 66.9 instead of 64.3.
The saved readings of the test set were made with the older prompts and do not have these answers.

- **Windows in a gable.** The sill of a marked window is no longer cut at 2.5 m, so one above the
  walls reaches the builder at its real height and goes into the gable triangle over its wall
  (3d-engine.md §16.27, 6c). On the saved readings: 3 windows (house 06 one, house 08 two); mean 72.4 to
  72.5, house 08 +0.9, no house more than 0.1 lower.

(Raised houses: §6.23. Garage roofs: §6.24.)

## 6.23 Raised houses with outside stairs (2026-12-24)

No new question to the AI: the marks already tell it (`marks.py _raise_of`).

- **Height.** On the straight front view, an entrance whose foot is more than 0.35 door heights above
  the ground line is up a stair. That height, in metres, is `shell.raised_m` (0.5-2.5 m). Among the 11
  test houses only 06 qualifies (0.61); the others are at 0.04-0.21, a step.
- **Everything else is measured from the floor.** The other views get the same share of their wall below
  the floor, except where their ground-floor windows show that the ground line was marked at the
  floor already.
- **Too many full storeys.** Seen from the floor, the walls of a raised house may be far lower than its
  doors say full walls would be. The top storey is then inside the roof (`storey_in_the_roof`).
- The builder: 3d-engine.md §16.27, 6d.

**Measured.** House 06: floor 1.5 m above the ground (by eye about 1.6), 11.3 m wide (18 with its walls taken as full height), window above the garage
door. Score 66.0 to 66.2; no other house changes. The shape score now leaves **outside stairs** out of
both houses, like railings: the traces leave them out (in the side views of house 06 the photo shows
them outside the traced outline). With the stairs counted the house would score 57.7.

**Roof covering.** A light grey metal roof came out as red tiles: only tiles could be chosen and light grey is
nearest to terracotta by plain colour distance. A roof read as metal now gets a standing-seam covering (new:
`roof_metal_seam_light`), and a grey roof never a red or brown tile (`elevations.py roof_covering`).

**Limits of house 06**, all in its saved reading: narrow side roofs that are not there and a depth that
includes the porches on one side view, so the main roof is too flat (27 instead of about 45 degrees).
Only a straight front view with a marked entrance is used; an angled photo does not raise a house yet.
The base is always closed (no open posts or lattice) and a stair is always straight ahead of its door.

## 6.24 Garage roofs (2026-12-24)

- **Gable to the street beside a taller house** (house 02): the ridge runs along the street and the front
  gets a cross gable (3d-engine.md §16.27, 6e). The slope used to be measured over the garage's width
  (52 degrees); over its depth it is 43.
- **A part with the wrong name** (house 08): on the rear view the AI named the tall wing "garage", which gave
  the garage roof 57 degrees. A low part whose eaves are marked as high as those of a part with a storey
  more does not give a slope on that view (`_misnamed`); now 43.

**Measured.** House 02 73.8 to 75.0, house 08 72.9 to 76.1, no other house changes; mean 72.5 to 72.9.

(The garage's width: §6.25.) The dormer on the garage of house 08 is not read.

## 6.25 The garage's width (2026-12-24)

The garage of house 02 came out 3.3 m wide with a 2.25 m door. Two causes, both checked on the pictures:

- **The house was marked out to its eaves or porch**, about 1 m past its corner, and the garage gave way. On houses
  01, 02 and 10 the garage's own mark is on the real corner. A pitched house whose edge lies past the garage's by at
  most 15 % of its width now ends at the garage (`without_eaves`), judged in one view, front or rear. A flat
  roof has no such eaves (house 03: the house's mark is the better one).
- **From behind, the house hides part of a garage.** One narrower than its marked doors plus 0.4 m of wall on each side
  counts as that wide, where that agrees with the front view (`whole_garages`).

A gable window that does not fit where it is marked, at most 0.5 m beside the peak, goes under the peak, up
to 0.3 m lower.

**Measured.** House 02: garage 4.2 m, door 3.0 m, gable window built, nothing left out; score 75.0 to 75.6. House 01
+0.6, 10 +0.2, 08 +0.1, no house lower; mean 72.9 to 73.0.

## 6.26 Rooms inside (2026-12-24)

A house from pictures now gets rooms, inside walls, doors and furniture (3d-engine.md §16.28). The picture shows
no rooms: they are designed from the program that was read or assumed, around the windows it shows, and rooms
that found no place are named in the review. The outside and the scores do not change.
