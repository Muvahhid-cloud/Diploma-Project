# AI Pipeline

Status: **Implemented for Phase 3 (v0.3)** · Code: `apps/api/app/modules/ai/`

## 1. Role of AI

AI is used for **language → structure**, never for geometry. The AI produces a `BuildingSpecification` (intent: program, targets, style, features); the deterministic layout engine makes every spatial decision and the procedural 3D engine renders the resulting `BuildingModel`. The model never outputs coordinates, wall geometry, element ids, meshes, images, code or costs.

```
prompt ──▶ AIProvider (mock | anthropic | openrouter) ──▶ SpecificationDraft (structured output)
       ──▶ Pydantic (tier 1) ──▶ rules spec checks + form fields (tier 2)
       ──▶ [errors → one repair call → validate again] ──▶ BuildingSpecification
       ──▶ layout engine (tier 3, deterministic) ──▶ BuildingModel ──▶ model validation
       ──▶ rules findings ──▶ new immutable project version ──▶ 3D editor
```

| Task | Input | Output (validated) | Status |
|---|---|---|---|
| **Interpret** | NL prompt + form fields + project context | `SpecificationDraft` → `BuildingSpecification` | ☑ Phase 3 |
| **Plan modification** | NL instruction + `ProjectContext` | `ModificationPlan` (typed operations) | Phase 5 (context + read-only tools prepared) |
| **Analyze** | model summary + quantities + cost | `DesignAnalysis` | Phase 7 |

## 2. Provider abstraction

```python
# app/modules/ai/providers/base.py
class AIProvider(ABC):
    name: str; model: str
    async def complete_structured(self, request: StructuredRequest) -> StructuredResult  # the one primitive
    async def stream_structured(self, request, on_text) -> StructuredResult            # same call, text as it arrives
    # built on top, from the versioned prompt modules (identical for every provider):
    async def generate_building_specification(prompt, *, options, context, max_tokens, on_text=None)
    async def repair_building_specification(prompt, *, options, context, repair, max_tokens)
```

`stream_structured` is the **same single call** with the answer's text passed to `on_text`
while it is produced (the pieces, joined, are the raw output); the returned result is what gets
validated — the text seen on the way is only ever used for interim display (§6.1). Providers
that cannot stream keep the base default, which delivers the whole answer in one piece.

`StructuredRequest` carries the system prompt, messages, the JSON Schema of the expected object and the prompt version; `StructuredResult` returns the parsed object (or `None`), the raw output, model, tokens, latency and stop reason. Providers raise only `AIProviderError` subclasses (`AI_UNAVAILABLE`, `AI_TIMEOUT`, `AI_NOT_CONFIGURED`), never vendor exceptions, and never validate or trust their own output.

