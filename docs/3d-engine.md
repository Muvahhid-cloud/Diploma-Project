# 3D Engine

Status: **Implemented for Phase 2 (v0.4)**; rendering V1 (§21), furniture and site V2 (§22), architectural design quality V3 (§16.13, §23) · Last updated: 2026-11-01

The "3D engine" is four parts with hard boundaries:

| Part | Location | Input → Output | Status |
|---|---|---|---|
| **Layout engine** | Python `modules/layout` | Spec + RulesProfile + seed → BuildingModel | ☑ Phase 2 (§16) |
| **MEP generator** | Python `modules/mep` | Architectural model → model + MEP elements | Phase 6 |
| **Geometry engine** | TS `apps/web/src/engine` | BuildingModel + EngineConfig → `SceneGraph` (render descriptors) | ☑ Phase 1 |
| **Viewer** | TS `apps/web/src/viewer` (R3F) + `features/editor` | SceneGraph + view state → interactive scene | ☑ Phase 1 |

Positions of everything are decided by the model (the layout engine for generated versions; the hand-authored demo fixture otherwise). Generated models go through the unchanged Phase 1 geometry engine and viewer. The browser only **tessellates** what the model states. There is no hidden render-only representation: every mesh is built from, and points back to, one BuildingModel element.

### Determinism contract

> **Same BuildingModel + same EngineConfig ⇒ identical geometry** (same descriptors, same order, same buffers, same material keys).

- Builders never call `Math.random`/`Date.now` or read mutable globals. Textures, lights and post-processing are applied by the viewer after building and never feed back into geometry.
- Elements are built in **id order**, independent of document order (tested by building a reversed document).
- Walls joins are resolved in id order; polygon orientation is normalized before triangulation.
- `EngineConfig.version` (`engine@2` since V1 visual quality, §21) is part of every geometry cache key; bump it when builder output changes.
- Verified by Vitest: a hash over every descriptor key, material list, matrix and position/normal/uv buffer must be equal across builds (`engine/scene/build-scene.test.ts`).

---

## 1. Coordinate system

| Property | BuildingModel (backend & data) | Three.js world (viewer) |
|---|---|---|
| Handedness | Right-handed | Right-handed |
| Up axis | **+Z** | **+Y** |
| Plan axes | +X = east, +Y = north | +X = east, **−Z** = north |
| Origin | Wall-centerline corner at south-west of the ground floor; Z = 0 at ground-floor finished floor level (FFL) | Same physical point |
| Angles | Radians, counter-clockwise positive seen from above | Radians |

Element `position` is an element-local anchor defined per type ([building-model.md](building-model.md) §3.3). Absolute elevation = `level.elevation + position.z`.

## 2. Architectural units

| Quantity | Unit | Precision (enforced by Pydantic on validation) |
|---|---|---|
| Length | meter | 1 mm |
| Area | m² | 0.01 m² |
| Angle | radian | 1e-6 |

Comparisons use `EPS = 1e-4 m` (Python `primitives.EPS`, TS `engine/model/types.EPS`). The UI formats meters (`12 m`, `0.3 m`), never other units.

## 3. Model ↔ Three.js conversion (the single boundary)

`apps/web/src/engine/math/coords.ts` is the only code that knows both axis conventions:

```ts
export const MODEL_ROOT_ROTATION = [-Math.PI / 2, 0, 0]; // model +Z -> world +Y
export function modelToWorld(p) { return new Vector3(p.x, p.z, -p.y); }
export function worldToModel(v) { return { x: v.x, y: -v.z, z: v.y }; }
```

- `viewer/ModelRoot.tsx` renders **all** building meshes inside `<group rotation={MODEL_ROOT_ROTATION}>`. Descriptor matrices and geometry are in model space.
- World-space things (camera poses, sun, ground, grid, section plane) are computed in model space and converted with `modelToWorld` — camera presets (`engine/scene/camera-presets.ts`), sun direction (`viewer/SceneEnvironment.tsx`), section height (`viewer/SectionPlane.tsx`).
- A unit test asserts `modelToWorld` equals the transform of a group rotated by `MODEL_ROOT_ROTATION`.

## 4. Wall generation (`engine/builders/wall.ts`, `wall-layout.ts`)

Model: axis from `position` along `rotation.z`, `length`, `thickness`, `height`, `alignment`.

```
wall-local frame: u along the axis (0..length), v across (+v = left face = +normal), z up
alignment: center -> v in [-t/2, t/2], left -> [0, t], right -> [-t, 0]
```

