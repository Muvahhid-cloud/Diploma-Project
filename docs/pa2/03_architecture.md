# Architecture

One web app, one API, one database (a modular monolith). The main idea: **the AI says what is wanted, our code decides where everything goes, and a check stands between them.**

## 1. System context
![context](diagrams/01-system-context.png)
- **Purpose:** the border of the system and who is outside it.
- **Elements:** users, operator, LLM service, database, data files, CAD files.
- **Alternatives:** a plug-in for Revit (rejected: users would need an expert program and a licence).
- **Implementation:** `docker-compose.yml`, `apps/web`, `apps/api`, `data/`. GLB export is planned (FR-28).

## 2. Use cases
![use cases](diagrams/02-use-case.png)
- **Purpose:** what a user can do. All inputs end in the same step: generate and validate.
- **Alternatives:** separate flows for text and drawings (rejected: checks would exist twice).
- **Implementation:** `apps/web/src/features/*`; FR-01 ... FR-26. Dashed: planned (FR-27).

## 3. Components (draft)
![components](diagrams/03-component.png)
- **Purpose:** the parts and their allowed dependencies.
- **Elements:** the green domain part knows nothing about web, database or AI. Five import rules check this in CI (NFR-10).
- **Alternatives:** microservices (rejected: two developers, one database, no need to scale parts alone).
- **Implementation:** `apps/api/app/modules/*`, `apps/web/src/{features,stores,engine,viewer}`.

## 4. Sequence: from a sentence to a house
![sequence](diagrams/04-sequence-generate.png)
- **Purpose:** where AI output is checked. The LLM is called before the first check and never after it.
- **Alternatives:** the LLM writes geometry and is corrected in a loop (see ADR-1).
- **Implementation:** `modules/ai/interpreter.py`, `modules/generation/pipeline.py`, `modules/layout/engine.py`.

## 5. Data
![data](diagrams/05-data-model.png)
- **Purpose:** what is stored (left) and what is inside one design (right).
- **Alternatives:** one table row for each wall (see ADR-2).
- **Implementation:** ORM models in `apps/api/app/modules/*/models.py`, `modules/building/model.py`. The diagram shows the main columns only.

## Consistency

| Scenario | Requirements | Components | Data |
|---|---|---|---|
| Text to house | FR-01, 02, 03, 06, 13, 15 | ai, generation, layout, building, rules | ai_generations, ai_runs, project_versions |
| Edit by hand or text | FR-21, 22 | editing, modification, building | project_versions |
| Import a drawing | FR-24, 25, 26 | plan_import, building | project_versions |
