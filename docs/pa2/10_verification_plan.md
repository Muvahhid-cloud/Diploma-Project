# Verification and evaluation plan

**Question:** if the LLM gives only intent, do we keep 100 % valid and repeatable models and understand at least 90 % of the stated facts?

## Tests

| Level | What | Tool | When |
|---|---|---|---|
| Unit and property | engine, constraints, operations, 3D builders; random specifications | pytest, Hypothesis, Vitest | CI: pull requests and main |
| Reference | 12 houses equal to stored results | pytest | CI |
| API | login, access rights, generation, import, changes; real PostgreSQL, AI replaced by a mock | pytest | CI |
| Acceptance | the test named for each requirement in 01_requirements.md | as named | at each tag |
| Experiment | LLM against baselines | script of T-03 | week 6 |
| Usability | 4 tasks, SUS questionnaire, 5 or more people | session | week 8 |

## Metrics and targets (fixed before the experiment)

| Metric | How it is measured | Target | Baseline |
|---|---|---|---|
| Fact accuracy (O1) | right facts / facts written down for 40 briefs | 90 % or more | offline keyword interpreter |
| Valid models (O2) | models with 0 errors / models built | 100 % | - |
| Repeatability (O2) | equal second builds / builds | 100 % | - |
| Time (O6) | specification to model, p95 | 10 s or less | - |
| Cost and delay of the LLM (O6) | tokens and seconds, stored for each call | reported | offline interpreter: no cost |
| Usability (O3) | mean SUS | 68 or more | - |
| Own plan reader (FR-26) | rooms found / extra rooms on 20 plans | 95 % / 5 % | 93 % / 24 % on 27 December |

## Baselines
B0: the offline keyword interpreter. B1: LLM with a strict output schema. B2: the same LLM with the schema in the text.
If B1 and B2 are not better than B0, using an LLM is not justified, and we will say so.

## Conditions
Both students write the expected facts separately, then compare them. The briefs are frozen (hash) before the first paid call. Each LLM variant runs 3 times with the same model, prompt version, rules profile and seed 0. The commit is noted. Spending is limited to 15 000 KZT. Nothing is tuned on the 40 briefs after they are frozen.
