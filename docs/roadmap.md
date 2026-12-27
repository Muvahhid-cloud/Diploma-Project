# Roadmap

Status: **Accepted (v0.2)** · Each phase ends with a demoable, tested increment. Phases are ordered to prove the riskiest link (spec → geometry → render) **before** investing in AI and polish.

Legend: ☐ not started · ◐ in progress · ☑ done

---

## Phase 0 — Foundations ☑
Goal: everything runs with one command; contracts in place. No building features yet.

- Monorepo scaffold: `apps/web` (Next.js, TS strict, Tailwind), `apps/api` (FastAPI, uv), `packages/schema` (placeholder until Phase 1)
- `docker-compose.yml`: postgres, api, web; `.env.example`; root `package.json` scripts + thin Makefile (`dev`, `test`, `lint`, `typecheck`, `schema`, `migrate`, `seed`)
- Core API: config (pydantic-settings), async DB session, error envelope, health (`/health`, `/health/db`), logging, disclaimer constant
- Alembic baseline; users + refresh_tokens; JWT auth (register/login/refresh/logout)
- Projects CRUD + ownership check
- Web: auth pages, project list, API client with Zod validation, TanStack Query setup, disclaimer footer
- CI (GitHub Actions): lint, type-check, tests, migration up/down against Postgres service, build

**Phase 0 verification checklist** (all must be green before Phase 1):

| Check | How | Result (2026-09-27, Windows dev machine) |
|---|---|---|
| Frontend setup | `pnpm build:web` succeeds; dev server serves `/` | ☑ Next.js 16.3 build OK; pages served |
| Backend setup | API starts; `GET /health` → 200 | ☑ |
| PostgreSQL connection | `GET /health/db` → 200; Alembic `upgrade head` / `downgrade base` succeed | ☑ PostgreSQL 16.2 (embedded via `pnpm db:local`); migration round-trip + model/migration drift tests pass |
| Docker Compose | `docker compose up --build` → db healthy, api healthy, web reachable | ☐ **Not verified** — Docker is not installed on the dev machine. Files written; CI `docker` job builds images |
| Environment configuration | `.env.example` complete; API fails fast with clear error on missing/unsafe vars | ☑ (tests cover async-driver URL, secret length, production guards) |
| Project structure | Matches `docs/architecture.md` §3–§5 | ☑ (domain modules stubbed as packages) |
| Lint / type check | `pnpm lint`, `pnpm typecheck` clean | ☑ ruff, ruff format, import-linter (2 contracts kept), mypy strict, ESLint, tsc |
| Basic tests | `pnpm test` | ☑ API 29 passed · web 13 passed |
| Manual E2E | register → project list → create → editor shell → reload keeps session → sign out → guarded redirect → login returns to `next` | ☑ in browser against local API + DB |
| CI-ready | `.github/workflows/ci.yml` | ☑ written (api / web / docker jobs); ☐ not yet run — no remote configured |
- **Exit**: sign up → create project → see empty editor, in Docker, CI green

## Phase 1 — Hand-authored model → procedural 3D (no AI, no layout) ☑
Goal: prove the highest-risk dependency — BuildingModel → deterministic procedural 3D → interactive viewer — completely independent of AI. **Done 2026-09-27.**

Delivered:

- Canonical Pydantic `BuildingModel` 1.0.0 (`apps/api/app/modules/building`) + invariant validator (`validation.py`) + `GET /api/v1/demo/building-model` (validates before serving)
- Codegen: `pnpm schema` → `packages/schema` (JSON Schema, generated TS types, runtime Zod validator via `z.fromJSONSchema`)
- Demo fixture `data/fixtures/demo-house.model.json` (`pnpm fixtures`): 2 floors, 12 × 10 m, 15 rooms (entrance, staircase, storage, bathroom, kitchen, corridor, living room, dining area; bedrooms 1–3, bathroom, corridor, study, balcony), 21 walls, 13 doors, 21 windows, 3 slabs (incl. stair void and balcony), straight stair, hip roof, 4 railings, 37 furniture items; stable uuid5 ids
- Shared material library `data/materials/library.json`
- TS geometry engine (`apps/web/src/engine`): MeshBuilder, wall joins + panel decomposition, builders for walls, doors, windows, room floors, slabs, stair, roof (flat/gable/hip), railings, furniture placeholders; scene graph with content-keyed geometry reuse; visibility rules; camera presets; selection mapping
- Viewer + editor at `/`: orbit/zoom/pan, 7 camera presets + reset, perspective/orthographic, selection with highlight, model-driven properties panel, floor isolation, layer manager, inspection toggles, section cut, room list

**Completion checklist** (verified 2026-09-27):

| Criterion | Result |
|---|---|
| Two-floor procedural house renders | ☑ (dev + production build) |
| Building comes from BuildingModel | ☑ served by the API, validated by Pydantic + Zod + integrity checks |
| Walls / rooms / doors / windows / floors / stairs / roof / furniture | ☑ all rendered from model elements (rooms as floor finishes) |
| Orbit, zoom, pan, camera reset | ☑ |
| Object selection + highlight + properties panel | ☑ (e.g. W-G01: Exterior wall, 12 m, 2.8 m, 0.3 m, Brick, UUID) |
| Floor isolation | ☑ All / Floor 1 / Floor 2 (lower floors ghosted, camera frames the floor) |
| Layer visibility | ☑ Architecture / Structure / Furniture; future layers registered as planned |
| Interior inspection | ☑ hide roof / exterior walls / furniture, isolate floors, section cut, interior camera |
| No major console errors | ☑ none from app code (one THREE.Clock deprecation warning from R3F internals) |
| Tests / lint / typecheck / production build | ☑ API 60 tests, web 95 tests; ruff, mypy, import-linter, ESLint, tsc clean; `next build` OK |
| Browser smoke test | ☑ dev server and production server |

Known limitations: see [3d-engine.md §15](3d-engine.md). Deferred from the original Phase 1 plan: `BuildingSpecification` Pydantic schema (moved to Phase 2, where it is first used) and storing the fixture as a project version (moved to Phase 2 together with the `project_versions` table).

## Phase 2 — Layout engine (spec → model) ☑
Goal: deterministic geometry from a spec. **Done 2026-09-28.**

Delivered:

- `BuildingSpecification` 1.0.0 (Pydantic, closed vocabularies, no geometry) → generated JSON Schema, TS types and Zod validator (`pnpm schema`); tier-2 spec checks against the rules profile (`rules/spec_checks.py`)
- `BuildingRulesProfile` schema + YAML loader with `extends` (`data/rules-profiles/generic-residential.v1.yaml`) and a model evaluator (`rules/model_checks.py`) whose findings carry `rule_ref`s
- Layout engine `layout@1.0.0` (`modules/layout`): program → levels → skeletons (footprint, bands, stair core) → seeded zoning/subdivision variants → scoring → regions → walls/openings/slabs/stairs/railings/roofs/furniture → validation; stable semantic ids (uuid5 per project namespace); deviations and notes reported (docs/3d-engine.md §16)
- Model validator: reachability of every room from the entrance (doors, open boundaries, stairs)
- `project_versions` + `jobs` tables (Alembic `0002`); generation job (validate → layout in a worker thread → rules findings → new immutable version); demo fixture importable as a version; `ModelSummary`
- API: `POST /projects/{id}/spec/validate`, `POST /projects/{id}/generate` (202 job), `GET /jobs/{id}`, `GET /projects/{id}/versions[/{vid}]`, `POST /projects/{id}/versions/demo`
- Web: project editor renders the current version with the Phase 1 viewer; version selector; "New design" drawer with the spec form (reference presets, rooms, style, garage/balcony/terrace, seed, plot) → real job stages → opens the new version; generation banner; design report (deviations, notes, rules findings with element links, disclaimer)
- 10 reference specs (`data/fixtures/specs`) with golden files (`pnpm golden`); `data/fixtures/generated-house.model.json` rendered by the web engine tests

