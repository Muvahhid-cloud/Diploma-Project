# How AI tools were used

This log is part of the AI Use Statement of PA1 and PA2.

| Tool | Used for |
|---|---|
| Claude (Anthropic) in Claude Code | Writing most of the source code, tests and documents from our tasks; finding errors; drawing diagrams; drafting PA1 and PA2 |
| Language models through OpenRouter, Anthropic and Google Gemini | A function of the product: understanding text and reading pictures. Also used for tests of this function |

**What the team did:** set the goal and the limits, gave the tasks, chose between the options, tried the program, reported errors, decided what goes into the repository. The team is responsible for everything in it.

## Key tasks we gave (shortened, wording simplified)

| Time | Task | Result |
|---|---|---|
| Sept 2026 | Design the architecture: the AI may give only intent, never geometry; the building model is the only source of truth | `docs/architecture.md`, ADR-001 ... ADR-008 |
| Sept 2026 | Build the layout engine; the same input must give the same house | `modules/layout` |
| Oct 2026 | Prepare the pre-defense documents; do not invent interviews, results or sources | `docs/pre-defense-1` |
| Nov 2026 | Edit rooms, walls and openings by hand; refuse every change that breaks the model | `modules/building/operations`, `modules/editing` |
| Nov 2026 | Change a design by text; ask instead of guessing | `modules/modification` |
| Dec 2026 | "Honest score first": measure how close a house from pictures is to the pictures | `apps/api/evals/pictures` |
| Dec 2026 | Make our own reader for photos and plans, so that no paid AI is needed; keep rooms where the plan shows them | `docs/recognizer.md`, `tools/recognizer` |
| Dec 2026 | Start the roofs: take the kind of roof from the photo on the page | `plan_import/domain/photo_look.py` |
| 27 Dec 2026 | Write the PA2 package from the real state of the project | `docs/pa2` |

## Prompts inside the product

They are in `apps/api/app/modules/ai/prompts/`, each with a version number that changes with the text.

## Checks on AI work

Every change must pass the tests, type checks and import rules. Checks are not made weaker to let a result pass. Known errors are written down (for example the limits in `docs/recognizer.md`). Sources are checked at their DOI or web page.