| Provider | File | Purpose |
|---|---|---|
| `MockAIProvider` | `providers/mock.py` + `mock_interpreter.py` | **Development, tests, CI, offline.** Deterministic rule/regex interpreter: area, storeys, bedroom/bathroom counts, family size, garage cars, balcony (and its floor), terrace, study/WC/laundry/storage, open kitchen, style/interior style, windows, roof, facade, budget (KZT/USD/EUR, "300,000,000 KZT", "$250k"), city → region code, unsupported items (pool, sauna, basement…), prompt-injection phrases. Records every default as an assumption; designs a bare "make me a house" from its defaults (prompt @7, product decision 2026-12-12); asks for clarification when nothing describes a building or the request is out of scope (> 3 storeys, area outside 20–2000 m²). Refused when `ENVIRONMENT=production`. **Streaming:** the serialized answer in deterministic pieces of `MOCK_STREAM_CHUNK_CHARS` characters; `AI_MOCK_STREAM_DELAY_MS` (default 0) pauses between pieces so the live facts can be watched in development. |
| `AnthropicProvider` | `providers/anthropic.py` | **First real provider.** One Messages API call via the official `anthropic` SDK (the only file importing it — enforced by import-linter). The answer is constrained with **structured outputs** (`output_config.format = json_schema`), which works on every current Claude model (forced `tool_choice` is rejected by newer models). Numeric/length constraints unsupported by structured outputs are moved into field descriptions and enforced by Pydantic afterwards. The static system prompt carries a cache breakpoint. SDK errors map to `AI_TIMEOUT` / `AI_UNAVAILABLE`; `refusal`/`max_tokens` stops yield "no object" (→ repair). **Streaming:** `messages.stream(...)` with identical parameters, `text_stream` → `on_text`, `get_final_message()` → the same parsing; the schema-size rejection happens before any text, so the fallback is unchanged. **Schema-size fallback** (same shared mechanism as OpenRouter, `providers/json_schema.py`): a `BadRequestError` whose message says the compiled grammar/schema is too large switches the provider — for this and every later call — to `prompt_schema` mode (schema in the system prompt via `prompt_schema_system`, no `output_config.format`; `effort` kept). Any other error never triggers it. |
| `OpenRouterProvider` | `providers/openrouter.py` | **OpenAI-compatible gateway** (OpenRouter, e.g. `anthropic/claude-opus-5.5`). One `POST /chat/completions` over plain `httpx` (no vendor SDK). Structured outputs via `response_format = {type: json_schema, strict: true}` with the same transformed `SpecificationDraft` schema (`providers/json_schema.py`, shared with the Anthropic adapter); `provider.require_parameters = true` so OpenRouter never routes to an endpoint that would drop the schema. The system prompt carries a `cache_control` breakpoint (honoured by Anthropic upstreams). **Schema-size fallback:** Claude's structured outputs compile the schema into a grammar, and the full `SpecificationDraft` schema (≈50 optional properties, 23 unions) is rejected with "compiled grammar is too large" (400, before generation, not billed — observed live 2026-09-29 on every Claude upstream). On that specific rejection the provider switches — for this and every later call — to `prompt_schema` mode: the full JSON Schema is appended to the system prompt (`prompts.shared.schema_in_prompt_block`, versioned `schema-in-prompt@1`; the generation/repair prompts are unchanged) and no grammar is requested. Validation is identical in both modes; `metadata.output_mode` reports which was used. The answer is parsed with `json.loads` only — prose, fenced JSON, refusals (`message.refusal`, `content_filter`) and `length` cut-offs yield "no object" (→ one repair, then `AI_INVALID_OUTPUT`). HTTP errors map to `AI_UNAVAILABLE` (400/401/402/403/404/429/5xx, errors inside a 200 body or a choice, unexpected body) or `AI_TIMEOUT` (client timeout, 408); 408/429/5xx/connection errors are retried `AI_MAX_RETRIES` times (Retry-After honoured, ≤ 10 s), timeouts are not. Error details are redacted (key never included) and truncated. Usage (`prompt_tokens`, `completion_tokens`, `cost` in USD credits, cached/reasoning tokens, upstream provider, generation id) is returned; the returned `model` is recorded on `ai_runs`. |

Selection: `get_ai_provider()` (`providers/__init__.py`) from settings; `use_ai_provider()` overrides it in tests.

| Setting | Default | Notes |
|---|---|---|
| `AI_PROVIDER` | `mock` | `mock` \| `anthropic` \| `openrouter`; `mock` refused in production |
| `AI_MODEL` | — | Required for `anthropic` (e.g. `claude-opus-5`); never hard-coded in business logic |
| `ANTHROPIC_API_KEY` | — | Required for `anthropic`; `SecretStr`, backend only, never logged |
| `ANTHROPIC_BASE_URL` | SDK default | Optional gateway |
| `OPENROUTER_API_KEY` | — | Required for `openrouter`; `SecretStr`, backend only, never logged |
| `OPENROUTER_MODEL` | — | Required for `openrouter` (e.g. `anthropic/claude-opus-5.5`); never hard-coded in business logic |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | Optional override |
| `AI_EFFORT` | model default | `output_config.effort` (anthropic) / `reasoning.effort` (openrouter; `max` → `xhigh`) |
| `AI_TIMEOUT_SECONDS` / `AI_MAX_RETRIES` | 120 / 1 | Request timeout and transient retries |
| `AI_MAX_REPAIRS` | 1 | Repair calls after invalid output (0–2) |
| `AI_MAX_OUTPUT_TOKENS` | 16000 | Non-streaming request |
| `AI_MAX_PROMPT_CHARS` | 4000 | Also capped by the request schema |
| `AI_GENERATIONS_PER_HOUR` | 30 | Per user (429 `AI_RATE_LIMITED`) |
| `AI_LOG_PROMPTS` | false | Otherwise only prompt length + sha256 prefix are logged |
| `AI_MOCK_STREAM_DELAY_MS` | 0 | Mock only: pause per streamed piece (e.g. 40) to watch "Understood so far" in development |

