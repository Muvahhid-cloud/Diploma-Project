# Requirements specification and backlog

State of 27 December 2026. Priorities: MoSCoW, set by the team; they are checked again after the interviews (T-01).
"Goal" is the objective O1-O7 of PA1 (MVP: the agreed first product). The IDs of this list are the valid ones; it
replaces the draft in `docs/pre-defense-1/06_requirements_specification.md`.

## Functional requirements

| ID | Requirement | Priority | Acceptance criterion | Acceptance test | Status | Goal |
|---|---|---|---|---|---|---|
| FR-01 | Describe a house in plain language | Must | Text up to the configured limit is accepted; longer text gives an error | `apps/api/tests/ai/test_generation_api.py` | Done | O1 |
| FR-02 | Turn the text into a checked specification | Must | Output is used only after schema and rule checks; at most 1 repair call | `apps/api/tests/ai/test_interpreter.py` | Done | O1 |
| FR-03 | Ask questions when no house is described or wishes conflict | Should | At least 1 question; no version is saved | `apps/api/tests/ai/test_generation_api.py` | Done | O1 |
| FR-04 | Enter or edit the specification in a form | Must | The form gives a valid specification; errors point to the field | `apps/web/src/features/generation/components/SpecForm.test.tsx` | Done | MVP |
| FR-05 | Check specifications against the rules profile | Must | A value outside the limits is reported with its rule; nothing is built | `apps/api/tests/rules/test_spec_checks.py` | Done | O2 |
| FR-06 | Generate the floor plan and model from a specification | Must | 12 reference houses: 0 errors, every room reachable, golden files equal | `apps/api/tests/layout/test_reference_specs.py` | Done | O2 |
| FR-07 | Model made of typed elements (walls, rooms, doors, roofs ...) | Must | Every element passes the schema; no untyped geometry | `apps/api/tests/building/test_validation.py` | Done | O2 |
| FR-08 | Show the model in 3D: turn, zoom, camera views | Must | The scene is built from the saved version; each mesh belongs to one element | `apps/web/src/engine/scene/build-scene.test.ts` | Done | MVP |
| FR-09 | Select an element and see its properties | Must | One click selects exactly one element | `apps/web/src/engine/scene/selection.test.ts` | Done | MVP |
| FR-10 | Show one floor, hide layers and the roof | Should | 'Floor 2' shows floor 2 only | `apps/web/src/engine/scene/visibility.test.ts` | Done | MVP |
| FR-11 | Show requested against generated, warnings and assumptions | Must | The summary lists every difference and assumption | `apps/web/src/features/ai/components/GenerationSummary.test.tsx` | Done | O1 |
| FR-12 | Doors and windows belong to a wall | Must | Each opening has one host wall, fits in it and overlaps no other | `apps/api/tests/building/test_geometry_checks.py` | Done | O2 |
| FR-13 | Check the geometry and report findings | Must | 42 listed constraints; each finding names its rule and elements | `apps/api/tests/layout/test_geometry_constraints.py` | Done | O2 |
| FR-14 | Ask for colours, styles and window wishes | Should | A named colour is on every outside wall; a conflict is reported | `apps/api/tests/layout/test_design_layout.py` | Done | MVP |
| FR-15 | Save every result as a new unchangeable version | Must | Generating twice gives v1 and v2; v1 stays equal | `apps/api/tests/test_versions_generation_api.py` | Done | MVP |
| FR-16 | Keep the generation history of a project | Should | Prompt, status, provider and duration are listed | `apps/api/tests/ai/test_generation_api.py` | Done | MVP |
| FR-17 | Choose the AI provider by settings only | Must | No model name in business code; a missing key stops the start | `apps/api/tests/ai/test_provider_selection.py` | Done | O6 |
| FR-18 | Sign in; see only your own projects | Must | No login: 401; a project of someone else: 404 | `apps/api/tests/test_projects.py` | Done | MVP |
| FR-19 | Open a demo house without an account | Could | The start page shows a validated model | `apps/api/tests/test_demo_api.py` | Done | MVP |
| FR-20 | Draw floor plans and download SVG, PNG and PDF | Should | The plan is made from the model; areas are those of the model | `apps/web/src/engine/drawing/plan.test.ts` | Done | MVP |
| FR-21 | Edit rooms, walls, doors and windows by hand | Must | A change is saved only if it adds no error; undo works | `apps/api/tests/building/test_operations.py` | Done | MVP |
| FR-22 | Change a design by text | Should | 'Make the kitchen 2 m wider' gives a preview and a new version; unclear text gives a question | `apps/api/tests/modification/test_modification.py` | Done | MVP |
| FR-23 | Compare and restore versions | Should | Differences are listed; a restore makes a new version | `apps/api/tests/test_modification_api.py` | Done | MVP |
| FR-24 | Import a floor plan (DXF, PDF, picture) | Should | The user reviews the result before it is saved; the model is valid | `apps/api/tests/plan_import/test_dxf.py` | Done | MVP |
| FR-25 | Build a house from photos | Could | The outside is built from the pictures; what was guessed is listed | `apps/api/tests/plan_import/test_shell_reading.py` | Done | MVP |
| FR-26 | Read plans with our own trained reader, without an AI service | Could | At least 95 % of the rooms of 20 test plans are found, at most 5 % are extra | `apps/api/tests/plan_import/test_own_reader.py` | In work | O6 |
| FR-27 | Offer at least 3 different plans for one wish | Should | 3 valid plans, clearly different, for each reference house | T-05: to be written with the feature | Planned | O4 |
| FR-28 | Export the model as GLB | Should | 12 reference houses pass the glTF validator | T-06: to be written with the feature | Planned | O5 |
| FR-29 | Export the model as IFC | Could | An IFC viewer opens the file with typed walls and rooms | only if time is left | Stretch | O5 |

