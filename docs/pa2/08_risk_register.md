# Risk register

Cost = hours lost x 2 500 KZT + money paid. The hourly value is **our assumption**, only used to compare risks.
Expected loss = probability x cost. High: from 30 000 KZT; medium: from 12 000 KZT; low: below. Reviewed every week (T-14).

| ID | Risk | Probability | Hours | Cost, KZT | Expected loss, KZT | Level | Owner | Response | Warning sign |
|---|---|---|---|---|---|---|---|---|---|
| R-01 | Interviews are held too late or with fewer than 3 people | 50% | 14 | 35 000 | 17 500 | Medium | Usmanov | Reduce: invite 5 people now; online calls allowed | none booked by the end of week 4 |
| R-02 | The LLM understands less than 90 % of the facts | 40% | 24 | 60 000 | 24 000 | Medium | Tursunaliev | Reduce: measure early (week 6), then improve the prompt; report the true value | first 10 briefs below 80 % |
| R-03 | No money for LLM calls during the evaluation (credits are used up now) | 60% | 4 | 25 000 | 15 000 | Medium | Tursunaliev | Accept with a cap of 15 000 KZT; the offline interpreter works without cost | balance below the price of one run |
| R-04 | The AI provider changes or stops a model | 25% | 12 | 30 000 | 7 500 | Low | Tursunaliev | Reduce: provider is a setting; two providers and our own reader exist | errors in the weekly run |
| R-05 | Too many new features before the evaluation is done | 50% | 30 | 75 000 | 37 500 | High | both | Avoid: features stop after week 8; T-03 and T-04 come first | T-03 not done in week 5 |
| R-06 | The work of one student is not visible in Git | 60% | 20 | 50 000 | 30 000 | High | both | Reduce: each student commits from their own account and reviews the other's pull requests | a week without a commit or review by one of us |
| R-07 | Plans and photos are read wrongly | 60% | 30 | 75 000 | 45 000 | High | Tursunaliev | Reduce: the user reviews before saving; our own reader stays off until FR-26 is met | rooms found below 95 % |
| R-08 | The only development laptop fails | 15% | 40 | 350 000 | 52 500 | High | Tursunaliev | Reduce: push to GitHub at least weekly; the second student can run the project | last push older than 7 days |
| R-09 | A student cannot explain a part made with AI help | 30% | 20 | 50 000 | 15 000 | Medium | both | Reduce: AI use is declared; one module per week is explained to each other | open questions after the weekly review |
| R-10 | A security error in our own login code | 20% | 16 | 40 000 | 8 000 | Low | Usmanov | Reduce: T-07; no public server before it is done | a finding of high severity |
| R-11 | A picture or 3D model without a suitable licence | 10% | 10 | 25 000 | 2 500 | Low | Usmanov | Avoid: only CC0, public domain and CC BY; sources are listed | a file without an entry in ASSETS.md |
| R-12 | Exams and holidays take the planned time | 40% | 20 | 50 000 | 20 000 | Medium | both | Accept with a reserve; IFC (FR-29) is dropped first | two weeks below 20 team hours |

Sum of the expected losses: **274 500 KZT**, of it 91 hours of work.