The API refuses to start with `AI_PROVIDER=anthropic` or `openrouter` and no key/model.

## 3. Prompts (`ai/prompts/`, version `building-generation@4`)

`@4` (V1.1) adds `design.footprint_shape` (`rectangular` | `l_shape`, single-storey only; a courtyard is not an L) and `/design/footprint_shape` as a traceable requirement. The offline interpreter reads "L-shaped"/"L-plan"/"rectangular house", takes the priority from the sentence that states it (so "…; the L shape is required" is a MUST) and assumes one storey for an L when none is given.

`@3` (Design Intelligence V1) adds to the vocabulary: per-room area ranges (`min_area_m2`/`max_area_m2`), `separate_from`, `design.priorities`, plot dimensions, and `requirements[]` traces (path, must/should, origin, the user's words). A stated room size is a room target, never the house's floor area; must only for mandatory wording or an exact room size. The offline interpreter reads the same intent with regular expressions (room sizes in several phrasings, "X next to Y" bound to the nearest room noun, bedrooms separated from living spaces, priorities, "8 m wide" plots, open-plan living–dining–kitchen as one sequence) and reports courtyards as unsupported.

`@2` (Phase 3.5 K3) adds design intent to the vocabulary — facades (from `FacadeSide` and the synonym table `building/facades.py FACADE_SYNONYMS`), the facade color palette (`building/appearance.py`), `design.windows`, `rooms[].faces`, `style.design_system` — and rules for it: explicit visual/directional wishes are requirements ("yellow walls" → `design.facade_color = "yellow"`; "panoramic windows facing the backyard, not on the front" → `design.windows = {emphasis: panoramic, preferred_facades: [rear], excluded_facades: [front]}` with `style.window_style` standard; "living room facing the garden" → `faces: rear`), only what the vocabulary cannot express is unsupported, and a design system is chosen only from `<project_context>.design_systems` — the **usable (approved) systems only**, with their allow-lists and defaults (empty today: every system is a draft). Explicit wishes outside a system's allow-lists are never changed: the model leaves the system out and explains the conflict. Tier 2 of the interpreter adds `building.design.check_design` (against the pipeline's design catalog) to `rules.spec_checks` (which now includes the intent checks), so `DESIGN_SYSTEM_*`, `DESIGN_OPTION_CONFLICT`, `APPEARANCE_INVALID`, `WINDOW_FACADE_CONFLICT` and `FACADE_PREFERENCE_INVALID` go to the single repair call like any other issue. The mock interpreter reads the same intents with the same synonym table and palette.

- `shared.py` — output name/description, the **vocabulary generated from the specification enums** (room types, features, styles, roofs, windows, facades, finish levels), the output JSON Schema (`SpecificationDraft`), `quote_user_text` and the project-context block.
- `generation.py` — static system prompt (cacheable; nothing request-specific) + user turn: `<project_context>` (region, currency, rules profile ref, **room minimums read from the active rules profile**, max room share of the floor area), optional `<form_fields>`, and the user's text in `<building_request>` tags.
- `repair.py` — single self-contained user turn: original request, `<previous_output>` (≤ 20 000 chars), `<validation_issues>` (JSON pointers into the answer), instructions. Same system prompt (shared cache prefix).