1. **Joins** (`computeWallJoins`, pure, per level, id-ordered):
   - *T-junction* (this end lies inside another wall's axis) → trim by half that wall's thickness.
   - *L-corner* (ends meet) → **pinwheel**: the arriving wall ("end") extends by half the other's thickness, the leaving wall ("start") trims by the same amount — corners close with no overlapping volume and no coplanar faces. Both-start/both-end corners: smaller id extends.
   - Collinear continuation → unchanged.
2. **Panel decomposition** (`wallPanels`, no CSG): the face `[u0, u1] × [0, height]` minus hosted openings = full-height panels between openings + a sill panel below and a lintel panel above each opening. Openings are clamped to the wall; overlaps merge.
3. Each panel is a box; faces get materials `±u / ±z → material_id (core)`, `+v → finish_left_id`, `−v → finish_right_id`. The opening reveals therefore show the core (brick, render). A face with a display color (`finish_left_color` / `finish_right_color`, BuildingModel 1.2.0, K3) uses the material key `<finish id>@#rrggbb`: `MaterialCache` creates the library preset of that id with only its color replaced (same roughness/metalness, same material id — appearance, not a new material).
4. All panels of a wall become **one mesh** with one geometry group per material.

Exterior walls are authored counter-clockwise, so their left face is the interior and the right face the facade.

## 5. Opening generation (`engine/builders/openings.ts`)

Doors and windows are in host-wall-local coordinates: `position.x` = offset of the opening's start edge along the axis, `position.z` = sill (0 for doors). Their frame = host wall frame · `T(x, center of thickness, z)` — moving a wall moves its openings.

- The wall leaves the void; the opening fills it. Parts: `body` (frames, leaves, handles, sills) and `glass` (separate mesh: transparent, no shadow casting, rendered after opaque parts).
- **Window**: 60 mm frame profile, `mullions` vertical bars, one glass pane, an exterior sill board on exterior walls.
- **Door**: lining the full wall depth, closed leaf (single/double) with handles on the latch side, or two offset glass panels for sliding doors.
- Builders refuse non-finite or non-positive dimensions (`InvalidElementError`); the schema and API validator reject them earlier.

## 6. Room geometry (`engine/builders/floor.ts` — `buildFloor`)

A room is a **space**. Its floor finish is the boundary (wall centerlines) inset per edge by half the thickness of the wall that `bounds` it along that edge (open-plan edges are not inset), placed 4 mm above the slab. The finish uses `floor_material_id` and is also the room's pick surface. Area/perimeter shown in the UI come from the model, never from meshes.

## 7. Floor slabs (`engine/builders/slab.ts`)

Outline + holes (e.g. the stair void) extruded **downward** from the slab's top face (= FFL) via `MeshBuilder.prism` (earcut triangulation, orientation-normalized).

## 8. Roofs (`engine/builders/roof.ts`)

`z = 0` is the top of the covering at the eaves; `thickness` is vertical.

| Type | Implementation |
|---|---|
| `flat` | Outline prism + parapet boxes along each edge (inside the outline) |
| `gable` | Rectangle; ridge along `ridge_axis` at `(span/2)·tan(pitch)`; two slopes, underside, eave + verge bands; since V3 the gable ends are closed (infill triangle in the supporting wall's finishes, §23.1) |
| `hip` | Rectangle; closed-form skeleton (ridge inset by half the span from each end), four faces, underside, fascia |

The demo uses a 25° hip roof whose underside meets the wall tops at the outer face (computed in the fixture).

Shed roofs (1.4.0): one plane over the rectangle, rising from the low eaves to `high_side`
(`shedFrame` puts local +y toward it), soffit and four trim bands; the walls it implies above
the eaves line are derived like gable ends (`shedEnds`): a triangle on each side wall and a
band on the high wall, in the supporting walls' finishes.

## 9. Stairs, railings, furniture

| Element | Implementation |
|---|---|
| `stair` (`stair.ts`) | Side profile (n risers, n−1 treads, sloped soffit parallel to the pitch, waist = riser + 120 mm) extruded across the width |
| `railing` (`railing.ts`) | Posts at ≤ `post_spacing`, top rail following `rise` (sloped for stairs), balusters every 120 mm (`bars`) or a glass panel (`glass`, level only) |
| `column` (`column.ts`, 1.4.0) | A box (square) or a 16-sided prism (round) from the base up `height`; cut like a wall on the floor plan (solid poché); revealed with the roofs and canopies it carries |
| `chimney` (`chimney.ts`, 1.4.0) | A masonry box in `finish_color` up to the cap, a roof-trim cap overhanging 6 cm; solid poché on its level's plan; revealed with the roofs |
| `furniture` (`furniture/`) | Procedural placeholders per `furniture_kind` (18 kinds) sized from the element's dimensions; shower glass is a separate glass part. Since V2 (§22) the viewer draws a CC0 glTF model for kinds that have one (`assets.ts` → `data/materials/models.json`), fitted to the element's width × depth × height; the placeholder stays the pick proxy and the fallback |

## 10. Object UUID mapping & mesh ↔ model mapping

```ts
interface RenderDescriptor {
  key: string;           // `${elementId}#${part}` — unique and stable
  elementId: string;     // BuildingModel element UUID (1 element -> 1..2 descriptors)
  part: "body" | "glass";
  levelId: string | null;
  layer: Layer;
  geometry: BufferGeometry;  // element-local; shared between identical parts
  geometryKey: string;       // engine version + content hash
  materials: string[];       // material id per geometry group
  matrix: Matrix4;           // element-local -> model space
  castShadow: boolean;
}
```

`SceneGraph` (`engine/scene/build-scene.ts`) holds `descriptors`, `byElement: elementId → descriptors`, model-space `bounds`, `stats`, the `ModelIndex` (`elementsById`, `levelsById`, `hostedOpenings`, `hostOf`, `wallsBounding`, `elementsByLevel`) and the geometry cache.

Rules: meshes carry only `{ elementId, part }` in `userData`; the properties panel reads the element from the index. Clicking a window selects the window (not its wall); clicking a floor finish selects the room. Tests assert every element has ≥ 1 descriptor and every descriptor maps back to an existing element with the same layer/level.

## 11. Object selection flow

```
click on canvas (drag distance ≤ 4 px, so orbiting never selects)
  → R3F raycast; hidden and ghosted meshes have a no-op raycast
  → nearest hit → resolveElementId(object) (walks up userData)       engine/scene/selection.ts
  → useSelectionStore.select(id)                                      single source of selection
  → ElementMesh re-renders only for the old/new selected element: material variant "selected"
    (emissive tint) + a bounding-box outline (elementBounds)          viewer/ModelRoot.tsx
  → PropertiesPanel: describeElement(element, index) → sections      features/editor
    (dimensions with units, material, placement, typed properties, relationships, identity);
    relationship rows are clickable and select their target
click on empty space / Esc / × → select(null)
```

Rooms can also be selected from the room list in the left panel.

## 12. Scene regeneration strategy

- `useBuildingStore.load(json)` = validate (Zod from the generated JSON Schema) → index + integrity checks → `buildScene(index, config, previousScene)`.
- Geometry is cached by **content key** (element fields + everything that influences it: hosted openings, joins, bounding-wall insets, engine version). A rebuild adopts the previous cache, so unchanged elements reuse their `BufferGeometry` (tested: changing one sofa's material rebuilds only the sofa).
- `disposeScene(old, keep=new)` disposes only geometries the new scene no longer uses. Materials live in the shared `MaterialCache` (one instance per id × variant) and are disposed when the editor unmounts.
- React keys are descriptor keys; `ElementMesh` is memoized and receives only `(descriptor, visibility mode, selected)`, so view-state changes re-render only affected meshes. View state (camera, filters, layers, selection of still-existing ids) survives rebuilds.

## 13. Performance

Demo house (measured): 116 elements → 144 meshes, ~7k triangles; validate + index + build ≈ 22 ms in the production build, ≈ 90–120 ms in dev mode. Generated houses (Phase 2, dev mode): 280 m² family house 129 elements → 155 meshes, 13–50 ms; 360 m² three-storey villa 176 elements → 214 meshes, ~35 ms.

| Technique | Status |
|---|---|
| `frameloop="demand"` (renders only on change) + `RenderOnResize` | ☑ |
| One mesh per element part with multi-material groups (not one per face/panel) | ☑ |
| Shared geometry for identical parts (e.g. 6 dining chairs → 1 geometry) | ☑ |
| Shared materials (`MaterialCache`) | ☑ |
| Memoized meshes, granular Zustand selectors | ☑ |
| Explicit disposal of replaced geometry; meshes use `dispose={null}` | ☑ |
| PCF sun shadows (2048², radius 4), disabled while a section cut is active | ☑ |
| Optional post-processing (N8AO half-res, SMAA), contact shadows; shared textures per (file, repeat) | ☑ V1 (§21) |
| InstancedMesh / BatchedMesh, Web Worker builds, LOD, BVH raycasting | Deferred until a model needs it (budget: 3–5k elements) |

---

## 14. Viewer & editor (Phase 1)

```
features/editor/components/
  DemoEditor        loads GET /api/v1/demo/building-model → building store (public, "/")
  ProjectEditor     /projects/[id]: version selector, loads GET …/versions/{vid} → building store;
                    "New design" drawer (features/generation: SpecForm → validate → generate job
                    → progress by real job stage → opens the new version), design report drawer
                    (features/versions/ReportPanel), start view for projects without versions
  BuildingEditor    layout: left panel | viewport | properties; toolbar under the viewport
                    (≥1024 px three columns; narrower screens stack viewport first)
  LeftPanel         project summary · floors (All / Floor 1 / Floor 2) · layers · inspection · rooms
  PropertiesPanel   model-driven properties of the selection
  ViewerToolbar     camera presets, reset, perspective/orthographic, scene stats
viewer/
  BuildingViewer    <Canvas shadows="percentage" frameloop="demand">
  ModelRoot         the model->world group; ElementMesh per descriptor; selection outline
  CameraRig         drei OrbitControls (rotate / zoom / pan), perspective + orthographic cameras,
                    animated presets
  SceneEnvironment  HDRI lighting, soft-shadowed sun, contact shadows, textured ground, sky, grid (§21)
  PostEffects       optional N8AO + SMAA + tone mapping (§21)
  SectionPlane      horizontal clipping plane (renderer clipping planes)
stores/ (Zustand, one concern each)
  project-store · building-store · selection-store · viewer-store (floors, inspection,
  projection, section, camera requests) · layer-store
```

| Feature | Behaviour |
|---|---|
| Rotate / zoom / pan | Left-drag orbit, wheel zoom, right-drag pan (damped) |
| Camera presets | Exterior, Front (street/south), Rear (garden/north), Top, Floor 1, Floor 2, Interior; Reset view = exterior. Presets animate (700 ms) |
| Floor isolation | All / Floor n: levels above hidden, levels below ghosted (12 % opacity, not pickable), roof hidden; choosing a floor frames it |
| Layers | Architecture, Structure (load-bearing facades, slabs, stair), Furniture toggle independently; Plumbing, Electrical, HVAC, Fire safety, Landscaping are defined but *planned* |
| Inspection | Roof, exterior walls (with their doors/windows), furniture, section cut with height slider |
| Interior | Camera at eye height (1.6 m) in the living room with that floor isolated |
| Openings follow hosts | A door/window is hidden whenever its host wall is hidden (layer or facade toggle) |

## 15. Known limitations (Phase 1)

- Shed roofs are not implemented. (Gable-end infill exists since V3, §23.1.)
- Walls are single solids with face finishes; build-up layers (insulation, block, plaster) are not modelled or rendered yet.
- Door leaves are always drawn closed; no swing arcs. Windows have one pane behind the mullions.
- No room labels, ceilings, skirting, stair nosings or stair stringers.
- Selection is single-element; no hover highlight (cursor only), no multi-select or "select parent".
- Section cut is horizontal only, global (also clips grid/ground); no section fill (hatching).
- Walk (first-person) mode and measurement tools are not implemented (Phase 8). The plan (2D) view exists since Phase 3.6 (§19).
- Furniture is procedural placeholder geometry (Phase 1); since V2 most kinds are drawn by CC0 glTF models (§22).
- `ResizeObserver`-driven canvas sizing: in environments that throttle rendering (hidden embedded browser panes) the canvas initialises on the first interaction; normal browser tabs are unaffected.
- `THREE.Clock` deprecation warning comes from React Three Fiber internals.

## 16. Layout engine (spec → model) — ☑ Phase 2

Code: `apps/api/app/modules/layout/` (pure domain module; no I/O, clock or global randomness). Entry point:

```python
generate_layout(spec, rules_profile, *, id_namespace, seed=0, config=DEFAULT_CONFIG,
                previous_ids=None, material_ids=None) -> LayoutResult(model, warnings, notes, metrics)
# raises LayoutError(code="LAYOUT_INFEASIBLE" | "LAYOUT_INVALID", message, issues)
```

Scope v1: rectilinear plans, 1–3 storeys, one rectangular house footprint stacked on every storey, plus an attached single-storey garage (L-shaped ground floor), cantilevered balconies and ground-floor terraces. Every minimum comes from the active `BuildingRulesProfile` ([building-model.md](building-model.md) §10); construction defaults (wall/slab thicknesses, preferred door/window sizes, default room areas, search parameters) live in `LayoutConfig` (`config.py`) and are versioned with `ENGINE_VERSION` (now `layout@1.2.0`; constraint-aware generation §16.7).

### 16.1 Plan scheme

Every storey is a **double-loaded corridor**: a street-side band (south, depth `Ds`), a corridor band (1.2 m) and a garden-side band (north). The **stair core** sits in the street band at the same x on all storeys; on the ground floor it is part of the **entrance hall** (open to the corridor), with the front door in the hall. Every room spans its band from the corridor to the facade, so it is reachable and gets a window — except small service rooms, which are **tucked** against the corridor inside a larger room's column; that room wraps around them on the facade side (L-/T-shaped rooms). En-suites and walk-in closets are tucked into (or placed next to) their bedroom and opened from it.

```
 y=D  +--------+-----------+--------------------+    garden (north): living, dining, kitchen /
      |  ...   |  Living   |  Kitchen & dining  |    master bedroom (+ balcony / terrace door)
      |        +---+       |                    |
 Ds+C +--------+WC +-------+--------------------+
      |               Corridor                  |
 Ds   +-----+--+---------+--------+-------------+    street (south): hall + stair core,
      | Hall|St|  Study  |Laundry | Bedroom ... |    service rooms, other rooms
      |  ⌂  |ai|         |        |             |
 y=0  +-----+rs+---------+--------+-------------+
     x=0                                      x=W      garage annex at x<0 or x>W
```

Stair core: `lanes = storeys − 1`, one straight flight per lane (`design_stair`: risers = ⌈f2f / riser_max⌉, tread from the 2R+T comfort target, all within the rules). Flight 0 rises north and arrives at the corridor; for three storeys flight 1 rises south from the corridor in the second lane and arrives at a landing over the first flight (a switchback without a mid-landing). Upper floors get walled voids over arriving flights and slab holes cut to the inner wall faces. `Ds ≥ half exterior wall + landing_min_depth + run`.

### 16.2 Pipeline

```
1. Program     program.py   spec rooms -> RoomRequests (instances, rule minimums, zones, attached suites);
                            default target areas scaled to fill the requested area (service ±30 %)
2. Levels      planner.py   fixed levels kept; bedrooms up, public rooms down, one bathroom per
                            bedroom floor; greedy balancing of room area vs. level capacity
3. Skeletons   planner.py   footprint W x D per aspect (0.5-1.8) at the requested area, street-band
                            depth options around an even split, core position (5) x hall side (2),
                            compact hall for small floors; plot / max-footprint limits
4. Zoning      planner.py   per level and seeded variant: rooms (with tucked service rooms) assigned
                            to bands by fill ratio + zoning penalties (living to the garden, balcony
                            hosts to their facade, open-plan partners in one band), local search
                            (move / swap / one-for-two / detach a bathroom into an empty strip)
5. Subdivision planner.py   units ordered by adjacency affinity; widths by flex-weighted water filling
                            with rule minimums (width, door frontage, area) on a 5 cm grid
6. Score       planner.py   area error (explicit targets x2, quadratic), room proportions, zoning,
                            unmet adjacency/open plan, footprint aspect, wasted strips, GFA error
7. Regions     regions.py   corridor, hall, stair core (void / staircase / landing), rooms, garage,
                            balconies, terraces; open edges (hall-corridor, open plan, stair arrivals;
                            open-plan pairs across the corridor open onto it)
8. Walls       regions.py   interior walls where two regions meet (maximal runs, vertical runs split at
                            X-crossings); exterior loop per storey; garage walls end at the house face
9. Elements    build.py     doors (front, corridor doors near the core, suites from their bedroom,
                            garage, sliding balcony/garden doors), windows (glazing ratio per style,
                            upper sills >= guard height), slabs (+ stair holes, balcony, terrace),
                            stairs + railings, roofs (flat/gable/hip + flat garage roof), relationships,
                            furniture (furnish.py: per-room templates clear of door zones)
10. Validate   engine.py    model invariants incl. geometric checks (K2.5) + reachability; the best-scoring candidate that validates
                            wins (up to 6 are built)
```

Determinism: the only randomness is `random.Random(f"{seed}:{skeleton}:{variant}")`; all ties break on stable keys (never object identity or hash order — a test runs the engine under two `PYTHONHASHSEED`s). Same spec + seed + profile + config + id namespace ⇒ byte-identical model JSON. Typical runtime: 0.05–1 s for the reference specs.

### 16.3 What the engine reports

- **Deviations** (`LayoutResult.warnings`): explicit room targets off by > 15 %, gross floor area off by > 5 %, unmet `adjacent_to`/`open_to` — never hidden; shown in the version's design report.
- **Notes**: derived floor area, rooms enlarged/reduced to fill the area, empty street-side strips turned into landing space, balconies/terraces moved to another host room.
- **Infeasibility** (`LAYOUT_INFEASIBLE`): the most frequent rejection reasons of all candidates (e.g. "footprint wider than the plot allows", "rooms do not fit the garden-side band at their minimum widths", "3.1 m needs 17 risers …").

### 16.4 Tests

`tests/layout/`: 10 reference specs (`data/fixtures/specs`, incl. the 280 m² 2-storey 4-bed example, a 3-storey villa, bungalows, a narrow plot, no area given) must validate, be fully reachable, have no rules findings, deliver the program (counts, levels, suites, garage/balcony/terrace, GFA ± 3 %) and match their **golden files** (`data/fixtures/golden/*.golden.json`: footprint, rooms + areas, counts, warnings, model sha256; update deliberately with `pnpm golden`). Hypothesis generates random in-scope specs and asserts invariants, reachability, containment and reproducibility. `data/fixtures/generated-house.model.json` is rendered by the web engine tests.

### 16.6 Component types (layout@1.1.0, Phase 3.5 K2)

`generate_layout(..., type_set: TypeSet | None = None)`. The engine never reads the catalog; the generation pipeline passes an approved, rules-checked `TypeSet` (docs/knowledge.md §3.4) or `None`.

- **Design values**: `layout/types.py: config_with_types(config, type_set)` returns the effective `LayoutConfig`: each value a type defines (wall/slab/roof thickness via assemblies, door width/height, garage door width per car, window presets, service/stair windows, stair width, railing heights and post spacing) replaces the default; roles without a type keep `LayoutConfig`. Values the config holds once (door thickness, post spacing, main and garage roof thickness) must agree across types, otherwise `LAYOUT_INVALID`. The geometry code is unchanged.
- **Roles**: every generated wall, slab, roof, stair, railing, door and window has a role (`building/types.py TYPE_ROLES`); doors and windows record theirs where the engine chooses them (e.g. `door.wet_room`, `window.service`, `window.stair`).
- **Attachment**: `build.attach_types` sets `type_ref` and the type's fixed materials, and copies the used types and their assemblies into the model (sorted); rooms and furniture stay untyped. `metadata.generator` names the type pack and mapping.
- **Determinism and geometry**: with the generic types the effective config equals `LayoutConfig` (tested), so every reference spec generates the same geometry fingerprint typed and untyped (`tests/layout/test_types.py`, also under two `PYTHONHASHSEED`s). The web geometry builders are unchanged (`engine@1`); a web test asserts type metadata never changes the scene hash.
- `ENGINE_VERSION` is `layout@1.1.0` (models are BuildingModel 1.1.0). The golden files changed only in `engine_version`, the full-model hash and the new fields; every `geometry_sha256` is identical to the pre-K2 baseline.

### 16.7 Constraint-aware generation (layout@1.2.0, Phase 3.5 K2.5)

The engine prefers generating valid geometry to discovering invalid geometry afterwards. The geometric invariants of [building-model.md](building-model.md) §4.1 act at four points, each deterministic:

```
spec + effective config ─► opening_fit_issues   before the search: the fixed door sizes the building needs fit
                           (layout/constraints)  the storey's walls, else LAYOUT_INFEASIBLE with a suggestion
skeleton ────────────────► flights_fit_lanes     in the seeded search: every flight, centred between the faces of
                           (layout/constraints)  its lane walls, keeps its clearance; impossible skeletons are skipped
                                                 (in the loop, so the seeds of the other skeletons do not shift)
opening placement ───────► WallPlan.place        building/hosting.py: inside the segment, `gap` from other openings,
                                                 clear of wall-junction zones; doors taller than the walls → BuildError
built candidate ─────────► validate_model        every model invariant incl. the geometric checks; errors or
                                                 ROOM_UNREACHABLE reject the candidate; the first valid one wins
```

- **Stair cores on the facade.** A lane is `width + 2·clearance + interior wall` wide — right between interior walls, but a lane on the facade is bounded there by the thicker exterior wall. layout@1.1.0 centred the flight in such a lane regardless, so it cut 5 cm into the exterior wall and ran under the slab edge above (reference specs 05, 06, 09 — and 58 of 130 random specs that generated in a 200-spec probe). `skeletons()` now widens a facade lane by the extra half-thickness (snapped up to the grid) **and grows the footprint by the same amount**, so the rooms keep their widths; the flight is centred between the actual wall faces (`plan.lane_faces`, identical to the lane middle for interior lanes). Gross floor area grows by ≤ 2.1 % in the reference specs (reported like any other deviation when > 5 %). If the plot cannot take the extra width, the skeleton keeps its size and `flights_fit_lanes` rejects it.
- **Openings** are placed with the same interval arithmetic the validator uses (`hosting.free_intervals`, `hosting.junction_zones`), so the engine cannot choose a position the validator would reject. Junction zones are explicit (the door and window margins used to keep openings out of them implicitly — output unchanged).
- **Storey height vs door sizes.** Door heights and thicknesses are fixed (by the component type, or by the engine defaults the generic types mirror), so they are never shrunk. layout@1.1.0 failed with `LAYOUT_INVALID` ("engine bug") for storeys below 2.6 m when a 2.4 m sliding door was needed; now a required door that cannot fit is a user-fixable `LAYOUT_INFEASIBLE` (`TYPE_GEOMETRY_MISMATCH`, path `/targets/floor_to_floor_height_m`, suggestion "raise the floor-to-floor height to at least … m"), and the optional garden door is left out with a note. Fixed-size service and stair windows are skipped where they would pass the wall top.
- **Effect on output.** Only facade-core skeletons changed, so geometry changed only where layout@1.1.0 produced the stair defect: 7 of 10 reference specs keep their `geometry_sha256`; 05, 06 and 09 keep their layout on a 0.1 m (05: 0.2 m, two lanes) wider footprint. ENGINE_VERSION is `layout@1.2.0`.

### 16.8 Design systems and design intent (layout@1.3.0, Phase 3.5 K3)

`generate_layout(..., type_set, design_system: DesignSystemSnapshot | None = None)`. The generation pipeline resolves the spec's design system (approved only; docs/knowledge.md §3.5) into a snapshot plus the type set of its role mapping; the engine never reads the catalog. `building.design.effective_design(spec, system)` gives the `DesignRecord` the model carries (precedence: [building-model.md](building-model.md) §2.3).

```
rooms[].faces ─────────────► zoning wishes          front → street-side (south) band, rear → garden-side
                              (planner, penalty 3.0)  (north) band, before balcony/terrace host wishes;
                                                      unmet → ROOM_FACADE_UNMET warning
design.windows ─────────────► _windows (build.py)    per facade size class (resolve_window_preferences):
                                                      preferred facades are glazed first with the
                                                      emphasis preset (sill/height/mullions/glazing ratio
                                                      of that style or its type), excluded facades get
                                                      standard windows; placed by WallPlan.place (the
                                                      K2.5 interval arithmetic), recorded as size_class
design.facade_color ────────► _walls                 finish_right_color of every exterior wall
                                                      (house + garage); materials unchanged
design system ──────────────► types, finishes,       role-mapping types (attach_types incl. fixed
                              furniture palette      railing kind), dry/wet floor, interior/wet wall
                                                      finishes, furniture material substitution
built candidate ────────────► validate_model         + design_checks: an emphasised window on an
                                                      excluded facade (or an off-system component) is an
                                                      error → the next candidate is tried
```

- **Facade model.** Plan sides S/N/W/E of the rectangular footprint are the front/rear/left/right facades (`building/facades.py PLAN_SIDE`); the model derives the facade of any exterior wall from its outward normal, so nothing directional is stored.
- **When a preferred facade has too little wall.** Every segment of the facade is tried (widths shrink to the free interval, never below the rules' minimum window width). A preferred facade that ends with no emphasised window is reported (`WINDOW_PREFERENCE_UNSATISFIABLE` warning, requested-vs-delivered check "not met") — the emphasis is never moved to an excluded facade.
- **No-intent path unchanged.** Without intent every facade uses `style.window_style` and the old segment order; all ten reference specs keep their pre-K3 geometry fingerprints. ENGINE_VERSION is `layout@1.3.0` (BuildingModel 1.2.0).

### 16.9 Design Intelligence V1 (layout@1.4.0)

`generate_layout(..., patterns: PatternLibrary | None = None)`. The generation pipeline passes the pattern library (docs/knowledge.md §3.6); golden files and tests that pass nothing get no pattern guidance.

```
spec (1.2.0) ──► program: explicit targets carry their permissible range and MUST flag;
                 MUST pairs (adjacent / open / separate)
             ──► select_patterns (layout/patterns.py): triggers read from the spec
                 garden_focus   rooms facing rear | rear window emphasis | terrace | priority
                 narrow_site    footprint limit < 0.9 × side of a square storey | plot w < 0.8 d
                 open_plan      open_kitchen_living | open_to pairs | priority
                 compact        priority | storey area ≤ pattern threshold
                 privacy_zoning separate_from | priority
                 → PatternGuidance (band preference per room type: explicit wishes win, first
                   pattern wins; affinities/separations summed; aspect ranges intersected)
             ──► search (planner.py), scored additionally on
                 area outside the permissible range (8 × relative excess, +4 for a MUST),
                 spec pairs (adjacent 1.5, open 1.5, separate 1.2; MUST 5.0),
                 pattern band preferences, type affinities/separations (× 0.5), aspect range (1.5)
             ──► build + validate the best 6 candidates, evaluate each (building/evaluation.py)
             ──► rank: unmet MUST count, then design score, then plan score, then order
             ──► none meets every MUST? bounded repair: build up to 18 more (score order)
                 until one does; still none → LAYOUT_REQUIREMENTS_UNMET with each unmet MUST
                 (expected vs delivered) — never relaxed
```

`LayoutResult` adds `evaluation`, `patterns` (id, name, source, status, support, reasons) and `candidates` (every valid built candidate: plan score, design score, MUST met, footprint, chosen); `LayoutMetrics` adds `candidates_valid`, `repair_builds`, `design_score`. Notes name each applied pattern with its status. The generation report stores all of it (`versions/schemas.py`).

Determinism is unchanged: patterns are applied in id order, ties break on rounded scores and candidate order, never on object identity (tested under two `PYTHONHASHSEED`s). Patterns only change scores, never the skeleton list, so `sk_index` seeding is untouched.

**Quality benchmark.** `data/fixtures/benchmark/design-benchmark.v1.json` (requests with hard/soft expectations by category, tagged by the set they were added in — 12 in `v1`, 6 in `v1.1` (L), 6 in `v1.2` (L quality) — and reported per set) runs prompt → offline interpreter → spec checks → layout with patterns → checks computed from the model independently of `building/evaluation.py` (`apps/api/evals/design_benchmark.py`, `pnpm benchmark`; regression tests in `tests/evals`). Known gaps are recorded with their reason and must keep failing until fixed.

### 16.10 L-shaped footprints (layout@1.5.0, Design Intelligence V1.1)

A second footprint topology for **single-storey** houses. Code: `layout/plan.py` (Skeleton topology fields), `layout/planner.py` (`l_skeletons`, wing band), `layout/regions.py` (gallery, band rectangles along either axis), `layout/build.py` (`envelope`, wall-based facade segments, slabs, roofs), `layout/topology.py` (selection), `building/evaluation.py measure_footprint`.

**Geometry.** The L is the existing double-loaded *main bar* `[0, W] × [0, D]` plus a *wing* on the garden side at its west or east end:

```
            wing (rooms | gallery)                 y = D + wing_length
          ┌──────────┬────┐
          │  wing    │ g  │   garden (partly enclosed)
          │  rooms   │ a  │
          │ (bedroom │ l  │    ┌── inside corner (Ww, D)
          │  wing)   │ l  │    │
  y = D ──┤          │ e  ├────┴──────────────────────────┐
          │          │ r  │   garden band (day rooms)      │
          │          │ y  ├────────────────────────────────┤ corridor
          │          └────┘                                │
          ├────────────────────────────────────────────────┤
          │ hall │          street band                    │
  y = 0   └────────────────────────────────────────────────┘
          x = 0   Dw   Ww                                  x = W
```

- The wing's room band (`wing_depth`: the garden band's depth, or since layout@1.6.0 the street band's depth for garden-sized splits, §16.11) runs along y from the main corridor to the wing's end, on the wing's **outer** side; the **gallery** (corridor width C) runs on its inner, garden side and continues the main corridor (one L-shaped corridor region). The garden band of the main bar spans only `garden_x` (beside the wing). Rooms in the wing are laid out by the same band machinery as the other bands (`Strip.axis = "y"`, tucks against the gallery).
- **Parameters** (`LayoutConfig`): `l_main_aspects` (main bar W/D), `l_wing_area_shares` (share of the floor area beyond the main bar), `l_band_split_offsets`; limits `l_wing_min_length` (the wing must reach ≥ 3 m beyond the main bar), `l_min_garden_frontage` (≥ 4 m of garden facade beside the wing); scored preference `l_wing_ratio` (wing length / main width 0.4–0.9). The wing goes opposite an attached garage (layout@1.5.0; since 1.6.0 also on the garage's side, §16.11).
- **Envelope** (`build.envelope`): a counter-clockwise loop of 7 exterior walls; the outer side is split where the wing starts so each wall belongs to one volume. Rectangular plans keep their four walls, keys and order (fingerprints of reference specs 01–10 unchanged). Facade segments are computed per exterior wall (each opening has exactly one host); interior walls are derived as before between inside regions.
- **Inside corner.** The main bar's garden wall arrives at the corner and the wing's inner wall leaves it (renderer pinwheel: arriving extends, leaving trims); the partition continuing the wing's inner line inside the house stops at the exterior wall's inner face. The renderer rule (`wall-layout.ts`): exterior walls ignore interior walls at L-corners; interior walls trim there like a T.
- **Slabs and roofs.** Ground slab = union of both volumes. Flat roof: one L-shaped outline. Pitched roof: a main roof and a wing roof (each covering its own walls with the same overhang and eave height; the two overlap without valley geometry — a conceptual model).
- **Terrace** stays within the main bar's garden facade (clear of the wing).

**Selection** (`layout/topology.py`): an explicit `design.footprint_shape` (spec 1.2.0) is a user requirement — `rectangular` → rectangles only; `l_shape` MUST → L only, and if none fits, `LAYOUT_INFEASIBLE` with the reasons and whether a rectangle would fit (never a silent rectangle); `l_shape` SHOULD → both are searched and a valid L that meets every MUST is ranked first, otherwise the rectangle is kept with `LAYOUT_TOPOLOGY_FALLBACK`. Without a request, only the experimental pattern `pattern.l_shaped_garden_wing` (garden focus **and** privacy, one storey, ≥ 110 m²) adds L candidates, which then compete with rectangles on the evaluation only. A garden wish alone never brings an L. L skeletons are enumerated after the rectangular ones, so rectangular seeds never shift. When both topologies are searched, each gets an equal share of the built candidates (L: the best of each distinct footprint first).

**Reporting.** `LayoutResult.topology` / the version report's `topology`: the shape **measured on the validated model** (room corners snapped to the 1 mm grid before the union, so float noise between outlines never counts as corners) (`measure_footprint`: union of ground-floor rooms; 4 corners = rectangular, 6 corners with one inside corner = L), the requested shape and priority, the topologies searched and why, candidates per topology, and why the generated one won (design scores of the best of each). The evaluation checks a requested shape against the measured one.

### 16.11 L layout quality (layout@1.6.0, Design Intelligence V1.2)

The V1.1 L wasted space and missed garden intent: a gallery along the whole wing and a main corridor running to both facades (≈ 24 % circulation), a garden band too shallow and short for the living spaces, kitchen and dining facing each other across the corridor. V1.2 changes the L only; rectangular plans are untouched (fingerprints of reference specs 01–10 unchanged, rectangular seeds unchanged).

- **Wing end room** (`Strip.end_wrap_depth`, `StripLayout.wrap_from`): the last room of the wing takes the gallery's end. The gallery stops a door's reach (`door_reach`: door + 2 × `door_margin`) into that room, whose door sits on that stretch; the room wraps around the gallery's end (an L-shaped room). Its column is sized for the same area. Not for a tucked room, nor where the room would be too narrow (≥ door reach + `remainder_min_depth`).
- **Corridor ends** (`planner.corridor_cuts`, `plan.CorridorCut`): the main corridor's dead ends are given to rooms. *Far end* (opposite the wing): the corridor stops a door's reach into the last garden-side and street-side rooms; the room further below its target area takes the rest, so the two now share a wall. *Near end* (under the wing): the stub beyond the gallery goes to the first street-side room or the wing's first room. Never at the end with the garage door, beside the hall or a tucked room, for an end shorter than `remainder_min_depth`, between rooms the spec keeps apart, or between a bedroom/study and a living space (privacy).
- **Far-end alignment** (`planner.align_far_end`): wished neighbours that landed on opposite sides of the corridor (spec pairs by weight, then the implicit kitchen–dining / dining–living affinity) are moved to the corridor's far end, where the cut joins them — the kitchen can stay on the street side and still meet the dining room on the garden side.
- **Garden-sized splits** (`planner.garden_demands`, `_garden_split`): besides the offset splits, each main bar gets band splits whose garden band holds the rooms that belong on the garden (living spaces and rooms facing the rear or hosting the terrace, plus the dining room with a `garden_connection` priority; then also the dining room): `Dn² + (W − D)·Dn = demand`, `Dn ≤ l_garden_band_max_depth` (6 m), street band ≥ `min_band_depth`; the wing's rooms then take the street band's depth. Appended after all other L skeletons (seeds of the others unchanged).
- **Wing beside a garage**: the wing may also stand on the garage's side (the garage, y ≤ D, and the wing, y ≥ D, never meet); then the far corridor end is free for a join and the near end keeps the garage door.
- **Day rooms out of the bedroom wing**: living, dining and kitchen in the wing cost 1.6 (more than a living room on the street side, 1.5), so the wing's north end is no back door to the garden.
- **Search score (L only)**: `L_CIRCULATION_WEIGHT` (12) × circulation share (`l_circulation_area`: corridor less its cut ends, gallery up to the wrap, hall), since rooms grow when the corridor shrinks and the area terms would otherwise favour a longer corridor.
- **More L footprints evaluated when the user asks for an L** (`l_requested_builds` = 5; rectangular alternatives keep 3). A pattern-suggested L keeps the equal share — it must not win by getting more attempts.

**Evaluation** (`building/evaluation.py`): new criterion `garden_frontage` when the client asked for a garden connection (priority, or a living space facing the rear): the share of the garden facade, measured along the house's exterior walls (garage excluded), that living/dining spaces hold, naming what holds the rest; `garden` names the living spaces that miss the garden. Criteria are the same for both topologies; an L gains nothing for being an L (compactness counts its longer perimeter against it). `ROOM_FACADE_UNMET` is measured on the model's exterior walls (a mid-wing room is not on the garden facade) and names the rooms that hold that facade. `measure_footprint` (and the benchmark) snap room outlines to the 1 mm grid first: outlines are position + offset sums, and float noise (10.299999999999999 vs 10.3) left zero-width slits that made a valid L measure as "other". The evaluation's other measurements are not snapped yet: the same noise can measure walls rooms do share as 0 m (`_Facts.shared`; kitchen–dining in candidates of reference spec 01) and inflate the compactness outline (reference spec 11 reports 1.55× instead of about 1.19×, compactness 0 %). Snapping them changes the chosen candidate of reference specs 01 and 08 (shared edges) and 08 (compactness), so it is left as an open decision rather than changed silently with the L work.

**Measured** (benchmark, offline interpreter, layout@1.5.0 → 1.6.0): circulation of the four V1.1 L requests 22.7–24.2 % → 18.7–20.7 %; their soft expectations 1/4 → 3/4 (left: an explicit 30 m² living room delivered at 27.4 m², inside its ±10 % range, outside ±5 %); reference spec 11: circulation 25.5 % → 21.3 %, living and dining on the garden facade (the living room was on the street side), kitchen, dining and living sharing walls, but its SHOULD room sizes are met less well (area accuracy 0.68 → 0.55). Rectangular plans: unchanged (v1 benchmark set identical). Benchmark set `v1.2` adds six regression requests (all hard expectations hold; soft 8/10).

### 16.12 Footprint shapes and T-shaped footprints (layout@1.7.0, Design Intelligence V1.3)

Trigger: "make me a long L designed house with the yellow walls" produced a yellow **rectangle**. Two causes, both fixed: the model traced the shape as *should* (the prompt allowed *must* only for words like "must/required"), and every L main bar was too shallow for two bands at 115 m² (bars were sized only from fixed width/depth ratios), so the preference fell back silently-but-reported to a rectangle.

**Shape intent** (`building/footprint.py`) keeps four questions apart:

| | where | what |
|---|---|---|
| requested | `design.footprint_shape` (spec 1.2.0, values `rectangular`, `l_shape`, `t_shape`, `u_shape`, `courtyard`) | recorded even when it cannot be built |
| priority | the `/design/footprint_shape` requirement trace | `shape_priority(quote)`: an explicit request is MUST, softened wording ("if possible", "ideally", "… is fine too") SHOULD |
| supported | `CAPABILITIES` | generator id, storey limit, limitation text |
| feasible | the layout engine | `LAYOUT_INFEASIBLE` with reasons / `LAYOUT_TOPOLOGY_FALLBACK` |

One vocabulary (`SHAPE_WORDS`: "L-shaped", "L shape", "L designed", "an L house", "L-plan", "horseshoe", "atrium" …; never an L-shaped sofa or kitchen) serves the offline interpreter; the AI prompt (building-generation@5) lists the enum, the capabilities (generated from `CAPABILITIES`) and the priority rule, and `normalize_shape_requirement` applies `shape_priority` to any model's answer before validation (note `AI_SHAPE_PRIORITY`). A required shape without a generator (or beyond its storey limit) is a spec error `SPEC_FOOTPRINT_UNSUPPORTED` that is **not repairable** (`ai/interpreter.py USER_LIMITS`: a repair could only drop or soften it) — the generation fails with `SPEC_UNSUPPORTED` and the reason; the engine refuses it too (`LAYOUT_SHAPE_UNSUPPORTED`). A preferred unsupported shape gives a rectangle with `LAYOUT_TOPOLOGY_FALLBACK` and `topology.limitation`.

| shape | generator | storeys |
|---|---|---|
| rectangular | `rect` | 1–3 |
| L-shaped | `l` (§16.10/16.11) | 1 |
| T-shaped | `t` (below) | 1 |
| U-shaped, courtyard | none yet — refused with the reason | — |

**Depth bars** (L and T): main bars whose depth comes from the bands (2 × `min_band_depth` + C + `l_depth_steps`) and width from the area (`l_depth_bar_shares`). They are a *fallback family*: `search` tries them for a wing topology only when its ratio bars give no feasible layout, so every established L result is unchanged (reference spec 11 identical). The reported request now gives a 10.2 × 9.0 m L (114.75 m², yellow) — as stored (should: L design score 0.95 vs 0.67 for the best rectangle) and as normalized (must).

**T topology** (`Skeleton.topology = "t"`, `wing_x0`): the main bar plus one wing from the middle of its garden facade (`wing_x0` centred), its rooms on the `wing_side` half, the gallery beside them; garden bands `N` and `N2` on both sides (`Skeleton.garden_ranges`), each ≥ `t_min_side_frontage`; main-bar ratios `t_main_aspects` (longer than an L's: the wing takes the middle). Envelope: 8 walls `S, E, N:E, wing:E, wing:N, wing:W, N:W, W`, two inside corners (same renderer join rule as the L); slabs and roofs as for the L (flat: one 8-cornered outline; pitched: main + wing roof). Corridor dead ends are cut at both main-bar ends; the wing's last room takes the gallery's end. The part of the wing band inside the main bar has no outside wall: a habitable wing room must reach `t_min_wing_facade` beyond the garden facade (`_t_wing_rooms_lit`), and a service unit is put first in the wing (`service_first_in_t_wing`, pulled from another band if the wing has none). `measure_footprint` classifies 8 corners / 2 inside as `t_shape` (inside corners on one line, the stem between them), `u_shape` (adjacent inside corners) or `other`, and one enclosed hole as `courtyard`. Reference spec 12 (`12-t-shaped-bungalow-170.spec.json`, golden + `generated-t-house.model.json`, web 3D-engine test).

Benchmark set `v1.3` (8 requests): rectangular, the reported yellow L (exact words) and its paraphrase, a T villa, U and courtyard (refused; their geometry recorded as known gaps), an L preference, and the 12 m plot that used to be infeasible. The v1 courtyard case now expects an honest refusal; the v1.1 infeasible-plot case uses a 9.3 m plot (12 m now fits an L).

### 16.13 Architectural design quality (layout@1.8.0, V3)

BuildingModel 1.3.0. Details and rationale: §23. In the engine:

- **Roof coverings** per roof type (`LayoutConfig.roof_materials`): flat roofs (incl. garage roofs) `roof_membrane`, pitched `roof`. The roof type itself still comes from `style.roof` (or the design system default) — never random.
- **Facade finishes** (`facade_finishes`, `facade_zoning`, `build.facade_zones`): the wall core keeps `facade_materials[style.facade_material]` (the benchmark checks it); the right-face finish is the facade's look — timber reads as `cladding_timber`, and per architectural style (an approved design system's first style tag first) a **plinth** finish on the ground storey of multi-storey houses and an **accent** finish on the garage volume. No zoning when a facade colour applies (it covers the whole facade) or where a zone equals the main finish. Reported as a design-report note ("Facade zoning (contemporary): …").
- **Entrance canopy** (`entrance_canopy`, `canopy_materials`, `build._canopies`): a `slab_kind: canopy` slab per entrance door, `clearance` above the door head, `depth` out from the outer face, `side` beyond each jamb but stopping 5 cm short of any window whose head it would cut; skipped if it would not fit under the next level or would enter another wall. Untyped (`element_role` → None). Validated by `slab.canopy` (building-model.md §4.1); canopies are not floor slabs for `slab.no_overlap`, `wall.on_slab` or stair checks.
- **Window axes** (`_windows` → `WallPlan.place(center=…)`): on upper storeys a window is centred on the axis of a window below on the same facade line when one fits its room's facade segment (reusing a slightly wider window's width, or narrowing to ≥ 70 % and ≥ the rules' minimum width; the remaining glazing goes to the room's next window). Ground-storey placement is unchanged. Upper exterior windows on an axis below, reference specs 01 and 04–09: 33/84 before, 41/84 after.

Golden files: every reference spec changes (a canopy each; garage/flat roof coverings; zoning; axes) — rooms, areas, counts and warnings unchanged except one window fewer in spec 05 (an aligned, narrower window met the room's glazing without its second window).

### 16.14 Facade grid (layout@1.9.0, V4)

The storeys share a facade grid so upper windows stand on the windows below and repeat in a
rhythm. No schema change; `LayoutConfig.facade_grid_snap` (1.2 m; 0 = layout@1.8.0 exactly, test).

- **Partitions (planner).** `facade_grid(levels)` collects, per facade line, the band ends and the
  *facade partitions* of the storeys laid out so far (`facade_partitions`: where the room seen on
  the facade changes; a tucked room shows its owner). `layout_strip(..., grid)` snaps each
  partition to the nearest line within the reach (`_snap_to_grid`, integer grid units), taking
  the width from rooms between the neighbouring partitions already on the grid (rooms between
  slide). A snap is kept only if every room keeps its minimum width (`min_units`), its minimum
  area and its permitted area range (`area_low`/`area_high`, MUST and SHOULD): **no requirement or
  rules limit is relaxed**. Upper storeys are usually packed at their minimum widths, so after
  all storeys the ground floor (larger rooms, with slack) is laid out once more on the upper
  storeys' grid (`_ground_on_upper_grid`; a band that cannot snap keeps its first layout).
  Skeleton seeding and candidate order are untouched (determinism).
- **Windows (build).** Placed top storey first; the V3 axis rule (§16.13) then centres a window on
  the axis of a window of any storey already placed. After its required glazing, a habitable room
  takes **rhythm windows** (`_rhythm_windows`) on each axis of the storeys above that falls on its
  facade, only where that width fits exactly on the axis (clear of doors, windows, junctions) —
  extra glazing, never a substitute for the required one.
- **Garden doors.** Garden and terrace sliding doors stand under the centre of an upper habitable
  room's facade span (where its window goes) when the full door fits there; never narrowed for it.
- **Measured on the model** (`tests/layout/test_facade_grid.py`, independent of the engine):
  exterior windows above the ground floor with a window of a lower storey on the same plan
  centre (5 cm), reference specs 01 and 04–09: **41/84 (layout@1.8.0) → 58/86**. Per spec 4→7/11,
  5→7/9, 13→17/25, 4→7/10, 7→8/10, 4→6/11, 4→6/10. Soft design score equal on every reference
  spec except 05 (0.612 → 0.640, a different candidate ranks first; warnings 8 → 5); benchmark
  unchanged (hard 147/147, soft 26/33, known gaps 0/3). Screenshots: `docs/visual/v4/`.
- **Not aligned yet** (28/86): upper windows over a garage (01 west) or over a sliding door that
  could not move at full width (08, 09 garden facades: the door stays centred between the two
  windows above — symmetric, but no window below); stair and hall windows a few centimetres too
  tight for the axis; small bathroom windows whose room below already has its window elsewhere.
  Next steps: a bay grid chosen per facade before the rooms (rooms then take whole bays),
  narrower garden doors as a design choice, stair windows on the core axis.

### 16.15 Facade bay grid (layout@1.10.0–1.11.0, V5)

Every facade line of the house (its `wall:ext` walls on one line, all storeys) is divided into
equal **bays** before windows are placed (`layout/bays.py`, pure): the bay count gives a width in
`LayoutConfig.bay_min_m`..`bay_max_m` (3.0–4.2 m) nearest the middle of that range (nearest fit
when none fits, e.g. 8.45 m → 2 × 4.225 m); window axes stand at the bay centres. No schema
change; `facade_bays = False` reproduces layout@1.9.0 exactly (test against main's geometry
fingerprints).

- **Windows on bay axes (build, step 1).** One window width per facade line and storey: the
  widest a habitable room on it needs to meet its glazing on the axes of its main facade
  (5 cm up, at least the rules' minimum width, at most `bay_window_share` of a bay). Required
  glazing goes onto free axes first — an axis another storey already glazes first — and any
  remainder is placed as before (V3/V4). Service windows stand on an axis where one takes
  them. A storey follows a window of another storey already standing off the axes in its
  segment (stacking first). Stair, hall and corridor windows keep the V4 axis rule
  (`bay_circulation_windows` off: on bays they lost their stack over short halls). Garden and
  terrace doors stand on the bay axis an upper habitable room's window will take.
- **Rooms on whole bays (planner + engine, step 2).** The search never sees the bays (which
  candidates are built and ranked is unchanged). After the engine chose its design,
  `planner.rebay` lays the chosen candidate's bands out again with the bay boundaries as grid
  lines (the V4 snap: every room keeps its minimum width and area and its permitted area range,
  MUST and SHOULD), and `engine._on_bays` keeps that variant only if it is valid, meets every
  MUST the original meets, scores at least as well on the design evaluation and adds no area
  deviation. On the reference specs only 11 (L bungalow) takes it (design score 0.710 → 0.769);
  elsewhere bands are packed at their minimum widths (nothing can move) or the snapped variant
  scored lower (03, 05).
- **Side facades (step 3, layout@1.11.0).** After its required glazing, a habitable room takes a
  window on every free bay axis of its side facades (not its main facade), one width per side
  line and storey (`bay_side_window_share` of a bay, at least the rules' minimum width). Never on
  a facade the spec's window intent excludes, and not at all when `privacy` is a design
  priority (the rules profile has no privacy rule; the spec's intent is honoured).
- **Measured on the model** (`tests/layout/test_bay_grid.py`, bays recomputed from the stored
  walls): exterior windows on a bay axis, all 12 reference specs: 12/202 (layout@1.9.0) → 57/203
  (step 2) → 102/245 (step 3); multi-storey specs 01, 04–09: 8/149 → 71/181 (step 3). Upper windows on a window
  below (01, 04–09): 58/86 → 58/87 (step 2) → 75/105 (step 3). Design scores equal on every
  reference spec except 11 (higher); benchmark unchanged (hard 147/147, soft 26/33, known gaps
  0/3). Screenshots (front, rear, east side): `docs/visual/v5/`.
- **Limits / next steps.** Rooms rarely take whole bays: bands are sized to their rooms' areas
  at minimum widths; a bay-aware search (bay count chosen with the band widths) would be needed.
  A rhythm window can land beside an existing narrow window (a cluster instead of one bay);
  circulation windows are not on bays; widths per facade and storey still vary where service and
  stair windows share the facade (average 2.3 widths per facade line and storey on 01, 04–09).

### 16.16 Window consistency (layout@1.12.0–1.14.0, V6)

Three passes over the placed windows (`build._windows`, bay grid on, `LayoutConfig.window_consistency`;
False reproduces layout@1.11.0 exactly — test against main's geometry fingerprints):

- **No awkward pairs (step 1, `_merge_pairs`).** Windows of one habitable room on one facade
  wall and storey whose centres share a bay become one window on that bay's axis, as wide as the
  widest (up to their total if the room's glazing needs it); if that does not fit, the smaller
  ones are dropped when the room keeps its required glazing; as a last resort the pair becomes
  one window over its own span. Placement keeps the 0.15 m gap of `WallPlan.place`, above the
  profile's `openings.min_clearance_m` (tested on every opening). Spans are freed with
  `_free_span` (matched within 1 mm: `place` records them unrounded).
- **One main width per wall and storey (step 2, `_unify_widths`).** The habitable windows' most
  common width there (the wider on a tie; all widths come from `LayoutConfig`: bay width, side
  rhythm width, preset-sized windows) is the main width; every other habitable window takes it,
  centred where it stands, when it fits exactly and the room keeps its required glazing. Service
  windows share `service_window`.
- **Circulation windows and heads (step 3, `_align_heads`).** Stair, hall and corridor windows take
  the bay placement. One head height per storey: the most common head (sill + height) of the
  storey's habitable windows; stair, hall, corridor and service windows keep their height and
  raise their sill to it — never lower (service sills stay above `service_window`'s, upper-storey
  sills above the guard height), the head stays `lintel_min` below the wall top.
- **Measured on the model** (`tests/layout/test_window_consistency.py`, script for 01, 04–09):

| | main (layout@1.11.0) | layout@1.14.0 |
|---|---|---|
| Same-room pairs in one bay, 12 specs | 26 | 0 |
| Pairs of any windows in one bay (01, 04–09) | 25 | 3 (different rooms) |
| Habitable window widths per exterior wall and storey, 12 specs | 1.52 | 1.20 |
| All window widths per facade line and storey (01, 04–09) | 2.32 | 2.03 |
| Window heads per storey, 12 specs | 3.0 | 1.08 |
| Windows on a bay axis, 12 specs | 102/245 | 110/219 |
| Windows on a bay axis (01, 04–09) | 71/181 | 78/160 |
| Upper windows standing on a window below (01, 04–09) | 75/105 | 62/92 (67 %) |

  Merged pairs were stacked pairs on both storeys, hence fewer stacked windows in absolute terms
  (the V4 floor, 58 and 65 %, is kept). Design scores, warnings, validation, rules checks and the
  benchmark (hard 147/147, soft 26/33, known gaps 0/3) unchanged.
- **Next steps.** Widths per facade line still mix main, service and stair sizes (2.03); a
  service width snapped to the main width where glazing and privacy allow; two windows of
  different rooms in one bay (3 left); 04's upper corridor window takes a bay its short hall below
  cannot reach.

### 16.17 Bay-aware rooms (layout@1.15.0, V7)

**Step 1 — quick wins (done; `LayoutConfig.window_quick_wins`, False reproduces layout@1.14.0,
test against main's geometry fingerprints).** After the V6 passes, before head alignment:

- **Service windows at the main width** (`_service_main_width`): a bathroom/WC window takes its
  wall's main window width, centred where it stands, keeping its height and privacy sill.
- **Two rooms in one bay** (`_separate_rooms`): the narrower window moves to a free bay axis of
  its own room's facade on that wall — never a window that stacks with another storey's (the
  stack outranks the pair); failing that it is dropped only if its room keeps another window
  and its required glazing, or if it lights a stair void (no glazing requirement). Each window
  moves at most once (regression test: the benchmark's T-shaped villa looped without it).
- **Stair windows stack** (`_stack_circulation`): an upper stair/hall/corridor window standing on
  no window below moves onto a lower window's axis inside its own room's segment when it fits
  exactly (04: the upper corridor window is back above the hall window).

Measured (01, 04–09): pairs of windows of two rooms in one bay 3 → 1 (07: a WC beside the
kitchen-living window; neither can move without breaking a stack or a neighbour's bay); widths
per facade line and storey 2.03 → 1.85; upper windows standing on a window below 62/92 (67 %) →
63/90 (70 %); windows on a bay axis 78/160 → 78/158 (12 specs: 110/219 → 110/217). Rooms, design
scores, warnings, validation, rules checks and the benchmark (hard 147/147, soft 26/33, gaps
0/3) unchanged; room partitions on bay lines 23/162 (unchanged, rooms are not touched).

**Step 2 — bay-aware search (not done; findings).** Tried: every searched candidate got a twin
with its bands re-laid on the bay lines (the V4 snap: minimum widths, minimum areas and area
ranges kept), built and ranked next to it. Twins form for 0–251 candidates per reference spec,
but they never win on the design evaluation: the bands are packed at their rooms' minimum
widths, so a twin only moves a few partitions and pays for it in area/proportion criteria.
Allowing twins a design-score tolerance of 0.005–0.02 brings room partitions on bay lines from
23/162 to only 24/162 while lowering 03 and 05. Rooms on whole bays therefore need a planner
change, not a ranking change: skeleton widths chosen as whole bay multiples (appended after the
existing skeletons so seeding is unchanged), and band subdivision that gives each room an
integer number of bays before area water-filling (falling back to today's widths per room
where a minimum or area range would break). Left as the next step.

### 16.5 Limitations (layout@1.0.0)

- One plan type (double-loaded corridor, street on the south) plus, since layout@1.5.0, a single-storey L (§16.10) and since 1.7.0 a single-storey T (§16.12); no U-shapes or courtyards (refused with the reason), no sloped sites, no basements.
- Straight flights only; the 3-storey core is a conceptual switchback (the pocket under the second flight belongs to the staircase room). Storey height is limited to one flight (≤ 16 risers → ≤ 3.04 m with the generic profile).
- Rooms only span a full band or are tucked against the corridor; small houses (< ~60 m² per storey) lose a large share to hall, core and corridor.
- Windows are sized by glazing ratio per facade segment (K3 adds per-facade size classes, not views/orientation to the sun); no skylights; no guards for low upper-floor sills (sills are raised to the guard height instead). Rooms can face the front or rear only (bands), not left/right.
- Furniture is basic and skipped when it does not fit (e.g. shallow balconies).
- Gable roofs inherit the Phase 1 renderer limitation (no gable-end infill).

### 16.18 Spec 1.3.0 requests after the layout (2026-12-11)

`generate_layout` builds and ranks candidates exactly as before; on the chosen model it then
applies `layout/massing.py` (offset volumes, §building-model 2.6) and `layout/treatments.py`
(room glazing, own entrances, frame finish, §building-model 2.5), only when the spec asks for
them, each step kept only when valid and rules-clean. Shed roofs are planned by `_roofs`
(`_shed_high_side`), facade zones by `requested_finish` in `_walls`. Golden files and every
reference spec are unchanged (their geometry fingerprints are identical; the fingerprint
ignores a null `high_side`). When no rectangular skeleton fits — a program too shallow for the
straight-stair band, a corridor and a garden band — deepened skeletons are tried after all
others (`skeletons(deepen=True)`).

### 16.19 Right-sized rooms (layout@1.16.0, 2026-12-11)

A quality batch of real prompts showed the planner's leftover space landing in rooms the program
wants small (a 14 m² guest WC, a 12 m² bathroom). `layout/rightsizing.py` splits a room of a type
in `RIGHT_SIZE` above its cap (WC 4.5, en-suite 9, bathroom 12, laundry/utility 10, entrance 14,
bedroom 26 m²) with the `add_wall` operation: the part with all its doors (open, wall-less sides
count as passages) keeps the room at about its sensible size, the rest becomes a store, linen
store, cloakroom or walk-in closet with a door from it (the configured wet-room door, typed like
an existing door). `add_wall` gives the larger part the room, so when the room keeps the smaller
part the two exchange outlines and door links (`_swap_parts`, relationships recomputed). New
parts get generated keys (`room:<key>:store`). Each split is kept only if valid, rules-clean and
nothing becomes unreachable; furniture of both parts is laid out again.
`room_right_sizing = False` reproduces layout@1.15.0 (the V4–V7 pin tests switch it off too).
Golden files: 01, 05, 06, 08 and 09 each gain one store room (geometry fingerprints updated
deliberately); the other seven reference houses are unchanged.

Also in layout@1.16.0: the plot (`site.plot_width_m`/`plot_depth_m` minus setbacks) holds the
**outer faces** of the walls. The planner measures footprints on wall axes, so the plot limit it
gets is one exterior wall thickness smaller (before, a house filling its plot overstepped it by
half a wall on each side). `targets.max_footprint_*` stay measured on the wall axes, as the
picture import (`plan_import/domain/from_picture.py`) relies on. The deepened fallback
footprints keep to the plot width, so a narrow plot grows the house in depth rather than failing;
the area warning then names the footprint and the plot. No reference house fills its plot, so no
golden geometry changed. Regression specs from real AI readings: `tests/layout/ai-spec-*.json`.

### 16.20 Stacked half-turn stair cores (layout@1.17.0, 2026-12-12)

A straight flight for a 3 m storey is about 3.8 m long, so the street band of the corridor plan
needs about 4.9 m and every plan is at least 9.4 m deep. On a narrow plot that is too much: a
7 m plot and 140 m² over three storeys gave 197 m². Real townhouses use a half-turn (dog-leg)
stair. The core family `skeletons(core="half_turn")` holds one half-turn stair per storey in two
lanes, stacked: every flight pair starts at the corridor edge of the core, climbs towards the
street to its landing and comes back, arriving beside its start one storey up. The street band
need only hold the first flight and the landing (`StairDesign.turn_run`, about 2.8 m).

- Regions: ground floor as before (the stair in the hall). Upper storeys: the core is the
  `Staircase` of the flight leaving from there, or on the top floor the `Stair void`; both open
  onto the corridor across the core. The upper slabs have an opening over the whole core (the
  stair above stands where the floor would be; flights keep about 2.7 m of headroom).
- Even risers: a half turn always takes an even number of risers (`StairDesign.turn_risers`; 2.8 m storeys: 16 × 175 mm instead of 15), so both flights are equal and the second arrives level with the first one's start, at the corridor. With an odd count it stopped one tread short, inside the top floor's stair void (regression 2026-12-15).
- Railings: the ground flight's side open to the hall, and the top floor's void along the
  corridor where no flight arrives.
- Narrow plots also try the plot's full width with the shallowest bands (+0.3, +0.6 m:
  `half_turn_extra_depths`) — a living room needs 3.6 m of band depth.
- Searched after every other family, and only when those miss the floor area by more than
  `half_turn_core_trigger` (10 %) or find nothing; so every reference house is unchanged
  (golden files byte-identical) and `half_turn_core = False` reproduces layout@1.16.0.
- The 7 m townhouse: 163 m² with the kitchen on the street (was 189–197 m², kitchen lost).
  Tests: `tests/layout/test_narrow_plot.py`, a Hypothesis property over 6–9 m plots
  (`test_invariants.py`), the stair arithmetic in `tests/building/test_half_turn_stair.py`.

Also in layout@1.17.0: offset volumes (`design.massing`) are applied after the plan is chosen,
so the first-ranked plan may not allow them (a set-back cutting a narrow end bedroom below its
minimum width). The engine then tries the other valid plans in rank order, building up to
`massing_alternatives` (40; 6 were too few for a real GPT-6 Luna reading of the same prompt) more, and keeps the best-ranked one that builds more of the requested
volumes; it never takes one that fails a MUST requirement, and a note says the plan was changed
for the volumes. Regression: the real atelier prompt (0.8 m cantilever + 1.5 m set-back), both
now built. `massing_alternatives = 0` reproduces the earlier choice.

### 16.21 Design composition (N4 step 1, 2026-12-15)

The engine builds `design.composition` (docs/building-model.md, *Design composition*) with the
existing machinery, so a new look is a new combination, not new code: the requested main-volume
size steers the planner (variant + distance score, half-turn core when needed), upper-volume
offsets go through `massing.py`, face skins through the facade zoning, opening patterns through
`treatments.py faces` (a split-out `_place` shared with room glazing), the roof edge through
`build._roofs` (+ the web flat-roof builder's fascia material). Without a composition nothing
changes (golden files byte-identical). Verified on the atelier prompt: 12 x 9 m exactly, rear
cantilever 1.2 m and left set-back 1.5 m, glass walls toward the pond on both storeys, ribbon
windows upstairs at the street, oak / plaster / graphite skins, 1 m roof overhang with a dark
fascia — valid, no rules findings (`tests/layout/test_composition.py`, incl. a Hypothesis
property over random compositions). Next steps (roadmap N4): pictures read into the
composition, more CC0 assets, the AI self-check against the uploaded picture, a picture test set.

### 16.22 One roof per volume (N4 step 6, spec 1.5.0, 2026-12-21)

`design.composition.roofs` gives the main block, the wing of an L/T plan and the attached garage
their own roof (type, pitch, ridge direction, covering), so a hipped tile house with a gabled
garage, a gable end toward the street or a lean-to garage is a new combination, not new code.
`layout/roofs.py apply_roofs` runs on the chosen model after the room treatments (and on
imported houses in `compose.py`; a front facing east or west turns `along_street` into the
model's y axis). Each requested roof replaces the volume's roof element (same id, name, level
and supporting walls): the outline is the supporting walls' outer faces plus the overhang
(`style.roof.overhang_m` or `LayoutConfig.roof_overhang`), with no overhang on a side against a
house wall that rises beside it (`building/geometry.py abutting_sides`, the same rule
`roof.overhang` checks); the eaves height puts the underside on the wall tops; pitch = the
request, else `style.roof.pitch_deg` for the same type, else the config default. Against the
house a gable's ridge runs away from the wall (its gable end meets it), a shed rises toward it;
a hip there, a requested ridge along that wall, walls of different heights or a roof on posts
is refused. Each roof is kept only if the model stays valid and adds no rules finding, else
`LAYOUT_ROOF_SKIPPED` names it and why; a roof for a volume the house lacks is reported the same
way. Roof-to-roof joins stay overlapping planes without valley geometry (as the L/T wing roof,
§16.10). Without `roofs` nothing changes (golden files byte-identical); the engine version is
unchanged. Tests: `tests/layout/test_roofs.py` (incl. a Hypothesis property: any request is built
valid or reported). Not yet: a hipped garage (a three-sided hip against the house), cross
gables over a projecting bay, dormers and roof windows, two-storey wings.

### 16.23 Porch roofs and covered balconies (N4, spec 1.5.0, 2026-12-22)

`layout/treatments.py porch` now builds the porch roof the spec asks for: flat (as before, the
default), a gable whose ridge runs from the wall (gable end facing out) or a lean-to shed rising
toward the wall, in the requested covering, on metal, timber (`wood`) or stone
(`cladding_stone`, 0.35 m) posts. The eaves are set so the posts end where the underside passes
over their outer face; `_ceiling_over(wall, lo, hi)` gives the highest a roof against that wall
may reach — below the sills of the openings on the storeys above on the same facade line and
below every other roof's underside just outside the wall — and a pitched porch is lowered to fit,
or built flat below 10° (reported). On a one-storey house a pitched porch usually meets the main
roof's eaves and is built flat: joining it into the main roof slope is not modelled yet.
`covered_balconies` (after the porch) roofs a top-storey balcony: posts on the ground at its outer
corners carry a flat or lean-to roof that meets the house wall (`abutting_sides`), overhangs the
other sides 0.2 m and stays below the main roof's eaves with ≥ 2.1 m headroom at the posts.
Both are kept only if valid and rules-clean. Pictures: `sheet-reading@9` reports the porch and
the balconies seen (`BuildingFacts.porch`, `.balconies`, the spec's own shapes), and the
pictures-only path puts them into the designed spec. Specs without these fields build exactly as
before. Tests: `tests/layout/test_porch_balcony.py`, `tests/plan_import/test_from_picture.py`.

### 16.24 Facade details: base band and gable cladding (N4, spec 1.5.0, 2026-12-22)

`composition.plinth` and `composition.gable_skin` are appearance only. `layout/details.py
apply_details` (after the roofs; also on imported houses) sets `plinth_height` +
`plinth_material_id` on the ground storey's exterior walls of the facades asked for, and
`gable_material_id` on every gable and shed roof; each is kept only if valid and rules-clean
(`LAYOUT_DETAIL_SKIPPED`, also for gable cladding on a house without a gable or mono-pitch roof).
Web: `buildWall` splits every panel at the plinth height — the lower part's outer face in the
band's material plus a band box `PLINTH_RELIEF` (3 cm) proud of the face; `buildRoof` passes the
enclosure through `gableCladding` (the gable material replaces the outer finish; a roof on posts
gets clad gable ends 6 cm thick). Without them every model renders and fingerprints as before
(the fields are null and left out of the geometry fingerprint). Tests:
`tests/layout/test_details.py`, `engine/builders/details.test.ts`.

### 16.25 Projections: front wings and bays (N4, spec 1.5.0, 2026-12-22)

`composition.projections` brings a stretch of a facade forward with its own roof — the gabled
front wing of a traditional house, a bay. `layout/projections.py apply_projections` runs on the
chosen model after the offset volumes and before the treatments (so porches, glazing and
fireplaces see the final facades), and on imported houses in `compose.py` (the facade turned to
the model's frame). The stretch is one room's width at the requested place (or `width_m`),
kept 0.6 m from the corners, shifted up to ±0.8 m to clear every storey's openings. On each
storey asked for, the facade wall is split into five walls (left piece keeps the id; stretch,
two sides and the rest get `<key>:projection:<n>…` keys); openings that would be cut slide to the
nearest free place in front of their own room (clear of corners, partition junctions and other
openings) or, for a window with no place, are left out; partitions ending inside the stretch run
on to the new front; rooms grow into it (rectilinear outlines), the ground slab and the floors
of the storeys it rises through follow, an entrance canopy moves with its door (or is left out
when only half on it); `bounds` relationships of the changed walls are recomputed. Each room
that grew gets one window on its stretch of the new front in its storey's style, as wide as
the glazing ratio needs, plus a side window when the front is too narrow. The top storey's
stretch gets its own roof from its new walls through `roofs._rebuild` (a gable's end faces out;
a ground-only projection on a taller house stands against the storey above: gable end or
lean-to). The result is kept only if valid and rules-clean; the other places on the facade are
tried next (`LAYOUT_PROJECTION_MOVED`), else `LAYOUT_PROJECTION_SKIPPED` with the first reason.
A facade may carry two projections (a cross-gabled front: two shallow two-storey gables): the second is placed along the whole facade line, inside one of the walls the first left (MIN_PIECE from their ends), and without a requested width narrows to fit (≥ 2 m). The readers (`sheet-reading@10`, `composition-check@3`) describe every gable facing a facade as one projection (storeys all, depth 0.6–1.0 when nearly flush). Roof joins overlap without valleys (as §16.10). Tests: `tests/layout/test_projections.py`
(incl. a Hypothesis property: any request is built valid or reported).

### 16.26 Integrated garage (spec 1.5.0, 2026-12-22)

`features.garage.integrated` brings the attached garage into the house. `layout/garage.py
integrate_garage` runs on the chosen model right after the room right-sizing (and on the
alternative plans the offset-volume search tries), before massing, projections, treatments and
roofs. The garage keeps its planned size; when the house is at least `STORE_MIN_DEPTH` (1.5 m)
deeper, a store room fills the rest of its depth behind it (the garage's far wall becomes the
partition, with a door from the garage; a new far wall closes the store), else the garage simply
deepens; the side wall lengthens, the ground slab grows, and a window of the house wall the
garage now covers is left out (the rules check the daylight). Two or more storeys: every upper
storey gets a room above the garage (`room:L<n>:above_garage`, a study) with new outside walls
over the garage's (front, side, back, each glazed in the storey's window style for the glazing
ratio), the storey's old side wall becomes the inside wall between it and the house (its windows
left out), a door from the landing or corridor beside it (else a bedroom or study), the storey's
floor slab grows over it; the main roof's edge on that side moves out over the top room. One
storey: the main roof's edge moves out over the garage. Either way the garage's own roof is
removed and its walls carry the floor or roof above. Kept only if valid and rules-clean, else
`LAYOUT_GARAGE_KEPT_SIDE` (the garage stays beside the house). A garage roof requested in the
composition is then reported as "inside the house, under its roof". Readers: `sheet-reading@10`
`garage_integrated`; the generation prompt `features.garage.integrated`. Tests:
`tests/layout/test_garage.py` (incl. a Hypothesis property over reference houses and roof types).

### 16.27 Shell-first building (S1, spec 1.6.0, decision 25, 2026-12-22)

A spec with `shell` (docs/building-model.md *Shell*) is built from the outside in by
`layout/shell.py build_shell` (`shell@1`), entered through `generate_layout` (so the spec form,
the AI generation and the imports all reach it); the layout search is not run. Pure and
deterministic (same spec + profile + config + namespace = same model; a test builds every
reference shell twice).

1. **Volumes -> outlines.** Each box is snapped to `LayoutConfig.shell_grid` (5 cm, noted), then
   edges of different boxes closer than the exterior wall thickness are aligned to the earliest
   box's edge (an estimate is not a 10 cm set-back; noted). Boxes on one storey may touch but not
   overlap; each storey's outline is the union of its boxes: one polygon, no courtyard, resting
   on the storey below. Otherwise `LAYOUT_INFEASIBLE` with `LAYOUT_SHELL_INVALID` issues.
2. **Walls.** Exterior walls run counter-clockwise along each outline (wall axes), split at every
   box corner, so a wall belongs to one box (key `wall:shell:L<s>:<box>:<side>[:n]`). A wall
   whose storey continues over it (probed just inside its line) carries `slab:L<s+1>`, else the
   roof piece above it. A garage box gets interior walls where it meets the house.
3. **Slabs.** Ground slab and one floor slab per upper storey: the outline at the outer wall
   faces; a cantilevered storey's slab reaches beyond the storey below.
4. **Roofs.** Per box, over the part of its top no storey above covers, decomposed into
   rectangles (`roof:shell:<box>[:L<s>][:n]`). Each side of a piece is a *wall* side (overhang:
   half the wall + the overhang), an *abut* side (along the walls of the storey above: the roof
   meets the wall axis, no overhang, as `abutting_sides`) or a *join* (another roof of the same
   height). Eaves must stand on a wall: a gable's ridge turns when needed, a shed rises toward a
   side whose opposite is a wall (the requested side, else toward the roof beside it, a lean-to,
   else the garden or the right), a hip against a taller wall keeps its hips and gets a **gable
   end** there (`gable_end`, BuildingModel 1.6.0: the ridge runs to that side; the web roof
   builder closes it with a trim triangle). A join never moves an eave; against a flat roof a
   pitched roof stops at the line; otherwise the smaller pitched roof runs into the larger one
   until its ridge end is under the larger slope (half its span + overhang, at most half the
   neighbour's depth): the cross-gable of an L. Flat roofs of one height and make that touch
   become one roof. A roof that cannot form as asked is built as the closest that can and
   reported (`LAYOUT_SHELL_PART_SKIPPED`: a hip against walls on two sides -> flat; a strip
   narrower than `shell_min_pitched_span` (2 m) -> flat; a ridge or high side that would put the
   eaves off the walls). The geometric check `roof.overhang` accepts a side against a taller wall
   and, since 1.6.0, a side that runs into or against another roof (a join).
5. **Roof bands** (`roof:band:<box>:L<s>:<side>`, `role: band`): along the walls of storey `s` of
   the volume, on the facades asked (empty = all), where the storey above continues the wall
   line; a shed strip `depth_m` deep from the outer face, its high edge `band_rise` above the
   next floor, rising toward the wall (`band_pitch_deg`, default 20 deg); street and garden bands
   run past convex corners by their depth (closing the corner over the side bands), bands stop at
   the outer face of a wall that comes out at a concave corner; stubs under `band_min_run` (1 m)
   get none. Checked by `roof.band` (no supports; high side along the wall face).
6. **Openings.** The entrance door on the street-most ground wall of the entrance volume (centred,
   clear of junctions); a garage door per garage box on its street-most free wall (the spec's car
   count, else as many cars as fit, at most 3) and an interior door from each garage into the
   house; windows per face (`shell.faces`, later entries win): `punched` (default; garages
   default `solid`) = `shell_window_width` (1.4 m) windows about every `shell_window_spacing`
   (3 m) in the style's preset (upper sills at least the profile's guard sill), `ribbon` and
   `glass_wall` as the room glazing treatments (glass walls on upper storeys with a glass guard),
   `solid` none. Skins set the exterior finish (`facade_zone_finishes`).
7. **Open floors.** The rooms are planned inside the finished outside (§16.28). Without a room plan
   (a third storey, no fit, `shell_rooms = False`): one open room per storey (`room:shell:L<s>`, hall/circulation, "Ground
   floor (open)"), a garage room per garage box, and a straight flight per storey
   (`design_stair`): along the inside of a wall the storey above continues, with a landing
   before it on the lower and after it on the upper storey, clear of doors, garages, windows and
   the opening below; if no wall takes it, it stands free on a `shell_stair_grid` (0.5 m) grid
   as near the middle of the upper storey as fits, and the upper floor splits into two open rooms
   around its opening (`:west` / `:east`). No fit -> `LAYOUT_INFEASIBLE` saying the space needed.
6b. **A garage under the house** (`shell@3`). A one-storey garage box may overlap a house box (step 1
   refuses every other overlap): its ground storey takes that part of the house's, which goes on
   above it. Its front is one wall, so its door may stand across the line of the house's side wall
   above; that wall `supports` both the slab and the roof (`support.slab`, `roof.covers_supports`
   and `roof.overhang` judge each part by what stands on it). Interior walls close it off from the
   rooms. Its roof covers only what is not under the house: beside the house in its own type, in
   front of the house a lean-to with the same slope and eaves, so the two lie in one plane. When
   such a house is not valid the garage is cut back to stand beside it, and that is reported.
   Listed garage doors (`kind: garage_door`) are built where and as wide as listed.
6c. **Windows in a gable.** A listed window whose middle is above its wall is placed in the gable
   triangle over that wall (main roof, garage or cross gable), at its height, up to 45 % narrower
   or lower where the slopes leave less room, and is hosted by that roof (building-model.md §4.1).
   Without a gable there, or without room, it stays in the wall as high as the wall goes. The
   viewer leaves the opening out of the derived end wall (`roof.ts gableEnds`, `gableHost`).
6d. **Raised houses** (`shell@4`, spec 1.7.0 `raised_m`; `layout/raised.py`). The floor stays at 0
   and the ground is lower (building-model.md §4.1). Garages keep their floor on the ground: their
   outside walls start there, they lie on slabs of their own, and a window of the house may stand
   above the garage door. After the porch is built, the ground slabs get a base in the plinth's or
   the wall's material; the entrance and the widest garden glass door each get a deck (the porch if
   there is one), a straight stair to the ground (risers of at most 17.5 cm, treads by the
   profile's comfort rule) and railings; other glazing down to the floor gets a guard. A stair that
   does not fit is tried at the minimum width, then left out and reported; a house that cannot be
   built raised is built on the ground and that is reported. Viewer: `slab.ts` draws the base,
   `site.ts groundDepth` moves ground, paving and plants down, the path starts at the stair's foot,
   `wallPanels` handles openings above one another; `views.py` draws the same.
6e. **Gable fronts beside a taller house** (`shell@5`, `layout/street_gables.py`). A low volume beside a
   taller one cannot have its ridge across the street (an eave would drain against the house wall).
   Its ridge runs along the street and its front gets a cross gable as wide as the facade allows,
   with the slope of its own roof, unless the shell lists a gable there. The marks use the same
   rule before measuring, so the slope is taken over the depth. Any cross gable keeps its eaves inside
   the corners of its box, so they never stick out of a side wall.
6a. **Low eaves** (`shell@2`, spec 1.7.0). With `roof.eaves_m` the walls of the box's top storey
   under its eaves are only that high (at least the profile's `walls.min_eaves_height_m`), so the
   storey is partly inside the roof. A gable end keeps a full-height part in its middle, as wide
   as the slope leaves room for, so it can have windows. No roof band where the roof comes down;
   the stair must arrive with the profile's headroom under the slope. If the house is not valid
   that way it is built with full walls and that is reported. A flat roof ignores it (reported).
7a. **Cross gables and chimneys.** A cross gable splits its facade wall (its own facade and top storey only) at its edges; the wall under it carries a gable roof (`roof:gable:<box>:<side>[:n]`) with the main roof's eaves and overhang, its ridge running back from the facade into the main roof until it is under the main slope (half its span + overhang, scaled by the pitches, + 0.5 m, at most to the main ridge), its triangle clad with `skin` (`gable_material_id`). Not on a flat or shed roof, nor on a facade that is already a gable end (reported). Since `shell@2` the main roof is **opened** where a gable rises through it (`Roof.properties.notches`), so the gable's wall is in front, not behind the eaves; a gable estimated slightly higher than the main ridge ends at it. On a box with low eaves a gable or `type: shed` entry is a **dormer**: its full-height front wall stands on the facade line, the main roof continues below it, and its triangular side walls are derived from `cheeks {front, height, depth}`; a shed dormer rises toward the ridge at `shell_dormer_pitch_deg` (12 deg) and needs low eaves (else reported). A chimney (`chimney:shell:<box>:<side>`, 1.0 x 0.6 m) stands outside its facade, its stretch kept free of doors and windows on every storey, 0.6 m above the highest roof; not where another volume stands. If gables or chimneys would make the model invalid, the shell is built without them and that is reported.
8. **Post-steps** that already exist run on the shell, each kept only if valid: the porch and
   frames (`treatments`), the base band and gable cladding (`details`). Composition parts that
   describe the outside another way (`upper`, `projections`, `roofs`, `faces`, `main`, the 1.3.0
   massing) and the balconies/terrace are reported as not used yet.

The built model must pass `validate_model` (else `LAYOUT_INVALID`); rules findings (e.g. a garage
box below the profile's minimum area) are reported by the pipeline like any other. The first note
says it was built shell-first and how many rooms were planned. Reference shells:
`data/fixtures/shells` (gable + roof band, hipped house + hipped garage, L of two gabled wings,
set-back upper storey, cantilever, lean-to annex). Tests: `tests/layout/test_shell.py` (every
reference shell valid, reachable, rules-clean and built as asked; determinism; each exterior wall
carries one slab or roof; joins, gable ends, bands, set-back, cantilever, free-standing flight,
alignment, refusals; a Hypothesis property over random two- and three-box shells with stacked,
cantilevered and garage boxes and bands: valid or refused with a reason, never invalid). Web:
`roof.test.ts` (a hip with a gable end). Limits (S1): rectilinear boxes only; no courtyards; one
straight or half-turn stair per storey; balconies later.

### 16.28 Rooms inside a shell (S3, shell@7, 2026-12-24)

`layout/interior.py` (pure) divides the storeys of a shell-first house into rooms. **The outside is
given**: outline, windows, outside doors and garages never change for a room (test: the same outside with
and without rooms). `shell.py _with_rooms` builds the house with open floors first, then tries the
planner's plans best first and keeps the first one that is valid and reachable. Otherwise the floors stay
open and `LAYOUT_SHELL_ROOM_SKIPPED` says why. `LayoutConfig.shell_rooms = False` keeps them open.

1. **Hall.** A strip (`HALL_WIDTH`) across the house in either direction, the stair beside it (the same
   flight on both storeys), and a lobby to the entrance door. Positions are tried on a coarse grid.
   A house whose only entrance is in its garage should have its hall at the garage door.
1a. **A stair that turns** (`shell@7`). Only while a room of the program (more than a store) finds no place with
   the straight flight, a half turn is tried too, across the hall with its open side facing it (about
   2.0 x 2.9 m instead of 1.0 x 3.7 m and a landing at each end) or along it; the cheaper plan wins. Where it
   stands best can hardly be guessed in a small house, so `_scouted` takes a quick look (`ROUGH`) at both
   storeys, first far apart, then around the best places, and only those are planned in full. Open floors
   turn their stair too where no straight flight fits.
1b. **Railings upstairs** (`railing:stair_void:*`): along every open side of the stair opening except where
   the stair arrives.
2. **Rooms.** What is left on both sides and past the ends is cut into rooms by a small dynamic program: a
   cut never meets a window or an outside door, every room touches the hall over enough straight wall
   for its door, and areas and widths keep the rules profile. Preferred areas are design taste
   (`TASTE`), never limits. Small leftovers join the hall; the hall ends early where a room can
   have the window at its end, but never gives away the entrance door.
3. **The program.** The rooms of the spec; kitchen, dining and living may be joined into one. A room with no
   good place is left out and **named** in a warning, never squeezed in. A plan without any kitchen,
   bedroom or bathroom that was asked for is refused.
4. **Building.** Interior walls, doors (a garage door opens into the hall or a room beside it), the glazing
   counted for the rooms behind it, and furniture by the usual templates.

Only daylight may stay under the profile's ratio (`RULE_GLAZING_RATIO`, reported): the windows are the
picture's. Measured on the 11 test houses: all get rooms, none changes its picture score. The half turn is used in
houses 01 (3 of 4 bedrooms and a WC, before 2 and none), 03 (living room, kitchen, 2 of 4 bedrooms, before one
bedroom and no living room) and 09 (a separate living room). Random shells: about 95 % get rooms, the others stay
open with the reason, none is invalid. 1.5-13 s per house.
Limits: one or two storeys; rooms are not moved to other storeys; the second flight of a half turn is
always on the left; no railing beside the flight itself.
Tests: `tests/layout/test_interior.py`; `test_shell.py` builds open floors, as it is about the outside.

## 17. MEP generator (schematic) — Phase 6

Rule-based after layout: plumbing (fixtures from wet-room templates, stack, orthogonal drains at 1–2 %, supplies), electrical (board, outlets ≤ 3.6 m apart, lights, switches at the latch side, circuits), HVAC (split units or ducted trunk + branches). Orthogonal A* routing on a 0.1 m grid, deterministic tie-breaking. Labelled **schematic, not for construction**.

## 18. Infrastructure visualization — Phase 6

- Discipline palette: cold water `#2f80ed`, hot water `#eb5757`, drain `#8d6e63`, vent `#9e9e9e`, power `#f2c94c`, lighting `#f2994a`, supply air `#56ccf2`, return air `#bb6bd9`, refrigerant `#27ae60`.
- Any MEP layer on → architecture switches to x-ray (transparent, `depthWrite=false`, not pickable) — the ghost material variant already provides this.
- "Isolate system" highlights `part_of_system` members; "trace" walks `connected_to` edges to the source.

## 19. Plan drawings — Phase 3.6 D1

Floor plans are a second rendering of the BuildingModel, next to the 3D scene. Like meshes they are
**derived**: never stored, never edited, rebuilt from the model on every change. One pure builder
and one SVG renderer serve the on-screen plan and every download, so screen, SVG, PNG and PDF
cannot disagree.

```
engine/drawing/primitives.ts   DrawItem (poly / circle / text), DrawGroup {elementId, role}, pens
engine/drawing/plan.ts         buildPlanDrawing(index, levelId, {scale, furniture, dimensions})
engine/drawing/symbols.ts      wall frames, doors, windows, stairs, furniture symbols, room outlines
engine/drawing/dimensions.ts   exterior dimension chains
engine/drawing/plan-math.ts    frames, arcs, hatch clipping, label placement
engine/drawing/svg.ts          PlanDrawing -> SVG (presentation attributes only, paper mm)
engine/drawing/sheet.ts        A3 sheet: frame, title, plan, north arrow, scale bar, title block
features/drawing/              PlanView (interactive), DrawingDownloads, export.ts (files)
```

### 19.1 Rules

- Every group maps to at most one model element (`elementId`); only dimension chains have none.
  The interactive view selects that element (same selection store as the 3D view and the
  properties panel).
- Coordinates are model plan coordinates (meters, +Y north = up the sheet); pen widths and text
  sizes are **paper millimeters** at the drawing scale. The renderer maps 1 m to 1000/scale mm.
- Deterministic: elements in id order, fixed grids for the label search, numbers printed at
  0.01 mm. The engine never reads the clock: the sheet date is passed in by the UI.
- Room names and areas come from the model (`dimensions.area`), never measured from the drawing.

### 19.2 What is drawn (per level, paint order)

1. Balcony slabs (outline) and slab voids (dashed).
2. Rooms: invisible pointer target; terraces and balconies hatched; boundary edges without a wall
   dashed (open plan) or solid (outdoor rooms).
3. Furniture symbols (from the element's own width, depth and rotation; follows the Furniture
   layer), stairs (treads and walking line: "up" from the first riser on the lower level, "down" on
   the upper level, seen through the void), railings.
4. Cut walls as solid poché: the 3D wall joins (`computeWallJoins`) and panel rule (`wallPanels`)
   at plan level, so every hosted opening leaves a gap of exactly its width.
5. Openings in the gaps. Windows: wall faces, jambs and a double glazing line. Doors: jambs, the
   leaf at 90° and its swing arc; double doors two leaves; sliding doors two offset panels; garage
   doors the panel and its travel dashed. Every opening is shown as cut, whatever its sill height.
   **Door direction convention:** the model stores the hinge side (`swing` left = hinge at the
   start edge, right = at the end edge, as the 3D handle placement implies) but not the opening
   direction. The drawing opens a door into the room it `connects` to, otherwise to the host
   wall's left face (the interior of counter-clockwise exterior walls).
6. Room labels: name (bold) over area ("14.3 m²", one decimal). The block goes where it fits inside
   the room, clear of furniture, door swings and stairs, horizontal before vertical, shrinking to
   60 % before it falls back to the room's label point.
7. Dimension chains (§19.3).

### 19.3 Dimensions

Per facade side (S, E, N, W), outside the building, in millimeters with 45° ticks: (1) openings
and footprint corners of that side, (2) the footprint corners when the footprint steps (L, T),
(3) the overall dimension. Corners are the positions of the perpendicular outer wall faces (wall
face ends would be off by the corner joins). Text that does not fit between its ticks moves to the
other side of the line.

### 19.4 Sheet

A3 landscape with a 20 mm binding margin (5 mm elsewhere). The plan is built at the first
standard scale at which it fits (`PLAN_SCALES`: 1:100, 1:200, 1:250, 1:500; text is fitted for
that scale) and centered under its title ("FLOOR 1 PLAN 1:100"). Bottom strip: north arrow (+Y),
scale bar, the single-source disclaimer, and a generic title block (not a regional stamp form):
"Conceptual design — not for construction", project, version, drawing, scale, indoor room area of
the level (room areas without terraces and balconies), date, sheet n / N.

### 19.5 Viewer and downloads

The toolbar switches **3D model / Floor plan** (the choice survives loading another version); in
plan mode it shows the floors and the downloads. The plan zooms with the wheel around the pointer,
pans by dragging and selects on click; the selection is highlighted with CSS over the same SVG.
Downloads: **PDF** (vector, one A3 page per level; jsPDF + svg2pdf.js, loaded on demand),
**SVG** (the A3 sheet of the level on screen) and **PNG** (that sheet at 150 dpi). Files are named
`<project>-<drawing>.<ext>`, keeping letters of any script.

### 19.6 Tests

`engine/drawing/plan.test.ts` runs every fixture (demo, generated 2-storey, L, T): deterministic
output, every room labelled with its model area, every element of the level drawn and every group
mapped to an element, wall gaps equal to opening widths, A3 fit at a standard scale, door
direction, footprint dimensions (17400 × 16800 for the L fixture), stairs on both levels, hatch
clipping and label placement. `features/drawing/components/PlanView.test.tsx` covers the view,
the selection highlight, the furniture layer, the download buttons and file names.

### 19.7 Limitations (D1)

- Read-only: editing on the plan (typed operations) is step D3.
- PDF text uses the standard Helvetica font (WinAnsi): Latin text and "m²" print, Cyrillic or
  Kazakh text (e.g. a project name) does not. SVG and PNG are not affected. Fix: embed a Unicode
  font in the PDF.
- No coordination axes or SPDS conventions (axis bubbles, level marks, section marks); the
  `spds@1` drawing profile is not consumed (its knowledge is unapproved).
- No overhead lines (roof eaves, upper-floor projections) and no wall hatching by material.
- In very small rooms (a 1 × 3 m WC) the label can overlap fixtures when nothing fits.

## 20. Plan editing — Phase 3.6 D2

The plan view edits the BuildingModel through typed operations (docs/building-model.md §5.1); the
API applies and validates them, the client renders what the API returns.

```
features/editing/api.ts     POST /projects/{id}/versions/{vid}/edits/preview | /edits
features/editing/store.ts   session: base version, operations, cursor (undo/redo), messages
engine/drawing/wall-edit.ts gesture helpers: movable walls, normal, 5 cm snap, compass labels
features/drawing/components PlanView (drag + live preview), PlanEditBar (undo/redo/save, moves)
```

- **Session.** Opened for the version shown in the project editor (not on the demo page). The
  operation list is kept in the tab; `cursor` operations are applied; undo/redo move the cursor and
  re-request the preview (undo to 0 shows the base model without a request). A new operation after
  an undo drops the redo branch. "Save version" posts the applied operations; the new version
  (source `manual`) opens and a new session starts on it. Unsaved edits are guarded on version
  switch and on leaving the page.
- **Gesture.** Select a wall (D2.5: exterior walls too, see below), then drag it (or use ↑↓/←→, Shift ×5, or the distance
  field and compass buttons). The drag is projected on the wall normal and snapped to 5 cm. Each
  new snapped position is checked by the server (debounced 60 ms, latest wins, stale answers
  dropped); a valid answer replaces the drawing with the returned model (areas, dimensions, joined
  walls, step walls), and an outline shows the dragged position — blue checking, green valid, red
  refused with the reason. Release applies only a valid position (reusing the matching check).
- **One model.** The applied model is loaded into the building store, so the plan, the properties
  panel, the 3D view and every download (§19) show the same edited model. Edits keep the plan's
  zoom and pan. Downloads made with unsaved edits say so in the title block
  (`v3 · … + 2 unsaved changes`).
- **Which version opens.** The editor opens the version chosen in this tab, else the version of
  the AI generation in the `?generation=` link, else the project's latest version. As soon as
  another version than the linked generation's is open (saved edits, the version menu, history, a
  new design) the page drops `?generation=` from the URL (`router.replace`), so a reload opens the
  latest version instead of bringing the generation's older model back (regression test:
  `features/editor/components/ProjectEditor.test.tsx`).
- **Tests.** `wall-edit.test.ts` (directions, snapping, outline), `features/editing/store.test.ts`
  (apply/refuse/undo/redo/redo-branch/check/discard/save against a mocked API),
  `PlanEditBar.test.tsx` (controls, keyboard, refusal display); API: `tests/building/test_operations.py`
  (incl. a Hypothesis property: every move is refused or consistent — area conserved, openings in
  place, other levels untouched) and `tests/test_editing_api.py`.
- **Room resizing (D2.2).** Selecting a room in an editing session shows a handle on every side
  (`engine/drawing/room-edit.ts roomSides`, the same classification as the server): blue = movable
  (interior walls over its whole length), grey = exterior / open / partly a wall, with the reason in
  the edit bar. Clicking a handle chooses the side; dragging it previews `resize_room` (outline of
  the room with the side moved, the moved side drawn thick; the status gives the room's new area
  and extent from the server's model). The edit bar offers Enlarge / Shrink by a distance; arrows
  towards / away from the side's direction nudge it. After a resize the chosen side is found again
  by geometry (`relocateSide`, side numbers change when an outline is simplified); undo, redo and
  discard clear the choice.
- **Doors and windows (D2.3).** `engine/drawing/opening-edit.ts` (pure: wall under a point,
  5 cm snap of the start edge, outline, wall left on each side, slide directions, sizes of a new
  opening copied from the model's first opening of that kind). Openings get an invisible pointer
  target over their span in the interactive plan only (`plan.ts`, added after extents and label
  obstacles, so drawings and downloads are unchanged). Drag a selected door or window along its
  wall, or onto another wall of the level (the dragged wall wins near corners): every snapped
  position is checked (`move_opening`), the status gives the wall and the wall left on each side,
  red with the reason when refused. The edit bar gives its size and wall, a Position field (m from
  the wall start), ← → slides (arrow keys, Shift ×5) and Remove (Delete). "+ Door" / "+ Window"
  open the add panel (kind, width, height, sill); hovering a wall shows the checked outline, a click
  places it (`add_opening`) and selects the new opening; Esc or Cancel stops. Tests:
  `opening-edit.test.ts`, `PlanView.test.tsx` (drag along and onto a wall), `PlanEditBar.test.tsx`,
  `ProjectEditor.test.tsx` (move, add by clicking, remove, undo/redo, refusal, discard, save,
  reload; plan wall gaps, 3D meshes and download sheets checked against the stored model); API:
  `tests/building/test_opening_operations.py` (incl. a Hypothesis property: every opening move is
  refused or consistent) and `tests/test_editing_api.py`.
- **Opening sizes, walls and rooms (D2.4).** While a version is open for editing, the properties
  panel shows an *Edit* section for the selected element (`features/editing/components/
  ElementEditSection.tsx`): a door or window's Width / Height (/ Sill), an interior wall's
  "Remove wall…" and "Remove & merge rooms…" (two steps: the second shows what will happen — rooms
  opened or merged with the merged area, doors removed with the wall — and asks to confirm), a
  room's Name and Room type (only types `set_room_type` supports; staircase / garage / outdoor rooms
  say why not). Every prepared change is checked live (`use-draft-check.ts`: debounced, latest
  wins) and published as the session's `draft`, so the plan draws the model the server returned
  for it (a refused opening size is drawn as a red outline in its wall); the verdict, reasons and
  warnings (e.g. `EDIT_PROGRAM_CHANGED`) are shown beside the fields, and Apply / Confirm reuses
  the checked answer. On the plan a selected door or window has a grip at each end: dragging one
  resizes it along its wall (5 cm snap, the other end stays), checked live like a move
  (`resize_opening` with the new start offset and width). The controls work in the 3D view too;
  undo / redo / discard / save stay in the plan's edit bar. Tests: `ElementEditSection.test.tsx`,
  `PlanView.test.tsx` (grips, draft preview), `store.test.ts`, `edited-model.test.ts` (plan,
  sheets and 3D of an edited model); API: `test_resize_opening.py`,
  `test_wall_removal_and_rooms.py` (Hypothesis properties for resizes and wall removals),
  `test_editing_api.py`.
- **Adding walls (D2.4).** "+ Wall" in the edit bar opens the wall panel (direction north–south /
  east–west, a door in the new wall with its width, the new room's type). Hovering a room draws the
  wall across it through the snapped point (`engine/drawing/wall-add.ts`: room under the pointer,
  5 cm snap, the line across the arm that holds the point), checked live (`add_wall`) green or red
  with the reason; a click places it and selects the new room, so it can be renamed and typed in
  the properties panel. Esc or Cancel stops. Tests: `wall-add.test.ts`, `PlanView.test.tsx`,
  `PlanEditBar.test.tsx`; API: `test_wall_addition.py` (Hypothesis: every new wall is refused or
  consistent).
- **Envelope editing (D2.5).** Exterior walls are dragged like interior ones (`isMovableWall`:
  every wall but partitions; `isFacade`): the server moves the whole facade on every storey with
  the floor slabs, the roof eaves/verge/parapet line, balconies, terraces and the canopy
  (docs/building-model.md §5.6), so the live preview is the server's model — the new footprint and
  room areas on the plan — and, while a facade is selected or a room's facade side is chosen, the
  roof's eaves outline is drawn dashed over the plan from the same preview model
  (`wall-edit.ts roofOutlines`; edit overlay only, not part of drawings or downloads). Refusals
  (a garage front in line, a wing joined to the facade, the stair opening cut, a roof that cannot
  follow, a room under the profile minimum) are shown red with the server's reason. A room's facade
  side is resizable (`RoomSide.resizable`); a balcony or terrace at the facade it hangs on, and a
  side along several walls including a facade, stay grey with the reason. The properties panel
  shows, for any wall, **Thickness** (an exterior wall: the whole facade; limits from the rules
  profile's `walls` section), **Finish** (face: facade / inside / both for exterior walls, left /
  right / both otherwise; materials from the library's wall-finish categories) and, for walls that
  carry nothing, **Height**; each is checked live and published as the draft, with Apply. The 3D
  view and every download render the applied model like any other edit. Tests:
  `wall-edit.test.ts`, `room-edit.test.ts`, `PlanView.test.tsx` (facade drag, roof outline),
  `PlanEditBar.test.tsx`, `ElementEditSection.test.tsx`; API: `test_envelope_editing.py`,
  `test_editing_api.py`. Not yet: facades a garage or wing continues or joins (L/T inner corners),
  balconied facades' thickness, curved or diagonal walls, moving several facades at once.
- **Limits (D2.1).** Only `move_wall` on interior walls (D2.5: and facades); no snapping to other walls; the preview is
  a server round trip per 5 cm step (fine locally; port the applier to TS if it needs to be faster,
  architecture.md §5.2); drafts are not persisted server-side.

## 21. Rendering & visual quality — V1 step 1 (2026-10-31)

Scope: how the viewer *looks*. Nothing here changes the BuildingModel, the layout engine, golden
files, the API or the 2D plan drawings (they use `engine/drawing`, not the 3D materials). The
determinism contract is unchanged: builders still take only (element, ctx); textures and lights
are applied by the viewer and `MaterialCache` after geometry is built.

### 21.1 Pipeline

```
Canvas (frameloop="demand", PCF shadows, ACES Filmic tone mapping, exposure RENDER.exposure)
 ├─ SceneEnvironment   local HDRI (drei <Environment files>, image-based light + reflections only;
 │                     error boundary → hemisphere light if the file cannot load)
 │                     sun: directional light, 2048² PCF shadow map, shadow radius 4 (soft edges),
 │                     switched off while a section cut is active
 │                     contact shadows under the building (drei ContactShadows, off when sectioned)
 │                     site ground: grass disc, library material `site_grass`, UVs in meters
 │                     sky: neutral vertex-colour gradient dome (not tone mapped) + distance fog
 │                     reference grid (viewer-store `showGrid`, toolbar "Grid", default off)
 ├─ ModelRoot          building meshes (unchanged), materials from MaterialCache
 ├─ PostEffects        viewer-store `effects` (toolbar "Effects", default on):
 │                     EffectComposer → N8AO (half resolution, medium quality) → SMAA → ACES
 │                     Filmic ToneMapping effect (the composer disables renderer tone mapping
 │                     while mounted). Off = plain renderer with MSAA and the same tone mapping.
 └─ MaterialTextures   invalidates the on-demand canvas when a texture finishes loading
```

All look-development numbers (HDRI file, intensities, exposure, sky colours, AO and contact-shadow
parameters) live in one file, `viewer/render-settings.ts`.

### 21.2 Materials and textures

- `data/materials/library.json` stays the only material source. A preset may carry
  `textures: { albedo, normal, roughness, tile_size_m: [u, v], tint? }` (paths relative to
  `data/materials`), `shading: "glass"` and `env_intensity`. `tile_size_m` is the asset's
  published real-world size; the measured repeat (≈ 70 mm brick courses, 300 mm floor tiles,
  136 mm slate courses, 212 mm boards) is recorded in ASSETS.md. Every asset is recorded in
  `data/materials/ASSETS.md` (CC0 only: ambientCG, Poly Haven); a test keeps the library and
  ASSETS.md in sync and checks that every slot marked present ships its files.
- `MaterialCache` gets an injected `TextureSource` (the engine does no I/O; `viewer/textures.ts`
  installs the browser loader, tests use fakes). One texture per (file, repeat) is shared by all
  materials and variants; `repeat = 1 / tile_size_m`; albedo is sRGB, normal/roughness linear;
  anisotropy 8. Ghost (isolated-floor) variants are never textured.
- **Fallback:** the flat library `color` is used until a map has loaded and stays if it never
  does (missing file, empty slot). With an albedo map the colour becomes `textures.tint`
  (default white); a K3 display colour (`id@#rrggbb`) multiplies the map instead.
- `scripts/sync-materials.mjs` (run by the web `dev` and `build` scripts) copies
  `data/materials/{textures,hdri}` to `apps/web/public/materials/` (git-ignored) and writes
  `manifest.json`; the browser requests only files listed there, so empty slots cost no request.
- **Glass** (`shading: "glass"`): `MeshPhysicalMaterial`, transparent (opacity 0.3), roughness
  0.05, IOR 1.5, clear coat, environment reflections ×1.6, library tint. No transmission pass
  (keeps the cost of a transparent standard material).

### 21.3 UVs (meters)

`MeshBuilder` writes planar UVs in meters (1 UV unit = 1 m) in the element's local frame, so a
texture's `tile_size_m` is its real size on every element. Horizontal faces (|n.z| > 0.9999) use
the plan axes; every other face gets **u level along the face and v up the face** — brick courses
run level on walls, and roof tile rows run parallel to the eave on every roof slope (before
engine@2, slopes shallower than ~25.8°, i.e. |n.z| > 0.9, used the plan axes). The site ground uses the same convention
(`engine/scene/site.ts`). Tests: `mesh-builder.test.ts` (UV distances equal edge lengths under
rotation; slope axes), `site.test.ts`.

### 21.4 Window detail (engine@2)

Windows add a glazing bead (25 mm, shallower than the frame) around every pane and reveal
linings (12 mm) on jambs, head and sill between the frame and each wall face, in the host wall's
face finishes (left face → interior lining, right face → exterior lining, display colours
included). Reveals therefore read as plaster / render instead of the raw wall core. All parts stay
in the window's `body` descriptor, so selection and the mesh ↔ element mapping are unchanged.
`EngineConfig.version` is `engine@2` (UVs of sloped faces and window geometry changed).

### 21.5 Performance

Effects on: one extra depth/normal pass for N8AO at half resolution, SMAA, contact shadows
(one depth render from below + blur per frame) — only on demand frames (camera moves,
changes). Shadows stay PCF 2048². "Effects" turns post-processing off on slow devices.

### 21.6 Limitations (V1 step 1)

- Assets (2026-11-01): nine 1K CC0 texture sets and the 1K Poly Haven "Potsdamer Platz" `.hdr`,
  all from Poly Haven (≈ 17 MB, `data/materials/ASSETS.md`). ambientCG's download CDN is not
  reachable from the build environment, so none of its sets is used. Painted interior plaster has
  relief maps only (flat paint colour); grass and concrete use tints to correct the assets'
  colour cast.
- UVs start at each element's local origin: textures are continuous along a wall but not across
  wall corners or between elements.
- No transmission/refraction in glass, no screen-space reflections, no bloom; interior views get
  sky light through the openings only via the HDRI (no light probes).
- `three` removed `PCFSoftShadowMap`; soft shadow edges come from the PCF shadow radius.

## 22. Furniture models and site — V2 (2026-11-01)

Scope: the viewer only. The BuildingModel schema, layout output, golden files, API and the 2D
plan drawings and downloads are unchanged. `EngineConfig.version` is `engine@3` (window frames
moved, below).

### 22.1 Window reveals (V1 review fix)

Windows in exterior walls are set 50 mm behind the outer face (`openings.ts windowFrameV`), not on
the wall centre line: the interior reveal (jambs, head, sill) is deep and lined with the host's
interior finish, the exterior reveal shallow and lined with the facade finish. Before, half of
every reveal was the exterior (brick) reveal, seen through the glass from inside. Interior-wall
windows stay centred. Test: `builders.test.ts` (every exterior-wall window of the demo and the
generated house: four lining boxes per side, right finish, interior reveal the deep one).

### 22.2 Ceilings (V1 review question)

The Interior preset isolates its floor (§14), which hides the slab above: the sky there is
intended, not a bug. With all floors shown, the slab underside is drawn in the slab's material;
rooms carry `ceiling_assembly_ref`, but nothing assigns ceilings yet (building-model.md §3), so no
ceiling finish is invented. A soft hemisphere "bounce" light (`RENDER.bounce`) keeps soffits and
eaves from going black.

### 22.3 Furniture models

```
data/materials/models.json   id, file (models/<id>.glb), use (furniture|tree|bush), kinds,
                             yaw_deg (front -> glTF +Z), bounds (glTF scene box, Y-up)
engine/materials/models.ts   schema; furnitureModel(kind, asset_id); fitToDimensions(); fitToHeight()
engine/builders/furniture/assets.ts  furnitureSource(): registered asset > manifest model > procedural
viewer/ModelRoot.tsx         FurnitureModel: invisible placeholder proxy + ModelInstance(fit matrix)
viewer/ModelInstance.tsx     GLTFLoader + three's MeshoptDecoder (local, no CDN), Suspense/error
                             boundary -> placeholder fallback
```

- **The BuildingModel is the source of truth:** `fitToDimensions` maps the model's bounds exactly
  onto the element's `width × depth × height` (non-uniform scale) in the furniture frame (origin =
  base centre, width x, depth y, front −y, Z-up). glTF Y-up → Z-up is a rotation (never mirrored).
- The procedural placeholder is still built for every piece: it is the invisible pick proxy
  (selection, outline, bounds) and the fallback while a model loads, if its file is not served or
  fails, and for ghosted (isolated-floor) furniture. Kinds without a model (bed, wardrobe, TV unit,
  kitchen units, fridge, sanitary ware — `ASSETS.md` TODO) keep the placeholder.
- Models are requested only when `public/materials/manifest.json` lists them (`viewer/served-assets.ts`).
- **Materials (recorded exception, CLAUDE.md):** furniture and vegetation models carry their own
  embedded CC0 PBR materials. Building elements still take materials only from `library.json`
  via `MaterialCache`; the furniture element's `material_id` stays model data (placeholder,
  properties panel).
- Model meshes are not pickable and carry no `elementId`; the proxy carries `{ elementId, part }`.
  Foliage that is alpha-blended in the source is switched to alpha-test (sorting, shadows).

### 22.4 Site

`engine/scene/site.ts planSite(index, bounds)` (pure, model space, deterministic) →
`SitePlan { streetY, strips, plants, fence }`, drawn by `viewer/SiteLayer.tsx` under the same
coords.ts root rotation as the building ("Site" toolbar toggle, default on). Never part of the
BuildingModel, never pickable.

| Item | Rule |
|---|---|
| Street | `streetY = bounds.min.y − 7 m` (south) |
| Path | from the centre of the `entrance` door on the facade face to the street; straight for a street-side door, out 1.5 m then south for a side door, around the nearer end for a garden-side door; width max(1.2 m, door + 0.4 m); library `site_paving` (UVs in meters) |
| Driveway | the same route from each `garage` door, width door + 1.6 m |
| Trees | four fixed slots off the building corners (> 3.5 m from every facade), skipped when within 2.4 m of a strip; height 4.2–5.6 m and rotation from `hashFraction(slot)` (FNV-1a, no randomness) |
| Shrubs | a row 1 m in front of the street facade every 2.4 m, skipped near strips |
| Fence | 0.9 m timber (`wood`) on the street edge, open where a strip reaches it |

Tests (`site.test.ts`, demo + generated rectangular/L/T houses): identical plan and mesh across
builds and reversed element order; path starts at the entrance door and ends at the street; one
driveway per garage door; plants outside the building and clear of strips, trees clear of the
facades; fence gaps; paving UVs in meters. `models.test.ts`: every GLB self-contained (no
external URIs), meshopt-compressed, recorded in ASSETS.md, < 40 MB in total; exact fit to element
dimensions; axis conversion.

### 22.4.1 Site from the design record (1.4.0, 2026-12-11)

`planSite` reads `model.design.site` when present: the **pond** (an organic 40-point oval
from a stable hash, on the asked side at `distance_m` from the facade; water = library `water`
with a grassy bank ring, `buildPondMesh`), a **parking** pad on the street side when there is no
garage (strip kind `parking`, at the end of the facade away from the entrance path), the asked
number of **trees** (8 stable slots, none in the pond), a street set back by the plot's front
setback (never under 4 m), and **uplights** every ~3 m along the street and garden facades,
clear of doors and strips (matte black fixtures in the site mesh). Without a site record the
plan is exactly as before (test).

Viewer: **Dusk** toggle (`viewer-store.dusk`, constants `DUSK` in `render-settings.ts`) lowers
and warms the sun, dims the HDRI and the bounce, and turns each uplight into a warm spot
aimed up its facade. **4K image** (`viewer/ImageExporter.tsx`): renders the current view once at
3840 x 2160 with the plain renderer (post effects not included), downloads a PNG and restores
the canvas; the model and camera pose are unchanged.

### 22.5 Performance

Furniture models are 0.2–22k triangles each (one shared geometry per file, clones per instance);
trees are simplified to ~40k triangles (from ~2M) and shrubs to ~11k; all textures 512 px WebP;
3.1 MB of models in total. Models load lazily after the building is shown (placeholders first).
"Site" and the Furniture layer can be switched off.

### 22.6 Limitations (V2)

- No suitable CC0 model on Poly Haven for beds, wardrobes, TV units (with screen), kitchen units,
  fridges or sanitary ware; those stay boxes. Non-uniform fitting stretches a model when the
  element's proportions differ a lot from the model's.
- Site placement is generic (street assumed south, no plot boundary from the spec, no terrain).
- Trees are heavily simplified (thinner crowns than the originals).
- No ceilings until the model assigns ceiling assemblies.

## 23. Architectural design quality — V3 (2026-11-01)

Generated houses get roofs, facades and entrances that read as designed rather than as boxes.
Model and layout parts: §16.13 and building-model.md (schema 1.3.0). Renderer parts (engine@4):

### 23.1 Roofs

- **Openings in a pitched roof** (BuildingModel 1.7.0, `roof.ts openPolygon`): each roof plane is cut
  into convex pieces around its `notches` (no CSG) with closed edges; a dormer's side walls come
  from `cheeks`. `plan_import/domain/views.py` draws the same for the comparison sheet and the
  shape score. The gable infill starts above a gable wall that is higher than the eaves.
- **Wall ends:** the free ends of an exterior wall take its outer finish (they show at corners and
  dormers); opening reveals and interior walls keep the core material.
- **Gable-end infill** (`roof.ts gableEnds`): the triangle between the gable wall's top and the
  roof underside, at the wall's outer face (the verge overhangs it by `overhang`), as thick as
  the wall, in the finishes of the roof's supporting walls (`roofEnclosure`: exterior walls with
  a `supports` relationship to the roof, lowest id). The model's walls stop at the eaves line;
  like wall joins, the infill is derived, not stored.
- **Parapets** of flat roofs carry the facade finish of the supporting walls and a `roof_trim`
  coping (overhanging both faces 3 cm); flat-roof edges and soffits are `roof_trim`.
- **Fascia, verge and soffit** of pitched roofs: `roof_trim` (anthracite metal); the covering
  keeps the roof's material (`roof`, flat roofs `roof_membrane`, §16.13).
- In the plan (§19) roofs are not drawn (above the cut plane); the entrance canopy is (below).

### 23.2 Facades and entrance

- Facade zoning and window axes are model data (§16.13): every wall face shows its
  `finish_right_id`, window reveals line with it (§22.1), gable infill and parapets continue it.
- The entrance canopy is an ordinary slab to the renderer (prism from its top face down) and is
  drawn **dashed** on its level's plan as an overhead element (`plan.ts`).

### 23.3 Design systems

Design systems (K3) are editorial drafts, and generation only uses approved ones, so today the
architectural style of the spec drives zoning and canopy material. When a system is approved
and selected, its first style tag takes over (tested with an approved copy of the catalog).
Design-system records do not carry zoning yet (next step: a `facade.zones` field in a new pack
version, docs/knowledge.md §3.5).

### 23.4 Tests

`layout/test_architecture_quality.py` (zoning by style and by design system, colour disables
zoning, timber cladding on a timber core, roof coverings, one valid canopy per reference house,
a misplaced canopy is reported), `building/test_migrations.py` (1.2.0 → 1.3.0), web
`builders/roof.test.ts` (gable infill, parapet coping, determinism) and
`scene/canopy.test.ts` (canopy above the door head, dashed on the plan).

### 23.5 Limitations (V3)

- Window axes align only where an upper room's facade segment contains an axis of the storey
  below; a full facade grid needs the planner to coordinate room widths across storeys.
- One canopy shape (flat, rectangular); no recessed porch (it would change the room plan).
- Zoning is per architectural style in `LayoutConfig`; design systems do not define it yet.
- Gable infill takes one wall's finishes for both gable ends.

## 24. UI design system — web app redesign (2026-11-10)

Scope: `apps/web` presentation only. No backend, schema, engine geometry or layout change; every
feature and every accessible name used by the tests is kept.

### 24.1 Tokens and themes (`src/app/globals.css`)

- Tailwind v4 `@theme`: one cool neutral scale and one brand accent (indigo). The Tailwind
  `neutral` and `blue` scales are redefined, so existing utilities follow the system; radii,
  shadows (`xs`–`lg`, `glow`), a `2xs` text size and motion (`ease-out-quint`, `fade-in`,
  `rise-in`, `drawer-in`, `toast-in`, `shimmer`).
- Semantic variables are the only values that differ between themes: `bg`, `bg-subtle`,
  `surface`, `surface-raised`, `line`, `line-strong`, `fg`, `fg-muted`, `fg-subtle`, `accent`
  (+ `hover`, `fg`, `soft`, `text`), `glass`, `ring`. Use them (`bg-surface`, `text-fg-muted`,
  `border-line`…) instead of raw greys. Text colours meet WCAG AA on their surfaces in both
  themes (`fg-subtle` is the lightest text colour allowed).
- Theme: `data-theme` on `<html>` (`lib/theme-script.ts` sets it before first paint;
  `lib/theme.ts` + header `ThemeToggle`). The choice is kept in `localStorage`
  (`buildai-theme`); without one the OS setting applies. `dark:` utilities follow `data-theme`.
  A subtree marked `data-theme="light"` stays light inside the dark UI: the floor plan is paper
  (black on white) in both themes.
- Utilities: `glass` (floating toolbars, toasts, summary), `hero-backdrop`, `field-sm` (dense
  editor fields).
- Font: Inter Variable, self-hosted through `@fontsource-variable/inter` (bundled by Next.js; no
  runtime CDN), with a system stack as fallback. Icons: `lucide-react` (tree-shaken SVG).
- Motion is decoration only and is switched off by `prefers-reduced-motion: reduce`.

### 24.2 Component kit (`src/components/ui`)

`Button` (primary / secondary / outline / ghost / danger; xs–lg; `loading`), `IconButton`
(requires a label), `Input` / `Textarea` / `Select` (`fieldClass`), `SegmentedControl` +
`Segment` (toggle groups, `aria-pressed`), `Tabs`, `Badge`, `Kbd`, `Tooltip` (text only in the
DOM while shown), `Card`, `PanelSection`, `Callout`, `Drawer` + `DrawerHeader`, `Toast`
(`toast.success|error|info`, `Toaster` in the providers), `Skeleton`, `ThemeToggle`. New UI
uses these; feature code keeps its semantics (roles, labels) and passes them through.

### 24.3 Screens

- **Projects (landing):** hero with the prompt box as the centrepiece (text, counter and the
  primary action in one surface), example chips, three-step explainer, project cards (decorative
  art derived from the project id, not from the model), skeletons, empty state.
- **Generation:** progress card driven only by the backend's `AI_STAGES` — one bar segment and
  one list row per real stage, no percentages (CLAUDE.md, AI generation notes).
- **Editor:** breadcrumb + version select + drawer buttons; both side panels collapse (buttons in
  the status bar, keys `[` and `]`, remembered per browser in `stores/ui-store.ts`); the view
  tools float over the viewport as glass groups (`ViewerToolbar`, `role="toolbar"`); selection,
  pointer hints with key caps and model counts sit in the status bar (`ViewerStatus`);
  skeletons while loading; toasts for saved versions, downloads, project create/delete, errors.
- **Drawers** (Modify with AI, Compare, History, Report, New design / spec form) and **auth**
  share `Drawer`, `DrawerHeader`, the kit buttons and fields.
- The disclaimer stays in the footer of every page, in the generation summary, the report and
  on every drawing sheet (CLAUDE.md rule 18).

### 24.4 Tests and screenshots

`components/ui/ui.test.tsx` (kit semantics, toasts, theme toggle and pre-paint script),
`ProjectEditor.test.tsx` ("editor chrome": panel collapse by button and key, floating toolbar
groups and downloads). No existing test was changed except that file's import line. Screenshots
before/after: `docs/visual/ui/`.

### 24.5 Limits

- The floating toolbar wraps to several rows when the viewport is narrow (about 500 px at a
  1024 px window with both panels open); collapsing a panel gives it room.
- Drawers overlay the right part of the viewport (as before) and cover part of the toolbar.
- Dense editor forms (plan edit bar, element edit section, spec form) use the tokens and
  `field-sm` but keep their own layout; they are not rebuilt from kit components one by one.

## 25. Live creation — one canvas, blueprint and construction (2026-11-13)

Scope: a viewer effect only (`apps/web/src/viewer/reveal`, `stores/reveal-store.ts`; the product
flow that feeds it is `features/live/live-creation.ts`). The BuildingModel, `engine/` (still
pure and deterministic), geometry, materials and picking are unchanged: nothing the effect draws
is pickable or carries an `elementId`; meshes keep `{ elementId, part }`. All constants are in
`viewer/render-settings.ts` (`REVEAL`). It replaces the second version of this section (pieces
rising from the element base, then the mesh fading in). Backend side: ai-pipeline.md §6.1.

Everything shown is real: the stage list is the backend's stage, the chips are what the AI's
answer states so far, the house is the laid-out model — exactly the model that is saved.

### 25.1 One canvas (`viewer/ViewerHost.tsx`)

`ViewerHost` renders the 3D viewer once, into an element of its own (a portal), and
`ViewerSlot` moves that element to wherever the layout shows the 3D view: the live stage while
a design is created, the editor's viewport once it is saved. The WebGL context, the camera and
everything on screen survive the change of layout — no reload, no flash. `BuildingViewer`
accepts `scene: null` (the empty site, framed by `REVEAL.waiting.bounds`); `CameraRig` then
holds the waiting view and drops camera requests. The ground disc follows the building only in
whole texture tiles, so the grass does not jump when a model replaces the empty site.

### 25.2 Flow (`reveal/machine.ts`, pure; `features/live/live-creation.ts`)

```
idle --wait(stage)--> gathering --model--> assembling --tick / skip--> done
                          |                     |                        |
                          +------- fail --------+--------- fail ---------+--> collapsing --> idle
```

`flowStep(state, lead)` names the step for the UI and tests:
`waiting → facts → blueprint → construction → built | saved` (and `failed`).

| Step | What the backend reported | Canvas |
|---|---|---|
| waiting | a stage (`wait`), no facts yet | `WaitingGround`: a pale drafting sheet on the ground, a 1 m grid, a slow scanning line; a real stage change is one brighter pass |
| facts | `interim_facts` of the generation (`facts`) | the same; once the floor area is stated the plot outline opens up (`plotFor`: area ÷ storeys, fixed proportion + margin — a display hint, never geometry) |
| blueprint | `preview_model_hash`: the layout stage is done; the client fetched `…/preview` and loaded that model (`model`, `saved: false`) | the sheet fades under the real ground-floor plan, which draws itself in thin accent-blue lines |
| construction | checking / saving still run | §25.4 |
| built | — (construction ended or skipped, not saved yet) | the finished model |
| saved | status `completed` and the version's `model_hash` equals the shown preview's | nothing changes on screen: the building store is **not** reloaded, the camera is not reset, a running construction continues (`saved`); the editor chrome appears around the same canvas |
| failed | status `failed` after the house was shown | the construction stops, the canvas fades out (`REVEAL.fail.fade`), then the previous version (or the empty start view) is back; the panel shows the backend's real error |

- If the generation is saved before the preview could be fetched (the window is only the
  checking + saving time; the client polls every 250 ms from the layout stage on), the stored
  model is loaded and built instead — same screen, `saved` from the start.
- `skip` (§25.7) ends only the animation: `saved` and the stage stay exactly what the backend
  reported; the stage list never marks a stage done early.
- A failure or clarification before any house was shown simply ends the waiting. A stored
  version is never taken away by `fail`.
- With `prefers-reduced-motion` nothing animates: no waiting state, the finished model is
  shown directly when it arrives (and no construction sound plays).
- The summary card and the "Generated" banner appear only after the construction has ended.
- Spec-form generation uses the same flow (`liveFromJob`: the job's stage and
  `preview_model_hash`, `GET /jobs/{id}/preview`); it has no facts.

### 25.3 Construction order and schedule (`reveal/order.ts`, pure)

`constructionOrder(index)` — independent of the order of `model.elements`:

| Per storey (level index, lowest first) | Then, for the whole building |
|---|---|
| floor slab (`ground`/`floor`) → room floors → exterior walls, once around the perimeter (angle of the wall midpoint, from the south-west) → interior walls and partitions → doors and windows (in the order of their host walls, then along the wall) → stairs | roofs → entrance canopy → balcony slabs and railings → furniture → site (paving and fence, then each plant) |

`scheduleConstruction(steps, extents, cfg)`: every element gets `start` (its first slices
appear), `from` (the front leaves its base) and `end` (the front is at its top) with its own
`baseZ`/`topZ` (the bounds of its real geometry). Growth time = height × `growPerMeter`, within
`[minGrow, maxGrow]` = 0.8–2.2 s, so windows, doors, railings, stairs and furniture are visibly
built too. Starts follow the order (never before the step before), staggered by `stageWeight`
with a pause `groupGap` between groups, and overlap: the next wall starts while the one before
still grows. The whole build is fitted into `minDuration + secondsPerElement × elements`, at
most `maxDuration` (6–10 s); the first `lead` seconds belong to the blueprint. The front moves
with `frontEase` (sine in-out: slow off the base, slow onto the top — never linear);
`growthAt` / `frontTime` are the two directions of that mapping.

### 25.4 Growing elements (`reveal/growth.ts`, `reveal/gate.ts`, `RevealLayer`)

- An element that is not complete waits on camera layer 31 (`gateScene`): no camera, shadow
  pass or raycaster sees it; its mesh, materials, `userData` and React props are untouched.
- While it grows, a stand-in is drawn: the element's own geometry with **copies of its real
  materials** (same textures, roughness, glass) clipped by one horizontal plane per element
  (three.js local clipping) that rises from its base to its top — bottom to top for every
  element, slabs included, never sideways. `clipShadows`: the shadow grows with the building.
  When the front is at the top the real mesh takes over, pixel for pixel.
- **The cut is closed.** A back face of a closed solid can only be seen through its open cut,
  so a stencil mask (`maskMaterial`, one stencil value per growing element, drawn after all
  opaque meshes) records exactly the pixels of the section; there the cut surface is drawn
  (`capMaterial`): shaded as a horizontal face in the material's colour, with the depth of the
  cut plane (`gl_FragDepth`, perspective and orthographic). Walls are never hollow or
  see-through, and N8AO sees a solid top. The canvas and the effect composer therefore have a
  stencil buffer.
- A faint line along the growing edge: the material's own albedo, brightened by
  `growth.edgeGain` within `edgeWidth` below the cut, fading out before the element is complete
  (the cut overshoots the top by `overshoot`, so the line leaves the mesh).
- Elements the viewer draws as objects of their own — glTF furniture, the site mesh, plants
  (`revealKey` tags) — grow from a copy of that object with copies of its materials, both sides
  drawn (such meshes need not be closed, so they get no cut surface).
- The clipped shader variants are compiled during the blueprint (one zero-size stand-in per
  material), not in the middle of the build.
- Only what the viewer currently shows takes part (isolated level, layer toggles, site toggle).

### 25.5 Pieces (`reveal/pieces.ts`, pure; `reveal/gpu.ts`)

Pieces exist only at the growing front — never before an element grows, never after, never
"pieces first, then the element".

- **Shape**: thin flat slices of 0.36 × 0.22 × 0.035 m, scaled to the element
  (`perRootArea × √surface`, at least `minScale`). A slice lies flat on the surface: thin axis
  = surface normal, long axis horizontal (level courses on walls and roof slopes; with the
  element's own axis on flat faces), snapped to a running-bond course grid, one per cell.
- **Targets**: `sampleSurfaces` (`reveal/sampling.ts`: the triangles of the geometry the viewer
  draws, chosen by area, seeded PRNG) per element, seeded by `model_hash + element id`. No
  slices on faces that look down, on flat upward faces (floors, slab tops, roof decks: the
  front reaches them all at once — they would only flash; stair treads keep theirs), or on
  glTF furniture and plants (their placeholder box is not their surface).
- **Material**: the real one. Pieces are grouped by library material; each group is one
  instanced mesh drawn with a copy of that `MaterialCache` material (albedo/normal/roughness
  maps, glass), with UVs continuing the surface's meter projection. They receive and cast
  shadows (a patched depth material). No accent tint, no spinning.
- **Motion** (`pieceState`, mirrored in the vertex shader): a slice appears `settle` = 0.3 s
  before the front reaches its height, comes from `approach` = 0.5 m above and outside with an
  ease-out, presses the last `settleDrop` = 2.5 cm into place, and sinks into the surface over
  `absorb` once the front has passed. One time uniform per frame.
- **Budget**: at most `maxPieces` = 16 000 in total; the density adapts (share by area and
  `stageDensity`, at least `minPerItem` per element), the slice size never drops below
  `minScale`. Draw calls: one per library material in use (about 10–15).

### 25.6 Blueprint and camera (`reveal/blueprint.ts`, `reveal/camera.ts`, pure)

The real ground-floor plan: the outline of every wall of the lowest storey, from the model,
drawn wall after wall in construction order as thin accent-blue ribbons with a brighter pen
tip on a pale sheet; it fades to a faint trace while the storey is built and is gone at the end.

`orbitPose(end, progress, REVEAL.camera)`: a slow dolly and orbit (`sweep` rad around the
vertical axis through the target, further out and higher at the start, quintic ease-in-out)
that ends exactly on `end` — the default exterior pose. The target never moves, so the whole
house stays framed. The build leaves the camera's current pose (the waiting view, or wherever a
replay starts) over `blend` seconds. The `changes` mode does not move the camera.

### 25.7 Interaction (`reveal/RevealSurface.tsx`)

The user can inspect the house while it is built: the start of a drag or the wheel hands the
camera over (`holdCamera`: the automatic orbit stops) and the construction keeps running. The
events are only observed in the capture phase, so the same gesture already orbits or zooms;
clicks on the canvas do not select during the build (parts may still be unbuilt). Nothing is
drawn over the canvas during the build (no hint, no button: it should feel like the house is
simply being built); Esc ends the construction at once and shows the finished model.
Waiting for the backend cannot be skipped. A build that runs to its end rests exactly on the
exterior view, unless the user took the camera over — then the camera stays where it is. Each
new construction gives the camera back to the automatic orbit.

### 25.8 When it plays

- AI generation and spec-form generation: the live flow of §25.2.
- After "Apply" in Modify with AI: mode `changes` — only the elements the preview marked as
  changed grow again (`REVEAL.changes.duration`, no blueprint, no camera move).
- Not on opening an existing project, switching versions, saving plan edits or importing the demo,
  and there is no replay control: the construction belongs to a real creation, the viewer is not
  an animation player. (The development hook `window.__buildaiReveal.play()` runs one for
  performance measurements.)

### 25.8a Smoothness (measured on an integrated GPU, Intel UHD, D3D11)

- Shader warm-up (`RevealLayer`): before the clock runs, one hidden stand-in per distinct material
  combination of the elements to build is compiled with `renderer.compileAsync` (on the hidden
  camera layer; compile ignores layers), and the audio device is opened. The clock holds at 0
  meanwhile (the blueprint frame is still), at most `REVEAL.warmup.timeout`. Before: shaders
  compiled on the first frame an element of a new material grew (2.4 s of compile, a 1.4 s
  freeze). After: every long frame falls in the still moment at t = 0; during the build the 95th
  percentile frame is ≈ 21–28 ms and the rare bumps stay under ≈ 60 ms.
- `gl.debug.checkShaderErrors` is on only in development (reading every info log forces a
  synchronous compile).
- Furniture and site objects grow from copies created when they start (not warmed up yet).

### 25.8b Construction sound (`reveal/sound.ts`)

Synthesized with Web Audio (no sound files): each piece laid at a growing front is a short, bright
plastic snap (now and then a double click-clack), tuned on a reference "building blocks"
recording; nothing else (no music, pad or chime). `BuildSoundDriver` (pure) turns the schedule
into cues: denser with more growing elements (capped), pitch rising with the height of the front,
brighter for openings (glass) and lower for roofs; the site (trees, bushes, fence, paths) grows
silently. On/off in the view toolbar, remembered per browser (`buildai.reveal.sound`). Snaps are
skipped while the audio context is still suspended, and a context that cannot be created is not
retried. Constants in `REVEAL.sound`.

### 25.9 Tests

`reveal/construction.test.ts` (order: every element once, independent of input order, storey
by storey, stage order, perimeter, openings after their walls; schedule: order, lead, groups,
growth from the element's own base to its top, minimum growth time, eased front, overlap,
6–10 s, deterministic, changes; pieces: deterministic, budget, slice size, flat on the surface
with a horizontal long axis, one batch per real material, only at the front, settle motion, no
pieces on flat tops / glTF models; blueprint; camera; gate), `reveal/machine.test.ts` (the
flow waiting → facts → blueprint → construction → saved, built-before-saved, skip without
marking anything, failure before/after the house, a stored version is never removed, replay,
seek, reduced motion), `reveal/reveal-ui.test.tsx` (`RevealSurface`: pointer-down, wheel, click,
Esc; the event still reaches the canvas; the fade after a failure; the plot; growth stand-ins:
clipping plane, copied materials, shadow, mask + section with their stencil values, object
growth; the store), `features/live/live-creation.test.tsx` (the project page end to end
against a fake backend: the same canvas node from waiting to the saved version, no reload of
the model, skip, failure after and before the layout, saved-before-preview, reduced motion,
spec-form job mapping), `sampling.test.ts`, `ProjectEditor.test.tsx` ("build animation
controls").

Frames were reviewed in headless Chromium (SwiftShader) with the dev-only
`window.__buildaiReveal.freeze(t)` at 0.5 s steps plus close-ups; see `docs/visual/reveal/`.

### 25.10 Limits

- The laid-out preview is offered only while checking and saving run (usually well under a
  second); when the client misses it, the stored model is built instead.
- The failure fade is a fade of the whole canvas, not of the house alone.
- Cut surfaces are flat-coloured (no texture) and receive no shadow; meshes that are not
  closed (room floors, glTF models) get none.
- At most 255 elements can have a cut surface at the same moment (stencil values); the
  schedule keeps far fewer growing at once.
- A texture that finishes loading while an element grows reaches its stand-in only for pieces
  (`syncMaterial`); a stand-in keeps the maps it was created with (under a second).
- No dust puff at wall bases (optional in the brief; left out rather than done cheaply).
- No frame-rate measurement on a real integrated GPU was possible here (headless software
  rendering only). The effect adds, while it runs, about 10–15 instanced draw calls for the
  pieces and three small draw calls per element that is growing at that moment.