**Completion checklist** (verified 2026-09-28):

| Criterion | Result |
|---|---|
| Spec schema + tier-1/2 validation | ☑ Pydantic + rules checks; errors carry JSON pointers, suggestions, `rule_ref`s |
| Rules profile `generic-residential@1` | ☑ YAML data; engine and evaluators read every minimum from it |
| Deterministic layout, seeded | ☑ same spec + seed ⇒ identical model JSON (also across `PYTHONHASHSEED`s) |
| Stable semantic ids | ☑ uuid5(project, semantic key); `previous_ids` reuse hook |
| Hypothesis invariants | ☑ 40 random specs: no model errors, all rooms reachable, program present, rooms inside footprint, reproducible |
| 10 reference specs incl. 280 m² 2-storey 4-bed | ☑ valid, reachable, no rules findings, program + GFA ± 3 %; golden files |
| Versions + jobs + polling | ☑ immutable versions, one active job per project, interrupted jobs failed on startup |
| Spec form → generate → render | ☑ verified in the browser (dev and production build): preset → generate → v1 opens; floors, selection/properties, report; 3-storey villa as v2; version switching |
| Tests / lint / typecheck / build | ☑ API 190 tests, web 110 tests; ruff, ruff format, import-linter (2 contracts), mypy strict, ESLint, tsc clean; `next build` OK |

Deferred / changed from the original plan:

- `rules_profiles` DB table → profiles stay versioned files until they become user-editable (docs/database.md)
- "Slicing-tree / squarified treemap" subdivision → a double-loaded-corridor band scheme with tucked service rooms: always reachable, always daylit, simpler to validate; richer plan types later
- Wet-stack zoning around the core, stair headroom checks, accessibility checks: not yet
- Version compare / restore: Phase 5 as planned

## Phase 3 — AI building generation (NL → spec → layout → 3D) ☑
Goal: natural language → validated `BuildingSpecification` → Phase 2 layout engine → `BuildingModel` → Phase 1 viewer. **Done 2026-09-28.** Details: [ai-pipeline.md](ai-pipeline.md).

Delivered:

- `AIProvider` abstraction (one structured-output primitive + `generate_building_specification` / `repair_building_specification`), deterministic `MockAIProvider` (dev/tests/CI/offline, refused in production), `AnthropicProvider` (official SDK, structured outputs, cached system prompt, error mapping; the only module importing the SDK — import-linter contract)
- Versioned prompt modules (`building-generation@1`): vocabulary generated from the spec enums, rules-profile minimums in the project context, explicit priorities, assumptions/conflicts/unsupported requests, clarification policy, prompt-injection quoting
- `SpecificationDraft` output contract; interpreter with Pydantic + rules + form-field validation, **one** repair call, never accepting invalid output; repair changes to the program reported
- `POST /ai/generate-building`, `GET /ai/generations/{id}`, `GET /projects/{id}/generations`; background generation with real stages; auth, ownership, prompt limits, hourly rate limit, one active generation per project; distinct failure codes with user-safe messages
- Shared `generation.pipeline.layout_and_save` (spec-form job and AI use the same layout → validation → rules → version step); AI versions carry prompt, spec, seed, rules profile, engine version and generation provenance
- `ai_generations` + `ai_runs` tables (Alembic `0003`); structured generation log line (no secrets; prompt text only when enabled)
- `ProjectContext` builder and read-only, ownership-scoped AI tools (Phase 5 preparation)
- Generated web contracts for the AI API (`pnpm schema` → `ai-generation.schema.json`, TS types, Zod validators)
- Web: AI generator on the projects dashboard (examples, optional structured details, "Generate 3D building") → editor opens with real-stage progress → the building appears; clarification questions; failures with reasons; generation summary over the 3D view (requested vs generated, warnings, assumptions, provider); history drawer; "New design" drawer with AI / specification-form tabs; design report shows the request, assumptions and AI provenance

**Completion checklist** (verified 2026-09-28, Windows dev machine, `AI_PROVIDER=mock`):

| Criterion | Result |
|---|---|
| BuildingSpecification exists and is validated | ☑ spec 1.0.0 (unchanged) — Pydantic tier 1 + rules tier 2 + form fields |
| AIProvider abstraction / MockAIProvider | ☑ |
| AnthropicProvider with environment configuration | ☑ implemented and unit-tested against a fake SDK client; settings fail fast without key/model. ☐ **not live-tested** — no project Anthropic credentials configured (`tests/ai/test_live_anthropic.py`, `RUN_LIVE_AI_TESTS=true`) |
| OpenRouterProvider (OpenAI-compatible adapter, 2026-09-29) | ☑ `AI_PROVIDER=openrouter`, `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`; unit-tested against a mocked HTTP transport. ☑ **live-tested once** with `anthropic/claude-opus-5.5`: strict structured outputs rejected the full schema ("compiled grammar is too large", free 400) → schema-in-prompt fallback; 1 call, no repair, 2 floors, 222.3 m² (asked 220), 3 bedrooms, 2 bathrooms, 1 WC, 2-car garage, no geometry or rules findings |
| NL generation endpoint; schema validation; invalid output rejected/repaired | ☑ |
| Spec passes building rules → layout engine → valid BuildingModel → version | ☑ demo prompt: 2 floors, 279.7 m² (asked 280), 4 bedrooms, 3 bathrooms, 2-car garage, balcony, all checks met, no rules findings |
| Existing 3D engine displays it; rotate, zoom, select, floors, properties | ☑ verified in the browser (dev and production build) |
| Summary, warnings, assumptions displayed | ☑ summary card + design report |
| Generation history stored | ☑ `ai_generations` / `ai_runs`; history drawer |
| Authentication / ownership | ☑ 401 / 404 tests |
| Mock pipeline in CI; unit/integration tests | ☑ API 285 passed + 1 live test skipped, web 126 passed |
| Lint / type checks / import boundaries / production build | ☑ ruff, ruff format, import-linter (3 contracts), mypy strict, ESLint, tsc; `next build` OK |
| No major console errors; browser E2E | ☑ dashboard prompt → editor → v1 rendered; clarification → v2; infeasible request → failure with reasons; history; report |

Deferred / changed from the original plan:

- Spec review step before generating (form with highlighted assumptions) → replaced by the post-generation summary with assumptions and requested-vs-delivered checks; the specification form remains available for precise edits
- Eval suite (~50 prompts) and `pnpm eval` → not yet; the mock prompts are parametrized tests and the live test covers the demo prompt
- OpenAI-compatible adapter → later
- "Exit: eval pass rate ≥ 90 %" → pending the eval suite and live credentials

## Phase 3.5 — Architectural knowledge & real template system ◐
Goal: ground the AI and the deterministic engines in structured, versioned, source-attributed architectural knowledge, without changing Phase 1–3 behaviour until a step deliberately does. Details: [knowledge.md](knowledge.md). Steps keep this order; each is reviewed before the next starts.