## Non-functional requirements

| ID | Requirement | Priority | Acceptance criterion | Acceptance test | Status | Goal |
|---|---|---|---|---|---|---|
| NFR-01 | Reproducible | Must | Same specification, seed and engine version give the same model, byte for byte | `apps/api/tests/layout/test_engine.py` | Done | O2 |
| NFR-02 | Valid | Must | 100 % of the saved generated models have 0 validation errors | `apps/api/tests/layout/test_invariants.py` | Done | O2 |
| NFR-03 | Fast generation | Should | Specification to model in 10 s or less (p95) | `apps/api/evals/proof_of_concept.py` | Done | O6 |
| NFR-04 | Smooth 3D | Should | 30 frames per second or more while turning a 2-storey house | T-10: measured in the browser | Open | O6 |
| NFR-05 | Safe login | Must | argon2id passwords; 15-minute access tokens; a reused refresh token closes the session | `apps/api/tests/test_auth.py` | Done | O7 |
| NFR-06 | No secrets in Git | Must | Keys only in .env; production refuses unsafe settings | `apps/api/tests/test_config.py` | Done | O7 |
| NFR-07 | AI output is not trusted | Must | User text is passed as data; nothing is used before the checks | `apps/api/tests/ai/test_prompts.py` | Done | O1 |
| NFR-08 | One schema | Must | TypeScript types are generated from Python; a difference fails the build | `apps/api/tests/building/test_schema_export.py` | Done | O7 |
| NFR-09 | Old versions stay readable | Must | Models of every older schema version load | `apps/api/tests/building/test_migrations.py` | Done | O2 |
| NFR-10 | Clean module borders | Must | Domain code imports no web, database or AI code (5 import rules) | CI job: lint-imports | Done | O7 |
| NFR-11 | Easy to use | Should | 5 or more test users; mean SUS 68 or more | T-08: usability test | Planned | O3 |
| NFR-12 | Honest limits | Must | 'Conceptual only' notice in the footer and the reports | `apps/web/src/features/editor/components/ProjectEditor.test.tsx` | Done | O7 |
| NFR-13 | Easy to start | Should | Runs on Windows without Docker, and with Docker Compose | T-10: Docker run not checked yet | Open | O7 |

## Product backlog (what is not finished, in order)

| Order | Requirement | Task | Priority |
|---|---|---|---|
| 1 | O1: interpretation accuracy on 40 briefs | T-02, T-03, T-04 | Must |
| 2 | O3: interviews and usability test (NFR-11) | T-01, T-08 | Must |
| 3 | FR-27 design options | T-05 | Should |
| 4 | FR-28 GLB export | T-06 | Should |
| 5 | NFR-05 security review | T-07 | Should |
| 6 | FR-26 own plan reader | T-09 | Could |
| 7 | NFR-04, NFR-13 measurements | T-10 | Should |
| 8 | Bug: a small bedroom window is not reported to the user (found by the proof of concept) | T-11 | Should |
| 9 | FR-29 IFC export | only if time is left | Could |