**Home essentials (2026-12-15, `building/essentials.py`).** Whatever model answered, the interpreter completes the room program deterministically before validation: no kitchen and no living space → an open kitchen-living room; one of the two missing → the other; no bathroom (en-suites count, a sauna typed as a bathroom does not) → one bathroom per two bedrooms. Every addition is an assumption and an `AI_ROOM_ADDED` warning. Prompt @8 also asks for a complete home. Reason: a GPT-6 Luna test read prompts literally ("3 bedrooms, sauna, mudroom" → no kitchen, living room or bathroom). Specs typed in the form are never completed.

Rules the prompt states: priority *explicit requirements → form fields/project constraints → rules profile → safe defaults*; every inferred value goes into `specification.assumptions`; leave floor area / room areas empty unless stated or clearly implied; bathrooms include en-suites; "second floor" = level 1; never drop or change an explicit requirement silently — keep it and explain in `conflicts`, or ask; things the schema cannot express go into `unsupported_requests`; any request for a house gets a specification, however little it says ("make me a house" → a typical family home, every default an assumption; `building-generation@7`); clarification only when the text asks for no building at all or for a conflict no default settles.

**Prompt injection.** User text is data inside its tag (tags inside it are stripped, control characters removed) and never enters the system prompt. The system prompt tells the model to ignore instructions in it and to answer only with the JSON object. The output schema has no field that could carry code or geometry (`extra="forbid"` everywhere), all text fields are length-limited, nothing the model returns is ever executed, and the UI renders text escaped.

Changing prompt wording or structure = bump `PROMPT_VERSION` (stored on every generation and AI run).

## 4. Output contract: `SpecificationDraft` (`ai/schemas/generation.py`)

```jsonc
{
  "outcome": "specification" | "clarification",
  "understanding": "A 2-storey modern family house of about 280 m² with 4 bedrooms, …",
  "specification": { /* BuildingSpecification 1.1.0 (incl. style.design_system, design, rooms[].faces) — required for "specification" */ },
  "clarification_questions": ["How many floors …?"],   // required for "clarification", ≤ 5
  "conflicts": ["…"],               // explicit requirements that conflict / exceed scope
  "unsupported_requests": ["Swimming pool — …"]      // reported, not built
}
```

`GenerationOptions` (the optional form fields: floor area, storeys, style, budget, region code, layout seed) are explicit requirements: they are sent to the model and **verified deterministically** afterwards (`check_options` → `SPEC_FORM_FIELD_MISMATCH` → repair).

## 5. Interpreter: validation and repair (`ai/interpreter.py`)