| Step | Scope | Status |
|---|---|---|
| K1 — Knowledge Foundation | pure `modules/catalog`; provenance/source model; knowledge-item, ontology, glossary, drawing-profile and region-profile schemas; loader, registry, integrity, hash lock; `core@1` pack; Georgievsky 2004 source record and `spds-georgievsky-2004@1` pack (`spds@1` drawing profile); `generic@1` region profile | ☑ 2026-09-28 |
| K2 — Families, Types, Assemblies | family/type/assembly/role-mapping records + integrity; generic type pack (draft, migrated `LayoutConfig` defaults); gated resolver; rules checks for types; BuildingModel 1.1.0 (`type_ref`, type/assembly snapshots, ceiling ref) with upgrade-on-read; layout `TypeSet`; properties panel type section | ☑ 2026-09-28 (branch, awaiting review) |
| K2.5 — Architectural Geometry & Placement | geometric invariants (hosting, opening placement, walls, room boundaries vs walls, relationships, levels, stairs vs slabs, roofs vs supports, type fit) with a constraint catalog and machine-readable findings; derived coordination axes; constraint-aware layout (door fit before the search, stair lanes in the search, shared opening placement, validation of every candidate); layout@1.2.0 | ☑ 2026-09-29 (on main) |
| K3 — Design Systems + expressive design intent | design-system records (4 editorial drafts: modern-minimal, contemporary-warm, classic-brick, scandinavian-timber) with integrity and gated resolution; spec 1.1.0 design intent (facade color, facade-specific window emphasis, room orientation, design system); BuildingModel 1.2.0 design record, wall display colors, window size classes; deterministic precedence and facade model; layout@1.3.0 integration; design checks in validate_model; renderer color keys; form controls; prompt @2 | ☑ merged into `main` 2026-10-26 (systems stay draft) |
| Design Intelligence V1 (inserted 2026-10-26) | spec 1.2.0 (priorities, permissible area ranges, separate_from, requirement traces with MUST/SHOULD, origin and quote); `buildai-layout-patterns@1` (6 editorial draft patterns, soft heuristics, reported with status); pattern-guided search; every valid built candidate evaluated (`building/evaluation.py`), MUST requirements hard, bounded repair, `LAYOUT_REQUIREMENTS_UNMET`; interpreter intent parsing; prompt @3; layout@1.4.0; 12-case quality benchmark | ☑ 2026-10-26 (merged to `main` 2026-11-02, Diploma-Project PR #2) |
| Design Intelligence V1.1 — L-shaped plans (2026-10-26) | single-storey L footprint (main bar + bedroom wing with a garden-side gallery): skeletons, wing band, 7-wall envelope, wall-based facade segments, L slab/roofs, inside-corner renderer join; `design.footprint_shape` (MUST/SHOULD) and pattern-suggested L competing on the evaluation; footprint measured on the model and reported; reference spec 11 + web fixture; 6 benchmark cases; layout@1.5.0, prompt @4 | ☑ 2026-10-26 (merged to `main` 2026-11-02, Diploma-Project PR #2) |
| K4 — Templates | real building configurations (programme, relationships, circulation, structural concept, constraints, layout hints); needs sources beyond the drafting handbook | ☐ |
| K5 — Knowledge API and Units | read-only catalog API; imperial display/input conversion over SI internals | ☐ |
| K6 — Optional Structural Elements | structural element types (foundations, columns, beams, lintels) | ☐ |

**K1 completion checklist** (verified 2026-09-28):

| Criterion | Result |
|---|---|
| Pure catalog module, import boundaries | ☑ `app.modules.catalog` in the domain-purity contract; catalog depends only on `building`; contract "no module consumes the catalog yet" |
| Provenance on every object; lifecycle | ☑ 83 book items `extracted`, 6 `needs_verification`, none reviewed/approved; `approved_items()` is empty |
| Georgievsky 2004 scoped, not global | ☑ `drawing_convention_profile` pack (`spds`); `core` may cite it only for existence; the default region does not include it |
| Integrity + hash lock | ☑ the loader refuses stale/missing locks and every integrity violation (tested per rule) |
| Phase 1–3 unchanged | ☑ golden files, fixtures and `packages/schema` regenerate byte-identically; no engine, prompt or schema change |

**K2 completion checklist** (verified 2026-09-28):

| Criterion | Result |
|---|---|
| BuildingModel 1.1.0 + validation | ☑ type/assembly snapshots, `type_ref`, `ceiling_assembly_ref`; checks for unknown/mismatched refs, fixed-parameter mismatch, assembly thickness, unused snapshots |
| Upgrade-on-read | ☑ one `load_model` path (versions, AI tools, demo); pure + idempotent; legacy rows served as 1.1.0, row and hash untouched; frozen 1.0.0 fixtures |
| Catalog components + generic pack | ☑ 7 families, 20 types, 7 assemblies, 1 mapping — all `draft`; equal to `LayoutConfig` (test) |
| Gated, deterministic resolution | ☑ approved-only; unapproved derived knowledge blocks a type; draft repository ⇒ no type set |
| Rules separate from types | ☑ types below profile minimums refused with `rule_ref`, never resized |
| Geometry preserved | ☑ geometry fingerprints of all 10 reference specs unchanged, typed and untyped; web scene hash unchanged |
| Book-derived types | ☑ none added; a GOST window type stays blocked until its K1 item is approved (tested) |

**K2.5 checklist** (verified 2026-09-29, branch):

| Criterion | Result |
|---|---|
| Geometry separate from knowledge, rules and intent | ☑ `building/constraints.py` catalog; no knowledge consumed; no dimensional requirement added; rules untouched |
| Findings: what / where / why / which constraint | ☑ `Issue.constraint`, `related_ids`, `measure` (additive); computed on read; report panel group |
| Constraint-aware generation | ☑ door fit before the search, stair-lane constraint in the search, shared placement arithmetic, every candidate validated |
| Defects found in layout@1.1.0 | ☑ fixed: stair flights cut into facade walls (reference specs 05, 06, 09); storeys < 2.6 m with sliding doors failed as LAYOUT_INVALID |
| Geometry regression | ☑ 7/10 reference fingerprints unchanged; 05/06/09 changed deliberately; typed = untyped; demo and 1.0.0 fixtures valid |
| Determinism | ☑ same input ⇒ same model; two `PYTHONHASHSEED`s; seeds of unaffected skeletons unchanged |

**K3 checklist** (verified 2026-09-29, branch `phase-3.5-k3-design-systems`):

| Criterion | Result |
|---|---|
| Design systems in the catalog | ☑ `DesignSystemRecord` + integrity (allow-lists, defaults, palette, materials, mapping, approved dependencies); 4 editorial, region-neutral systems, all **draft**; gated resolution to snapshots; nothing approved |
| Expressive intent in the spec (1.1.0, additive) | ☑ `design.facade_color`, `design.windows` (emphasis, preferred/excluded facades), `rooms[].faces`, `style.design_system`; 1.0.0 specs unchanged |
| Color vs material | ☑ display color on the wall face (`finish_right_color`), material unchanged; renderer draws the library preset in that color |
| Facade model | ☑ derived from wall normals (street = −y = front); one synonym table for prompt and mock |
| Intent changes the generated model | ☑ per-facade window size classes, preferred facades glazed first, excluded facades standard only; rooms facing front/rear; `design_checks` in `validate_model` |
| Backward compatibility | ☑ all 10 reference geometry fingerprints equal to main; 1.0.0 and frozen 1.1.0 models upgrade on read; BuildingModel 1.2.0 |
| Live OpenRouter test (Claude Opus 5.5, one call) | ☑ yellow facade on all 11 exterior walls; 3 panoramic windows, all on the rear; front: standard only; living + dining on the rear; no K2.5, design or rules findings; 1 call, no repair |

## Phase 3.6 — Plan drawings & plan editing ◐
Goal: the design is presented, reviewed and adjusted as a professional floor-plan drawing (чертёж) before it is accepted and shown in 3D. Inserted 2026-10-26 ahead of K4 (decision 18). The drawing is a second rendering of the BuildingModel, never a source of truth. Details: [3d-engine.md §19–§20](3d-engine.md).

User workflow (decision 19): **describe with AI → 2D plan → select and edit rooms, walls, doors, windows (validated, undo/redo) → accept → the same BuildingModel in 3D** — no second AI call and no independent layout after the edits.

| Step | Scope | Status |
|---|---|---|
| D1 — Plan drawing & downloads | pure drawing builder + SVG renderer (wall poché, openings with swings, windows, stairs, furniture, hatched terraces, room names and areas, dimension chains); A3 sheet (title, scale, north arrow, scale bar, title block, disclaimer); 3D / Floor plan switch with zoom, pan and selection; PDF (all floors, vector), SVG and PNG downloads | ☑ 2026-10-26 (merged to `main` 2026-11-02, Diploma-Project PR #2) |
| D2 — Editable 2D floor plan | typed `building/operations` applied and validated by the API (preview + save as a new version), client session with undo/redo, edits on the plan. Increments: **D2.1 move wall** (live preview, connected walls and rooms, validation) ☑ → **D2.2 resize room** (side handles; moves the interior walls of that side) ☑ → **D2.3 move / add / remove doors and windows** ☑ → **D2.4 resize doors/windows, remove interior walls (open or merge rooms), rename / change room type** ☑ | ☑ 2026-10-28 D2.1–D2.4 (merged to `main` 2026-11-02, Diploma-Project PR #2) |
| D2.5 Envelope editing (inserted 2026-11-01) | exterior walls move as whole facades on every storey (slabs, hip/gable/flat roofs with overhangs and parapets, balconies, terraces and the canopy follow; rooms change area; openings stay host-relative), `set_wall_thickness` (interior, or the whole facade) within the rules profile's new `walls` limits, `set_wall_finish` (library materials, either face), `set_wall_height` (non-structural walls only); plan drag of facades with the live footprint and a dashed roof outline, Thickness / Finish / Height in the properties panel. Details: [building-model.md §5.6](building-model.md), [3d-engine.md §20](3d-engine.md) | ☑ 2026-11-01 (merged to `main` 2026-11-02, Diploma-Project PR #2); refused with reasons: facades a garage or wing continues or joins (L/T inner corners), thickness of balconied facades, stair openings cut by a facade |
| D3 — Accept → 3D | a generated design opens in the plan view as a draft; "Accept design" marks the edited version accepted and opens the same model in 3D (version status column) | ☐ |
| V1 — Visual quality (step 1, inserted 2026-10-31) | 3D viewer look only — no BuildingModel, layout, golden-file, API or plan-drawing change: local HDRI image-based lighting, ACES Filmic tone mapping, soft PCF sun shadows + contact shadows, optional N8AO ambient occlusion + SMAA (“Effects” toggle), PBR texture slots (albedo/normal/roughness + real-world tile size) in the material library through `MaterialCache` with the flat colour as fallback, UVs in meters (roof slopes level along the eave, engine@2), reflective tinted glass, glazing beads and reveal linings on windows, textured site ground, neutral gradient sky, toggleable grid. Details: [3d-engine.md §21](3d-engine.md) | ☑ 2026-11-01 (merged, PR 1): pipeline done; nine CC0 Poly Haven 1K texture sets + 1K `.hdr` shipped (≈ 17 MB, `data/materials/ASSETS.md`); texture scale checked in the browser on walls, roof and floors |
| V2 — Furniture and site (inserted 2026-11-01) | viewer only, no BuildingModel/layout/golden/API/plan change: V1 review fixes (exterior-wall windows set near the facade so interior reveals are plaster; soffit bounce light; ceiling question answered — floor isolation, ceilings not modelled); CC0 Poly Haven glTF furniture (meshopt + WebP) fitted to each element's width × depth × height with the placeholder as pick proxy and fallback; deterministic site (path to the entrance, driveway to the garage, trees, shrubs, street fence) derived from the model, "Site" toggle. Details: [3d-engine.md §22](3d-engine.md) | ☑ 2026-11-01 (merged, PR 2); bed, wardrobe, TV unit, kitchen and sanitary kinds stay boxes (no suitable CC0 model) |
| V3 — Architectural design quality (inserted 2026-11-01) | roofs: gable-end infill, facade parapets with coping, fascia/soffit trim, flat roofs in a gravel membrane (roof type still from the spec / design system); facade zoning per architectural style (plinth storey, garage accent cladding, timber facades as boards; never with a requested colour); upper-storey windows on the axes of the windows below where they fit; entrance canopy over the front door (BuildingModel 1.3.0, `slab_kind: canopy`, constraint `slab.canopy`, dashed on the plan); layout@1.8.0, engine@4. Details: [3d-engine.md §16.13, §23](3d-engine.md) | ☑ 2026-11-01 (merged to `main` 2026-11-02, Diploma-Project PR #2); next: facade grid in the planner, recessed porch, zoning in design-system records |
| V4 — Facade grid (inserted 2026-11-01) | storeys share a facade grid: room partitions snap to the other storeys' partitions within 1.2 m (minimums and permitted areas kept; ground floor re-laid on the upper grid), windows placed top storey first on shared axes, rhythm windows under upper axes, garden doors under an upper window; upper windows on a window below 41/84 → 58/86 (specs 01, 04–09); benchmark unchanged; layout@1.9.0. Details: [3d-engine.md §16.14](3d-engine.md) | ☑ 2026-11-01 (merged to `main` 2026-11-02, Diploma-Project PR #2); next: per-facade bay grid before rooms, stair windows on the core axis |
| V5 — Bay grid (inserted 2026-11-01) | equal bays per facade line (3.0–4.2 m, LayoutConfig), windows on bay axes with one width per facade and storey; the chosen design re-laid on whole bays where minimums, area ranges and MUSTs hold and the design score does not drop; side facades of habitable rooms in the bay rhythm (not on excluded facades, not with a privacy priority); windows on a bay axis 8/149 → 71/181, upper windows on a window below 58/86 → 75/105 (01, 04–09); benchmark unchanged; layout@1.11.0. Details: [3d-engine.md §16.15](3d-engine.md) | ☑ 2026-11-01 (merged to `main` 2026-11-02, Diploma-Project PR #2); next: bay-aware search, circulation windows on bays, cluster cleanup |
| V6 — Window consistency (inserted 2026-11-01) | no two windows of one room in one bay (merged on the bay axis or the extra dropped, glazing kept; same-room pairs 26 → 0); one main window width per wall and storey (habitable widths per wall 1.52 → 1.20); stair, hall and corridor windows on bay axes; one window head per storey (3.0 → 1.08); benchmark unchanged; layout@1.14.0. Details: [3d-engine.md §16.16](3d-engine.md) | ☑ 2026-11-01 (merged to `main` 2026-11-02, Diploma-Project PR #2); next: service width snapping, pairs of different rooms |
| V7 — Bay-aware rooms (inserted 2026-11-01) | step 1 done: service windows at the facade's main width, windows of two rooms in one bay separated (3 → 1), upper stair windows stacked (04), widths per facade and storey 2.03 → 1.85, stacked upper windows 70 %; layout@1.15.0. Step 2 (rooms sized to whole bays in the search) tried and not adopted: twins on bay lines never win the design evaluation (23 → 24/162 partitions on bay lines even with a score tolerance) — needs bay-multiple skeletons and integer-bay band subdivision. Details: [3d-engine.md §16.17](3d-engine.md) | ☑ 2026-11-01 (merged to `main` 2026-11-02, Diploma-Project PR #2); next: bay-multiple skeletons, integer-bay bands |
| UI — Web app redesign (inserted 2026-11-10) | presentation only (apps/web): design tokens with light and dark themes (header toggle, default = system), self-hosted Inter, lucide icons, component kit in `src/components/ui`, new landing hero, generation card on the real stages, editor with collapsible panels, floating glass view toolbar, status bar with key hints, skeletons and toasts; drawers, spec form and auth in the same style; no feature, backend, schema or engine change. Details: [3d-engine.md §24](3d-engine.md) | ◐ 2026-11-10 (branch `ui-redesign`, awaiting review) |
| Build reveal (inserted 2026-11-11) | viewer effect only: a calm blueprint state in the canvas area while a design is generated (ground grid, scanning line, real stage labels), then the construction assembly — the ground-floor plan draws itself and the model assembles from small instanced pieces in construction order (storey by storey; pieces rise from the base of their own element; seeded by the model hash), each real mesh fading in when its pieces have landed, with a slow camera orbit ending on the exterior view; any interaction or Esc skips, "Replay build animation" in the toolbar, off with reduced motion; only the changed elements re-assemble after Apply in Modify with AI; floating toolbar no longer cut off by an open drawer. Details: [3d-engine.md §25](3d-engine.md) | ◐ 2026-11-11 (branch `construction-reveal`, awaiting review; replaces the particle version of `generation-reveal`) |
| D4 — DXF export | the drawing as DXF for CAD tools | ☐ optional |

**D1 checklist** (verified 2026-10-26, Windows dev machine):

| Criterion | Result |
|---|---|
| Drawing derived from the model only | ☑ no API, schema or stored-data change; every group maps to one element; areas from the model |
| Walls, openings, door swings, windows, stairs, furniture, terraces, labels, dimensions | ☑ demo, generated 2-storey, L and T fixtures (rendered and inspected) |
| One renderer for screen and files | ☑ on-screen plan, SVG, PNG and PDF use the same SVG markup |
| Interactive plan view | ☑ 3D / plan switch, floors, zoom, pan, click-select shared with 3D and the properties panel, furniture layer; phone width |
| Downloads | ☑ in the browser: PDF (2 vector A3 pages for the 2-storey demo, room names, areas and dimensions as text), SVG, PNG (150 dpi) |
| Project editor | ☑ signed in (demo account): v2 of the L reference project as plan; the SVG title block carries the project name and version |
| Deferred (2026-10-26) | PDF text with Cyrillic/Kazakh characters (3d-engine.md §19.7): drawings stay English in this milestone |

**D2.1 checklist — move wall** (verified 2026-10-26, Windows dev machine):

| Criterion | Result |
|---|---|
| Typed operation, pure applier | ☑ `building/operations`: `MoveWall {wall_id, offset_m}`; joined walls stretch, a step wall closes a broken line, room boundaries and areas follow, openings keep their plan position, furniture against the wall follows, `bounds`/`adjacent_to` recomputed; deterministic (replay = same model) |
| Never an inconsistent model | ☑ the result passes the schema, `validate_model` and the rules profile, or the edit is refused: no new model error, no new rules finding, no corridor/hall squeezed below the corridor minimum; refusals name the reason (e.g. "Corridor would get a passage narrower than the 1.0 m corridor minimum") |
| Exterior walls | ☑ refused with a reason (footprint, slabs and roof are not edited yet) |
| Live preview | ☑ every 5 cm snap while dragging is checked by the server; green / red outline and the reason; release applies only a valid move |
| Undo / redo / discard / save | ☑ client session (cursor into the operation list, Ctrl+Z / Ctrl+Shift+Z); "Save version" stores v(n+1) with source `manual`, parent and operations; base version unchanged |
| Areas and dimensions | ☑ room labels, dimension chains and downloads (SVG/PNG/PDF) show the edited model |
| 3D | ☑ the edited model is the one the 3D view renders (no second generation) |
| Not yet | openings, exterior walls; drafts survive only in the tab (no `drafts` table) |

**D2.2 checklist — resize room** (verified 2026-10-27, Windows dev machine):

| Criterion | Result |
|---|---|
| Typed operation reusing D2.1 | ☑ `ResizeRoom {room_id, edge, delta_m}` (+ = outwards) becomes `move_wall` on every interior wall along that side, so neighbours, joined walls, step walls, openings, furniture and relationships follow and the same validation applies |
| Shared walls | ☑ the neighbour on the other side of the wall gives up exactly what the room gains (level floor area conserved; Hypothesis property over every side of 4 fixtures) |
| Minimums, corridors, requirements | ☑ refused: rules-profile minimums (e.g. clear width), corridor pinch, and — new for all edits — a MUST requirement of the version's spec that the base met (`EDIT_REQUIREMENT_UNMET`); a broken SHOULD becomes a warning |
| Doors, windows, stairs | ☑ openings in the moved wall move with it; an opening pushed off or into a junction, a wall cutting a stair → refused with the element named |
| Sides that cannot move | ☑ exterior walls, open (wall-less) boundaries and partly-open sides are refused with the reason; grey handles in the plan |
| Live preview | ☑ dragging a side handle: green/red outline, "Kitchen · west side +0.30 m · 29.4 m² (was 27.6) · 4.90 × 6.00 m" |
| Keyboard, snapping, undo/redo/discard/save | ☑ 5 cm snap, arrows / Shift-arrows on the chosen side, Enlarge/Shrink with a distance; session as D2.1 |
| One model everywhere | ☑ plan, properties panel, 3D and SVG/PNG/PDF show the resized room |
| Not yet | open boundaries (open-plan rooms), exterior walls, sides that are partly walls |

**D2.3 checklist — doors and windows** (verified 2026-10-27, Windows dev machine, project "D2 plan edit test" v4 → v5):

| Criterion | Result |
|---|---|
| Typed operations | ☑ `move_opening`, `add_opening`, `remove_element` (doors/windows) in `building/operations/openings.py`, through the same preview/save pipeline (docs/building-model.md §5.3) |
| Move | ☑ drag along the wall or onto another wall of the level, Position field, ← → / arrow keys (5 cm, Shift 25 cm); id, kind and size kept; a door's rooms recomputed |
| Add | ☑ "+ Door" / "+ Window": kind (interior / entrance / sliding door; casement / fixed / sliding / panoramic window), width, height, sill; hover a wall for the checked outline, click to place; sized like the model's own openings by default |
| Remove | ☑ Remove / Delete; the wall closes in the plan and in 3D |
| Refusals, model unchanged | ☑ past the wall end, over another opening, into a joining wall, taller than the wall, a window or entrance/sliding door in an interior wall, another floor, a door with a sill, under the profile's `openings.min_clearance_m` (0.1 m) to a corner / wall end / next opening, profile minimum sizes, a room cut off (`ROOM_UNREACHABLE`), the last entrance door, a habitable room left without a window |
| Live preview | ☑ green / red outline over the wall, "W-G05 · 2.80 m from its start · −0.30 m to its end · … would reach past the end of W-G05 (the wall is 3.40 m long …)" |
| Undo / redo / discard / save / reload | ☑ session as D2.1; v5 = "Plan edits on v4 (3 changes)", parent v4, v4 byte-identical; after a reload the plan and the real three.js meshes match v5 (rays through the new window hit its frame and glass, at the removed window and the door's old place the closed wall) |
| One model everywhere | ☑ plan, properties panel, 3D, element counts and SVG/PNG/PDF sheets from the stored model |
| Not yet | changing an opening's kind after placing it (remove and add again), garage doors in the add panel, flipping a door's swing; sizes and wall removal came with D2.4 |

**D2.4 checklist — opening sizes, wall removal, room names and types** (2026-10-28, Windows dev machine):

| Criterion | Result |
|---|---|
| Typed operations | ☑ `resize_opening`, `remove_wall {merge_rooms}`, `rename_room`, `set_room_type` through the same preview/save pipeline (docs/building-model.md §5.4) |
| Resize doors and windows | ☑ Width / Height / Sill fields in the properties panel and end grips on the plan; identity, host, kind, sill (unless changed) and a door's rooms kept; centre kept when only the size changes |
| Remove interior walls | ☑ open the rooms into each other, or merge two rooms into one (union outline, area recomputed, references moved to the merged room); the wall's doors go with it |
| Rooms | ☑ rename (unique, trimmed) and change type (zone follows; the new type's rules apply) |
| Refusals, model unchanged | ☑ beyond the wall, taller than the wall, over another opening, into a junction, under the clearance or profile minimums, upper-floor sill without guard, glazing ratio; exterior walls, walls with walls joining their middle, walls of bathrooms/WCs/garages, stair-opening edges, merges leaving a wall inside; fixed room types, duplicate names; MUST requirements and spec rooms (`EDIT_PROGRAM_CHANGED` / `EDIT_REQUIREMENT_UNMET`) |
| Add walls | ☑ "+ Wall": divide a room with a north–south or east–west interior wall through a clicked point, with an optional door and the new room's type (`add_wall`, docs/building-model.md §5.5) |
| Not yet | finishes do not follow a type change (a bathroom made from a bedroom keeps parquet); removing walls that other walls join in the middle; free-standing or diagonal walls, walls that cross several rooms; changing an opening's kind |

## Phase 4 — Quantities & preliminary cost — removed from the active roadmap (decision 20, 2026-11-02)

Not planned for now: material quantities, cost estimation, KZT pricing catalogs and cost per m² are not developed. The original scope is kept below for reference; phase numbers are not changed.

- Material library (YAML → DB); item-code vocabulary
- Takeoff: walls net of openings (area/volume/blocks), slabs (concrete m³, rebar kg estimate), roof, finishes by room, doors/windows counts & areas, stairs
- Cost catalogs (seed 1 demo catalog), estimate with overhead/contingency/tax, category breakdown, unmapped-item warnings
- UI: quantities table (click line → highlight elements), cost summary + breakdown chart, cost/m²
- **Exit**: hand-verified quantities on fixture house within 1 %; estimate reproducible from stored catalog

## Phase 5 — NL modification & versioning ◐

AI-assisted modification and version comparison (docs/ai-pipeline.md §11, docs/building-model.md §5.7), 2026-11-02, branch `feature/ai-modification`:

| Criterion | Result |
|---|---|
| NL request → structured, validated plan | ☑ `ModificationDraft` (structured output, Pydantic + reference check, ≤ 1 repair), prompt `building-modification@1`, offline mock for dev/tests |
| Reuse D2 operations | ☑ only `resize_room`, `add_opening`, `remove_element`, `resize_opening`, `rename_room`, `set_room_type`, `remove_wall`; no new operation types |
| Several changes per request | ☑ resolved in order on the model the earlier ones produce |
| Ambiguity → question, never a guess | ☑ room, direction, amount, side, opening, merge; exterior facade moves need an explicit yes |
| Unsupported / impossible changes explained | ☑ `unsupported` entries and refusals with the editor's reason; nothing dropped silently |
| Candidate validated before saving | ☑ `evaluate_edits` (invariants, rules profile, circulation, reachability, MUST requirements) |
| 2D + 3D preview, measured summary | ☑ candidate loaded in the viewer, changed elements amber in plan and 3D, `diff_models` lines |
| Apply / discard / undo | ☑ apply = edit save (`source ai_modification`, request stored); undo = restore as a new version |
| Compare versions | ☑ `GET /projects/{id}/compare`, Compare drawer, changed elements highlighted |
| Not yet | async job + ai_runs records for modifications, per-user rate limit, adding/splitting walls and facade thickness via AI, quantity/cost deltas (Phase 4 removed) |

Original scope:
- Operations engine (apply, inverse, derived regeneration, locks)
- ModificationPlan AI pipeline with ModelSummary refs
- Drafts, commit, restore, branch
- Compare view: element diff coloring in 3D + quantity/cost deltas
- **Exit**: "make the kitchen 2 m wider and add a window to the master bedroom" → preview diff → accept → v2 with updated cost; compare v1/v2

## Floor-plan import (inserted 2026-11-15) ◐

Upload a 2D floor plan → recognised walls, doors, windows, rooms → BuildingModel version → 3D
(docs/plan-import.md, ADR-017). Geometry from a deterministic recognizer, never from an AI.

| Step | Content | Status |
|---|---|---|
| I1 | DXF (CAD) import: recognizer, builder, DXF adapter (ezdxf), API (preview / import), web "From a drawing" with plan preview and construction | ☑ 2026-11-15 |
| I2 | Image/PDF plans: AI reading → deterministic fitter (decision 21) | ☑ 2026-11-15 |
| I3 | Scans and photos | ☐ |
| I4 | Several floors (one drawing per level), stairs | ☐ |

## Phase 6 — MEP layers ☐
- Plumbing (fixtures, stack, drain/supply routing), electrical (board, outlets, lights, switches, circuits), HVAC (split or ducted)
- Systems, discipline palette, x-ray, isolate/trace system
- MEP quantities (pipe length by diameter, cable length, duct area) and cost
- **Exit**: toggle each discipline; trace a fixture to its source; MEP lines appear in estimate

## Phase 7 — Analysis & reports ☐
- Deterministic design metrics (net/gross, WWR per façade, cost/m², room compliance)
- AI analysis (findings linked to elements)
- Report: HTML (Jinja2) → PDF (WeasyPrint) with plan snapshots, 3D views (client-captured), spec, quantities, cost, assumptions, disclaimers
- **Exit**: one-click PDF report for any version

## Phase 8 — Hardening & beta ☐
- Walk mode, measurements; performance work (BatchedMesh, worker builds) (plan view: Phase 3.6)
- Rate limits/budgets, observability (structured logs, error tracking), backups
- Security review, accessibility pass, onboarding/demo project
- **Exit**: closed beta

## Shell-first from pictures (decision 25, planned 2026-12-22)

The house is read from the picture as its outside shell first; the rooms are fitted into it.
Each step is usable on its own and measured on the picture test set.

| # | Step | Content | Status |
|---|---|---|---|
| S1 | Shell language + builder | `BuildingSpecification.shell`: volumes (position, size, storeys, roof per volume: type, pitch, ridge, overhang), attached parts (roof bands / skirts, porches, balconies, garage door), skins and window patterns per face; deterministic builder: volumes -> storey outlines, exterior walls, slabs, roofs (joins between roofs), validated; shown as the outside shell before rooms | ☑ 2026-12-22 |
| S2 | Shell reading | sheet reading and the text prompt answer with a shell (every view, the aerial view for roofs); seen / estimated / guessed per part; one known size (optional) scales it | ◐ 2026-12-23 |
| S3 | Rooms inside any outline | a planner for any rectilinear storey outline (not only rect / L / T): zones, corridor, stair, rooms on the requested program, reaching every room; the existing engine stays for plain rectangles. Done for one and two storeys, with a straight or half-turn stair (3d-engine.md §16.28); open: three storeys, balconies | ◐ 2026-12-24 |
| S4 | Openings from the picture | windows and doors placed where the picture shows them on each facade (fractions of the facade), adjusted only for the rooms behind | ◐ 2026-12-23 |
| S5 | Render and compare | render the shell from the picture's camera angle; a deterministic silhouette / edge score; the AI corrects the shell, kept only when the score rises (2–3 rounds) | ◐ 2026-12-23 |
| S6 | Fidelity test set | the user's pictures with checklists and the score, run after every step (manual, paid AI) | ◐ tooling 2026-12-23 |

Continued from the N4 work above: roof per volume, porches, covered balconies, base band, gable
cladding, projections and the integrated garage become shell parts. Still open from that list:
ground-floor roof band (part of S1), roof windows / dormers, a hipped garage.

**S1 done (2026-12-22, `shell@1`, spec 1.6.0, BuildingModel 1.6.0; docs/3d-engine.md §16.27):**
`shell.volumes` (position, size, storeys, base storey, roof, garage), `bands` (roof bands),
`faces` (skin + opening pattern per volume, facade and storey), `entrance`; the deterministic
builder in `layout/shell.py` (walls split per box, slabs, one roof per exposed box rectangle with
abut / join rules, cross-gable joins, a hip with a gable end against the house = the hipped
garage, merged flat roofs, roof bands, entrance / garage / inside doors, windows per pattern),
open floors with a straight stair until S3; the porch, frames, base band and gable cladding
reuse the existing steps. Six reference shells (`data/fixtures/shells`) build valid, reachable
and rules-clean; a Hypothesis property over random multi-box shells (stacked, cantilevered,
garages, bands) never yields an invalid model. Not in S1: balconies (they attach to rooms, S3),
cladding of a gable triangle alone (a face skin on the top storey carries up into its gable),
dormers / roof windows, courtyards (half-turn stairs in a shell came with S3).

**S6 tooling (2026-12-23):** checklists version 2 (`apps/api/evals/checklist.py`: storeys,
footprint, size, main roof and ridge, roof types and volumes, roof bands, garage (under the upper
storey, door facade), entrance, porch, balconies, chimney, plinth, set-back / cantilever per
facade, skins per facade and storey, floor glass, ribbon windows, windows per facade), each with
a weight; the fidelity score (0-100) is measured on the built model (`evals/fidelity_facts.py
measure_house`), never on the reading. `evals/picture_batch.py read` (paid, refuses without
`--yes`) saves each reading; `replay` (free) rebuilds from the saved readings with the current
engine — run after every step; `history.jsonl` keeps every run. Open: the user's pictures and
their checklists (`apps/api/evals/pictures/README.md`), then the first paid read = the baseline.

**S6 score version 2 (2026-12-23):** the checklist score was too kind: it asks whether parts exist,
not whether they are the right size and in the right place (the Tudor house scored 96 with its
front gable far too small). Every elevation of 11 pictures is now traced (`<name>.trace.json`)
and `evals/shape.py` compares outline, visible roof surfaces and openings with the built model;
the headline is the mean of both scores (docs/plan-import.md §6.16). Baseline on the saved voted
and refined readings: **68.6** (parts 93.3, shape 43.8). Scores before this date are checklist
only and do not compare.

**Richer roofs (2026-12-23, `shell@2`, spec and BuildingModel 1.7.0; docs/3d-engine.md §16.27, 6a-7a):**
low eaves (a storey partly inside the roof), full-height gables that open the main roof, gabled and
lean-to dormers, in the engine, the web viewer and the comparison sheet; the reading and the
self-check ask for them (`sheet-reading@17`, `shell-check@4`, not yet tried on a real AI). Not yet:
dormers on a one-storey garage roof, timber framing.

**House scan (2026-12-23, docs/plan-import.md §6.17-6.18):** sizes measured from the AI's marks, walls
photographed at an angle, unseen sides designed to match, a review that tells measured from guessed,
and a guard that rebuilds every test house in each test run. The user corrects the marks on
the picture (wall corners, windows, roof type, floors) and rebuilds without AI (§6.19). Parts of
the house are added, removed, moved and resized on its plan (§6.20). Next: CAD export, then a full
reading on a stronger paid model.

**S2 (2026-12-23, `sheet-reading@12`):** for sheets without a floor plan the reading answers
`building.shell` (volumes in metres in the street frame, a roof each, bands, faces, cross gables,
chimneys, entrance) with `shell_evidence` (seen / estimated / guessed per part); invalid parts
are left out one by one (`sanitize_shell`, `shell_dropped`), never the whole reading. The import
builds the shell first (`from_picture.spec_from_shell` -> `generate_layout`), the facts-based
design is the fallback and says why; `known_width_m` (the user's one known size) scales the
shell. The 11 user pictures (six-view sheets) have checklists; the baseline (`@10`, rooms
first) and the shell readings are measured with `evals/picture_batch.py`.

## Next — self-design product (planned 2026-12-15, not started)

Product direction (user decision 23): the user designs their own house and the AI helps them;
BuildAI is the best first step of a house project and hands over cleanly to professional tools.
Agreed order, to start only when the user says so:

| # | Feature | Content | Status |
|---|---|---|---|
| N1 | Design options (was "#3") | For a generated design, 3–5 genuinely different alternative plans (other footprint, room arrangement or stair core) with a comparison (area, footprint, design score, unmet wishes, small plan thumbnail); preview each in 3D; "Use this option" saves it as a new version. Approach: `generate_layout(..., option=k)` picks the k-th best *distinct* valid candidate (only those meeting every MUST) and finishes it with the same steps; deterministic, so the server recomputes any option from the version's stored spec + seed (nothing large stored). The engine already builds several valid candidates and reports them (`LayoutResult.candidates`) | ☐ |
| N2 | Drawing set (was "#4") | Elevations, sections, door/window schedules and room area tables derived from the model (`engine/drawing`, like the plans), as a PDF sheet set | ☐ |
| N3 | Export (was "#1") | GLB (3ds Max, Twinmotion, Lumion) → DXF (AutoCAD) → IFC (ArchiCAD, Revit): "start in BuildAI, finish in ArchiCAD" | ☐ |

| N4 | Core: open design language (started 2026-12-15, decision 24; **step 1 done 2026-12-16**: spec 1.4.0 `design.composition` built by the engine, prompt @9; **step 2 done 2026-12-16**: sheet reading @8 returns the composition, applied to imported houses (docs/plan-import.md §6.10) ; **steps 3-5 done 2026-12-16**: CC0 facade textures, AI self-check against the picture (`…/imports/refine`), picture test set `evals/picture_batch.py` (docs/plan-import.md §6.11) ; **step 6 done 2026-12-21**: one roof per volume — spec 1.5.0 `composition.roofs` (main, wing, garage: type, pitch, ridge, covering), `layout/roofs.py`, prompts generation@10 / sheet-reading@9 / composition-check@2 (docs/3d-engine.md §16.22); **2026-12-22**: pitched porch roofs (gable/lean-to, timber/stone/metal posts) and covered balconies on posts, read from pictures too (§16.23); stone/brick base band and gable cladding (§16.24); front wings and bays with their own roof (`composition.projections`, §16.25); garage inside the house with a room above it (`features.garage.integrated`, §16.26); each import's review kept with its version — next: a ground-floor roof band (skirt / wrap-around porch roof), roof windows, a hipped garage, cross gables, two-storey wings, more pictures in the test set, upper floors designed from the render when the plan is valid) | The root cause of "it can't make new things": the spec is a closed list of features, so anything outside it is dropped ("Differences from the request") and every new idea needs new code. Proposal: a small set of composable blocks — **volumes** (boxes with size and offset: stacked, cantilevered, set back, wings, garage), **skins per face and storey** (glass wall, concrete panels, wood slats, plaster, brick, stone), **openings as patterns** (glass share + rhythm: floor-to-ceiling, ribbon, punched, shopfront, corner), **roof per volume** (type, overhang, fascia), **attachments** (balcony, canopy, fins, pergola, terrace, railing). The AI describes a house as a combination; the engine validates, plans rooms and builds; existing features become special cases. Needs a user decision: the AI may give volume sizes/offsets in metres (a scoped exception to rule 2, like decision 21) while the engine keeps all wall/window geometry and every check. Then: picture import reads renders into the same language (today a render gives only colours; glazing, volumes and materials are lost, and a missing upper floor becomes one open room); more CC0 assets (ambientCG/Poly Haven materials, Poly Haven/Kenney objects, HDRI); an AI self-check comparing a screenshot of the result with the uploaded picture (1-2 rounds); a test set of the user's example pictures with a fidelity checklist. Floor-plan datasets (RPLAN, CubiCasa5k) are research/non-commercial licences: not for a commercial product | ☐ |

Not chosen for now: architect/builder marketplace (rejected 2026-12-15), cost estimate in KZT
(Phase 4, still removed), Kazakhstan rules profile. Ideas for further plan families (after the
half-turn core of layout@1.17.0): central living-hall plan without a long corridor, the
half-turn core for ordinary houses when it plans better, split-zone plan. Open engine item:
honour an "elongated, roughly 12 x 10 m" footprint proportion (the AI passes only maximum
sizes, so the engine may choose a square).

## Later / backlog
IFC export · GLB fixture catalog · multiple cost regions & user-editable catalogs · sharing & comments · real-time collaboration · non-rectilinear walls · basements · energy estimates · worker queue (arq/Redis) when scaling

---

## Decisions log

| # | Question | Decision (2026-09-27) |
|---|---|---|
| 1 | Target region & currency | **Kazakhstan, KZT.** Costing is currency-agnostic (KZT/USD/EUR/… via catalogs). Seed catalog `kz-almaty-demo` is illustrative, flagged demo |
| 2 | First real AI provider | **Anthropic.** MockAIProvider for dev/tests; OpenAI-compatible adapter later |
| 3 | Building rules | **Generic configurable `BuildingRulesProfile`** (`generic-residential@1`); conceptual only; regional profiles (e.g. KZ) later. Not a code-compliance check |
| 4 | Phase order | 0 foundations → 1 hand-authored model → 3D → 2 spec → layout → 3 NL → AI. 3D pipeline must work without AI first |
| 5 | Units | Metric only (input conversion supported later) |
| 6 | Task runner | Root `package.json` scripts (Windows-friendly) + thin Makefile |
| 7 | Rules profile storage (2026-09-28) | Versioned YAML files `data/rules-profiles/<id>.v<n>.yaml`, immutable once used, cached per process; versions record `id@version`. DB table only when profiles become user-editable |
| 8 | Gross floor area definition (2026-09-28) | Measured on wall centerlines over all storeys; attached garage, balconies and terraces excluded |
| 9 | Layout scheme v1 (2026-09-28) | Double-loaded corridor bands with the stair core in the street band and tucked service rooms (reachable + daylit by construction); other plan types later |
| 10 | Generated element ids (2026-09-28) | `uuid5(project id, semantic key)`: stable across regenerations in a project, never shared between projects |
| 11 | Requested area vs. room program (2026-09-28) | The requested gross floor area is delivered; rooms deviate instead, and every deviation > 15 % (and unmet adjacency) is reported — never silent |
| 12 | AI output mechanism (2026-09-28) | Structured outputs (JSON Schema of `SpecificationDraft`) instead of forced tool use; ≤ 1 repair call; model name from `AI_MODEL` only |
| 14 | Phase 3.5 knowledge (2026-09-28) | Steps K1 Knowledge Foundation → K2 Families, Types, Assemblies → K3 Design Systems → K4 Templates → K5 Knowledge API and Units → K6 Optional Structural Elements. Georgievsky 2004 is one source, scoped as the SPDS/ESKD-era `spds` drawing-convention profile, never a global standard; extracted knowledge stays unreviewed until a person reviews it; only approved knowledge may be consumed; knowledge is not rules |
| 15 | Mandatory vs preferred requirements (2026-10-26) | Spec values carry MUST/SHOULD traces. A MUST is never relaxed: generation fails with the unmet requirements instead. Explicit room targets have a permissible range (default ±10 %), and every miss is reported (supersedes the 15 % threshold of #11 for explicit targets) |
| 16 | Draft layout patterns (2026-10-26) | Layout patterns are soft heuristics; draft patterns may steer generation but never hard constraints, and are always reported as draft/experimental (exception to "only approved knowledge is consumed", knowledge.md §3.6) |
| 17 | Footprint topology (2026-10-26) | A requested footprint shape is a user requirement (MUST → that shape or a reasoned failure; SHOULD → that shape whenever a valid one meets every MUST). Pattern-suggested topologies only add candidates that compete on the evaluation. The reported shape is measured on the validated model. L shapes are single-storey in v1 |
| 18 | Plan drawings first (2026-10-26) | Phase 3.6 (plan drawings, draft → accept, plan editing) is inserted before K4. The drawing is a derived rendering of the BuildingModel like the 3D view; plan edits will be typed operations validated by the API and saved as new versions, never edits of the drawing. Door opening direction is a drawing convention (into the `connects` room) until the model stores it |
| 19 | Edit before accepting (2026-10-26) | The plan is edited before the design is accepted and shown in 3D. Edits are typed operations replayed and validated by the API on the stored base version (the client holds only the operation list); an edit that would introduce a model error, a rules-profile finding or a corridor below the corridor minimum is refused with its reason. Saving creates a new immutable version (source `manual`). Exterior walls are not editable yet. PDF stays English in this milestone |
| 20 | Phase 4 removed from the active roadmap (2026-11-02) | Quantities and cost estimation (incl. KZT catalogs and cost/m²) are not developed for now; Phase 5 (AI-assisted modification & comparison) is next. Phase numbers stay unchanged |
| 21 | 2026-11-15 | Floor-plan import from images/PDFs: **AI reads, code builds** — the AI returns a structured plan reading (rooms, written sizes, approximate boxes in image fractions, doors, window sides), a deterministic fitter makes the geometry, the model is validated and reviewed before import; a recorded, scoped exception to rule 2 (CLAUDE.md) | User decision; marketing-style plans (furniture, labels) defeat pure line recognition |
| 23 | 2026-12-15 | Product direction: self-design with AI help; next features design options → drawing set → export (see "Next"); no architect marketplace for now | User decision |
| 24 | 2026-12-15 | Open design language (N4): **the AI may give building volume sizes and offsets in metres** (and per-face skins, opening patterns, roof edges, attachments) — a scoped exception to rule 2, like decision 21. The engine still owns every wall, opening, stair and room geometry and every check; an impossible composition is built as the closest valid one and every change is reported | User decision |
| 25 | 2026-12-22 | **Shell-first from pictures** (S1–S6): the outside shape read from a picture decides the house and the rooms are fitted inside it (was: rooms first, the look added on top and refused when the plan did not allow it). **The AI may also give each volume's position in metres** (plus its size, storeys and roof) — a scoped extension of decision 24. The engine still places every wall, opening, stair and room, validates everything, and a shell part it cannot build is reported, never silently dropped. Progress is measured on a picture test set with a fidelity score, not by eye | User decision |
| 26 | 2026-12-23 | **AI marks, code measures** (pictures of a house): the AI marks where walls, eaves, roofs, windows and doors are on each facade view (image positions, never metres); `plan_import/domain/marks.py` measures the sizes from them (plan-import.md §6.17). Extends decisions 21/22/25: structure is still read by the AI, sizes no longer judged by eye |
| 13 | Default model suggestion (2026-09-28) | `.env.example` suggests `claude-opus-5`; any model is a configuration change, never a code change |

## Open decisions

| # | Question | Default until decided |
|---|---|---|
| 1 | Hosting target | Docker Compose on a single VM |
| 2 | UI language(s) (EN / RU / KZ) | English first; strings kept i18n-ready |
