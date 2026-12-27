# Project plan: effort, schedule, sprints

**Assumption to confirm:** week 4 is 28 December 2026 - 3 January 2027 and the course has 10 weeks.
Effort is a three-point estimate: (optimistic + 4 x likely + pessimistic) / 6. Capacity: 2 students x 16 hours x 7 weeks = 224 hours.

| ID | Task | Owner | Hours (o/l/p) | Estimate | Week | Depends on | Serves |
|---|---|---|---|---|---|---|---|
| T-01 | Hold and analyse 3 or more user interviews | Usmanov | 10/14/24 | 15.0 | 4-5 | - | O3 |
| T-02 | Write 40 test briefs with expected facts | Usmanov | 6/9/14 | 9.3 | 4-5 | - | O1, FR-01 |
| T-03 | Build the evaluation script (briefs to scores) | Tursunaliev | 8/12/20 | 12.7 | 5 | T-02 | O1, FR-02 |
| T-04 | Measure baseline and LLM; write the result | Tursunaliev | 6/10/18 | 10.7 | 6 | T-03 | O1, O6 |
| T-05 | Show 3 design options | Tursunaliev | 14/20/32 | 21.0 | 6-7 | - | O4, FR-27 |
| T-06 | GLB export and check with the glTF validator | Tursunaliev | 8/12/20 | 12.7 | 7-8 | - | O5, FR-28 |
| T-07 | Review login and access security; fix findings | Usmanov | 8/12/18 | 12.3 | 6-7 | - | O7, NFR-05 |
| T-08 | Usability test with 5 or more people (SUS) | Usmanov | 10/14/22 | 14.7 | 8 | T-05 | O3, NFR-11 |
| T-09 | Improve our own plan and photo reader | Tursunaliev | 12/18/30 | 19.0 | 4-6 | - | FR-26 |
| T-10 | Measure 3D speed; check the Docker start | Usmanov | 4/6/12 | 6.7 | 7 | - | NFR-04, NFR-13 |
| T-11 | Fix bugs found, each with a test first | both | 10/14/24 | 15.0 | 8-9 | T-04, T-08 | O7 |
| T-12 | Write the thesis | both | 24/34/50 | 35.0 | 6-10 | T-01, T-04, T-08 | all |
| T-13 | Prepare demo, slides and rehearsal | both | 8/12/18 | 12.3 | 10 | T-11, T-12 | all |
| T-14 | Weekly review, board and supervisor meeting | both | 10/14/18 | 14.0 | 4-10 | - | all |

Total: **210 hours** (Tursunaliev 114, Usmanov 96); reserve against the capacity: 14 hours. The risks
together are worth 91 hours on average (08_risk_register.md), which is more than this reserve: if several happen, T-09 stops first, then T-06.

## Definition of done

Code reviewed by the other student, tests added and passing, lint and type checks clean, documents updated, task moved on the board.
