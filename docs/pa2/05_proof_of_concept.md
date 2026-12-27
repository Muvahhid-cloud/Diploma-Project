# Proof of concept

**Riskiest assumption:** an ordinary sentence can become a valid building model, the same one every time, if the AI gives only intent and our engine makes the geometry. If this were false, the whole architecture (ADR-1) would fail.

**What runs:** text -> interpreter -> specification -> layout engine -> model -> 42 geometry constraints. Each house is built twice.
The offline interpreter is used, so it costs nothing and needs no key.

```
cd apps/api
uv run python -m evals.proof_of_concept
uv run pytest tests/evals/test_proof_of_concept.py
```

**Result of 27 December 2026** (engine `layout@1.17.0`, development laptop):

| Measure | Result |
|---|---|
| Prompts (benchmark, written before this test) | 32 |
| Houses built | 26 |
| Valid (0 errors) | 26 of 26 |
| Second build equal, byte for byte | 26 of 26 |
| Refused with a reason instead of guessing | 6 (courtyard or U shape, wishes that cannot all fit, plot too small) |
| Specification to model | median 1.0-1.2 s, p95 1.5-2.4 s in three runs |
| Rules-profile advice not followed | 1 house: a master bedroom has 0.98 m2 of glazing, 1.64 m2 advised |

**What it does not show:** how well a real LLM understands free text. Two live calls worked in September 2026, which is no proof. T-02 to T-04 measure it. The benchmark prompts were also used while the engine was developed, so 26 of 26 is not a test on unknown wishes.

**Found by it:** the small window above was not reported to the user. It is in the backlog (T-11).

Other tests on the same day: 1,866 API tests and 500 web tests passed, 2 skipped (they need a paid AI key).