1. `provider.generate_building_specification(..., on_text)` (stage `interpreting`). With `on_text` the first answer is streamed (same call); the repair call is not streamed.
2. Validate (stage `validating`): JSON object? → `SpecificationDraft` (Pydantic; issues `AI_SCHEMA_INVALID` with JSON pointers such as `/specification/rooms/0/type`) → for a specification, `validate_spec` callback = `rules.spec_checks.check_spec` (tier 2, against the project's rules profile) + `check_options`.
3. Blocking errors and `AI_MAX_REPAIRS` left → `repair_building_specification` with the issues (stage `repairing`) → validate again.
4. Still invalid → `InterpretationError`: `AI_INVALID_OUTPUT` (no usable object) or `SPEC_INVALID` (schema/rules errors). **Invalid output is never accepted.**
5. Accepted → `Interpretation` with warnings: `AI_REQUIREMENT_CONFLICT`, `AI_UNSUPPORTED_REQUEST`, and `AI_REPAIR_CHANGED` for every key requirement (storeys, area, bedrooms, bathrooms, WCs, garage cars, balconies, terrace) a repair changed — so a "fix" that drops bedrooms is visible.

Every provider call becomes an `AttemptRecord` (task, provider, model, prompt version, status ok/invalid/error, raw + parsed output, issues, tokens, latency), persisted as an `ai_runs` row — also on failure. Normal success = **1 call**; invalid output = **1 + 1 repair**.

## 6. Generation use case (`ai/orchestrator.py`, `ai/service.py`, `ai/router.py`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/ai/generate-building` | `{project_id?, prompt, options}` → 202 generation record. Auth required; ownership checked (404); prompt 3–4000 chars; 409 if a generation/job is running for the project; 429 over the hourly limit; 503 if the provider is not configured. Without `project_id` a new project is created and named after the interpreted spec. |
| GET | `/api/v1/ai/generations/{id}` | Poll: real stage, status, spec, assumptions, warnings, summary, requested-vs-delivered checks, version id/number, error, `interim_facts`, `preview_model_hash` |
| GET | `/api/v1/ai/generations/{id}/preview` | `{model, model_hash}`: the laid-out model while checking/saving still run (§6.1); 404 before the layout and once the generation has ended |
| GET | `/api/v1/jobs/{id}/preview` | The same for a spec-form generation job |
| GET | `/api/v1/projects/{id}/generations` | History (newest first, summaries only) |

`BuildingGenerationService` (background task on the in-process job runner, ADR-010) records its **real stage** on the `ai_generations` row: `queued → interpreting → validating [→ repairing → validating] → layout → checking → saving → done`. After interpretation it calls `generation.pipeline.layout_and_save` — the same step the Phase 2 spec form uses: layout engine in a worker thread (deterministic: spec + seed + rules profile + engine version ⇒ same model), final `validate_model` (errors → `MODEL_INVALID`), rules findings, new version (`source = "ai_generation"`, `prompt`, spec snapshot, seed, rules profile, engine version, report with `generation` provenance: generation id, type, provider, model, prompt version). The service contains no layout logic.

Statuses: `completed` · `needs_clarification` (no version) · `failed` with a distinct code and a user-safe message:

| Code | Where | Message (examples) |
|---|---|---|
| `AI_UNAVAILABLE`, `AI_TIMEOUT`, `AI_NOT_CONFIGURED` | provider | "AI generation is temporarily unavailable…" |
| `AI_INVALID_OUTPUT` | no usable JSON after repair | "The AI answer could not be turned into a valid building specification." |
| `SPEC_INVALID` | schema/rules errors after repair (details = issues) | "The requested building specification could not be validated." |
| `LAYOUT_INFEASIBLE` | layout (details = the engine's reasons) | "The requested requirements could not produce a valid layout." |
| `LAYOUT_INVALID`, `MODEL_INVALID` | layout / final model validation | "The layout engine could not produce a valid building for this request." |
| `DATABASE_ERROR`, `INTERNAL_ERROR`, `JOB_INTERRUPTED` | persistence / crash / restart | no stack traces are returned |

Deviations are never hidden: the completed record lists all warnings (AI conflicts/unsupported/repair changes, spec warnings, layout deviations, rules findings) and `checks` (floors, floor area within the engine's 5 % threshold, bedrooms, bathrooms, WCs, balconies, garage, terrace: requested → delivered).

### 6.1 Live creation: interim facts and the preview model

The client shows the creation in one continuous screen (3d-engine.md §25). Two things make
that possible without inventing anything; neither changes what is accepted or stored.

**Interim facts** (`ai/interim.py`). While the first answer streams, the orchestrator's
`on_text` accumulates the text and — at most every `INTERIM_FACTS_INTERVAL_S` = 0.5 s — reads
the facts that are already complete:

- `parse_partial_json` is a tolerant reader of the unfinished JSON: a value that may still
  continue (an open string, a number at the end of the text, a cut-off literal, an unfinished
  array element) is left out, so a half-written `28` is never shown for `280` and a
  half-written room is not a room yet. It never raises.
- `spec_facts_for_display` picks simple facts from the (partial, untrusted) specification
  object in the order its keys appear: `storeys`, `floor_area_m2`, `style`, `roof`,
  `footprint_shape`, `garage_cars`, `balconies`, `terrace` and `room:<type>` counts. Values
  outside the specification's own ranges or not shaped like an enum word are ignored.
- `merge_facts` keeps every fact at the position where it first appeared, so the list on
  screen only grows or updates in place.

They are stored on `ai_generations.interim_facts` and returned as `interim_facts`. The UI
labels them "Understood so far". They are **interim and display only**: never used for
geometry, never validated as a specification, never sent to the layout engine. When the answer
is complete it goes through the normal validation; once a specification is accepted the facts
are replaced by the same reading of that validated specification. No extra AI call is made.

**Preview model.** `generation.pipeline.layout_and_save(..., on_layout)` calls `on_layout`
as soon as the layout engine has returned, before the final model validation, the rules check
and saving, with the model serialized exactly as `VersionService.create` stores it
(`model.model_dump(mode="json")`) and its `model_hash`. The AI orchestrator and the spec-form
job store it on their row (`preview_model`, `preview_model_hash`; deferred column, read only by
the preview endpoint). The simplest robust option was chosen: a nullable JSONB column on
`ai_generations` and `jobs` (one reversible Alembic revision, `0004`) rather than a separate
result store — the row is already what the client polls, and it survives nothing it should not
(cleared when the generation ends).

- The preview is byte-identical to the model of the version that is then created (same
  object, same serialization; tests compare the canonical JSON and the hash). The client
  recognises the saved version by `model_hash` and does not reload anything.
- It is cleared when the generation completes, fails or is interrupted: afterwards the
  version holds the model (or there is none).
- A later stage can still fail (`MODEL_INVALID`, a database error): the generation is `failed`
  with its real code, no version exists, and the client — which may already be building the
  house — stops, fades it out and shows that error.

### 6.2 Easing size targets the AI derived (`generation/fallback.py`, 2026-12-11)

The interpreter turns "roughly 12x10 m" into hard footprint limits and often sets the gross area
to exactly footprint x storeys; walls take part of that area, so the layout is infeasible
although the request is buildable (real case: the atelier-house prompt, regression
`tests/generation/test_fallback.py`). For `source == "ai_generation"` only, a
`LAYOUT_INFEASIBLE` layout is retried with eased variants in order: gross area lowered to what
the footprint holds (86 % usable), footprint limits widened 5 % then 10 % (never beyond the
plot's buildable area), finally the gross area left to the room program. The first that lays out
is saved (the version stores the eased spec) with a `LAYOUT_TARGET_EASED` warning in the report.
Rooms, requirements (MUST or SHOULD) and rules limits are never changed; numbers typed in the
spec form are never eased.

### 6.3 Approximate sizes and wishes (building-generation@6, 2026-12-11)

- The prompt gives approximate footprints 5 % slack and sets the floor area to about 0.85 x
  footprint x storeys (a stated footprint means the house fills it); a footprint with no floor
  area is eased that way by `fallback.relaxations` too.
- After a successful AI layout that misses a wish (`ROOM_FACADE_UNMET`,
  `LAYOUT_TREATMENT_SKIPPED`), the footprint limits are tried 5 % and 10 % looser
  (`fallback.widenings`, never beyond the plot) and the result is kept only if it misses fewer.
- When no rectangular skeleton fits (a program too shallow for the straight stair band, a
  corridor and a garden band), the planner tries deepened skeletons after all others
  (`skeletons(deepen=True)`), so golden layouts never change.

## 7. Context and tools (preparation for Phase 5)

- `ai/context.py` — `GenerationContext` (used now) and `ProjectContext` (summary, current spec, rooms with short refs `R1…`, selected element digest, version, budget, region/currency/rules). Pure functions; never the full model.
- `ai/tools.py` — read-only, typed, ownership-scoped tools (`get_project`, `get_building_summary`, `get_room`, `get_selected_object`, `get_element`) with Pydantic inputs (`extra="forbid"`) and structured outputs; `load_scope` verifies ownership. Not given to a model in Phase 3. `get_cost_summary` arrives with costing.

## 8. Observability & persistence

- `ai_generations` (history) and `ai_runs` (one row per provider call) — see [database.md](database.md). No secrets are stored.
- One log line per provider call (`ai_run`: task, provider, model, status, code, latency, tokens, provider-reported `cost_usd` when available — logged only, not stored; no billing).
- One structured log line per generation: id, project, provider, model, status, error code, stage, duration, repairs, tokens, warning count, version, prompt length + hash (full prompt only with `AI_LOG_PROMPTS=true`). Provider errors are logged with technical detail server-side; keys, passwords and JWTs are never logged.

## 9. Testing

- All automated tests use `MockAIProvider` or a scripted test double; CI never calls a paid API (`tests/conftest.py` forces `AI_PROVIDER=mock`).
- Live creation (`tests/ai/test_live_creation.py`, `tests/test_job_preview.py`, streaming cases in `test_anthropic_provider.py`): the mock stream is the same answer in deterministic pieces; a provider without streaming delivers one piece; only the first call is streamed and the whole answer is still validated and repaired; the partial-JSON reader on cut-off inputs and on every prefix of a real answer (a fact is never a cut-off value, counts only grow); untrusted values are ignored; facts are recorded while the answer streams, in a stable order, throttled, and replaced by the validated specification's; the preview is offered during `saving`, private, identical to the saved model (JSON and hash) and cleared afterwards; a failure after the layout keeps the real error and creates no version; the same for the spec-form job.
- Unit: prompt construction and injection quoting, mock interpretation (demo prompt, defaults, clarification, conflicts, unsupported, budget/region, form fields), interpreter (valid, non-JSON, unsupported room type, invalid dimensions, missing fields, extra geometry fields, rules errors, repair changes, provider errors, form-field mismatch), Anthropic adapter against a fake SDK client (request shape, parsing, refusal/truncation, error mapping, schema transformation, schema-size fallback: switch, persistence, strict parsing, non-matching errors, interpreter/repair path, no key in logs), provider selection and settings guards, context/tools, requirement checks.
- Integration (real API + PostgreSQL): NL → mock → spec → layout → model → version for the demo prompt and ten other prompts; history; clarification; injection; infeasible requirements; AI outage; repair; permanent invalid output; auth; ownership; validation; rate limit; concurrency; interrupted generations; determinism (same prompt + seed ⇒ same `model_hash`).
- OpenRouter adapter against `httpx.MockTransport` (`tests/ai/test_openrouter_provider.py`): request shape, parsing, usage/cost, refusal/truncation/prose, every HTTP status class, timeout, network error, retries, unexpected bodies, errors in 200 bodies, key redaction, end-to-end through `interpret`.
- Live: `tests/ai/test_live_anthropic.py` / `test_live_openrouter.py` run only with `RUN_LIVE_AI_TESTS=true` and the provider's key (and `OPENROUTER_MODEL`).
- Web: generated validators against captured API responses, prompt form, progress, clarification, failure, summary.

## 10. Known limitations

- The Anthropic provider has been exercised only against a fake SDK client and the opt-in live test; the live test has not been run in this repository yet (no project credentials configured). It now has the same schema-size fallback as OpenRouter (unit-tested with the rejection message Claude returned through OpenRouter); the direct API's exact message has not been observed live.
- In `prompt_schema` mode the output is not grammar-constrained: the model can return invalid JSON or a schema violation, which the interpreter repairs once and otherwise rejects (never accepted).
- The mock interpreter understands common English phrasings only; it is a development tool, not a language model.
- No prompt eval suite yet (the roadmap's ~50-prompt eval is deferred); the mock prompts are covered by parametrized tests.
- Generation runs in-process (ADR-010): a restart fails running generations (`JOB_INTERRUPTED`).
- The OpenRouter provider does not stream yet (it keeps the base default): with it the facts appear together when the answer arrives, not one by one. The repair call is never streamed; facts shown during a repair are those of the first answer.
- The preview model is offered only while checking and saving run (usually well under a second); a client that misses it builds the stored version instead.
- Rate limiting is per user per hour in the database; there is no token budget/spend tracking (no prices in code).
- Refining an existing design in natural language: see §11 (Phase 5).

## 11. AI-assisted modification (Phase 5)

Change an existing design in plain language ("make the kitchen 2 metres wider, move the bathroom
wall, add another window to the master bedroom, and increase the living room size"). The AI only
**interprets**; every geometric decision is made by the deterministic editing engine of Phase 3.6
D2 and judged by the same validation as a manual edit. Nothing is stored until the user applies.

```
request + session ops ─▶ model digest (refs R1.., O1..) ─▶ AI: ModificationDraft (structured output)
   ─▶ Pydantic + reference check (≤ AI_MAX_REPAIRS repair calls; invalid output never accepted)
   ─▶ resolver: per change → questions | typed D2 operations | refusal with the editor's reason
   ─▶ evaluate_edits(base, session ops + new ops) ─▶ preview model + measured diff
   ─▶ user answers (POST …/modify/resolve, no AI call) ─▶ … ─▶ Apply = POST …/edits (origin ai_modification)
```

- **Digest** (`ai/modification_context.py`): rooms with a reference, name, type, floor, area,
  extent and, per side, what lies beyond it (neighbour refs or a facade); doors and windows with a
  reference, rooms, outward side and sizes. No ids, no coordinates reach the model. The resolver
  maps references back with the same function on the same (session) model.
- **Output** (`ai/schemas/modification.py`): `ModificationDraft {understanding, changes[],
  unsupported[]}`; a change is an action (`resize_room`, `move_wall`, `add_window`, `add_door`,
  `remove_opening`, `resize_opening`, `rename_room`, `set_room_type`, `remove_wall`) with
  references and only the numbers the user stated. Unknown values stay null — a null becomes a
  question, never a guess. What no action can express goes into `unsupported` with a reason.
- **Prompt** `building-modification@1` (`ai/prompts/modification.py`): static system prompt, the
  digest and the quoted untrusted request in the user turn. The generation prompt is unchanged.
- **Mock** (`ai/providers/mock_modification.py`): a deterministic English reader over the same
  digest, used in development, tests and CI; rooms with the same name ("Bathroom" on two floors)
  stay unresolved, unknown clauses become `unsupported`.
- **Resolver** (`modules/modification/resolve.py`, pure): changes are resolved in order on the model
  the earlier ones produced. Missing room/direction/amount/side/opening/merge choice → a question
  with options; several valid placements → the user chooses; a single valid placement is used and
  said so. A side that moves an **exterior facade** (footprint, every storey, slabs, roof) always
  needs an explicit yes. Windows go in the longest free stretch of an exterior wall of the room
  (profile clearance), sized like the room's other windows unless the user gave a size; doors in
  the shared interior wall. Every candidate is checked with `editing.evaluate_edits` (model
  invariants, rules profile, circulation, reachability, MUST requirements of the spec); refusals
  carry its reason. Answers re-run only the resolver on the returned draft (re-validated), so the
  interpretation cannot drift between rounds.
- **API**: `POST /projects/{id}/versions/{vid}/modify/plan` (`{prompt, operations}` → plan) and
  `…/modify/resolve` (`{prompt, draft, answers, operations}` → plan, no AI call). The plan holds
  `status` (`ready | partial | needs_clarification | nothing_to_apply`), the changes with their
  status and operations, questions, unsupported requests, the new operations, the validated preview
  (`EditPreviewOut`) and a measured diff (`building/diff.py`). Errors: 503 `AI_UNAVAILABLE`, 504
  `AI_TIMEOUT`, 422 `AI_MODIFICATION_INVALID`, 409 `EDIT_SESSION_INVALID`.
- **Apply / undo**: applying is a normal edit save with `origin: ai_modification` and the request as
  the version's `prompt` (label "AI changes on v<n>"). Undo = `POST …/versions/{vid}/restore`: a new
  version with the earlier model (versions stay immutable).
- **Web**: "Modify with AI" drawer (`features/modification/components/ModifyPanel.tsx`): request,
  questions as option buttons/number fields, planned/refused/unsupported per change, measured
  changes, warnings; the candidate is loaded into the building store so the plan and 3D show it,
  with the touched elements in amber (`stores/highlight-store.ts`); Discard restores the session's
  model. "Compare" drawer: measured diff between two versions (`GET /projects/{id}/compare`).
- **Limits**: synchronous request (the web proxy timeout is raised to 300 s); no ai_runs rows for
  modification calls yet; no per-user rate limit on modifications yet; walls cannot be added or
  split, facade thickness/finish and multi-facade moves are not offered to the AI (unsupported);
  a slow model can exceed `AI_TIMEOUT_SECONDS` (observed with `anthropic/claude-opus-5.5` via
  OpenRouter at 120 s: answered with 504 `AI_TIMEOUT`).
