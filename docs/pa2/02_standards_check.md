# Standards check

State of 27 December 2026. We apply the ideas below; we do **not** claim conformity.

## ISO/IEC/IEEE 29148:2018 (requirements)

The ISO page says the 2018 edition was confirmed in 2024 and is current: <https://www.iso.org/standard/72089.html>.

| Guidance | Where we apply it | Example |
|---|---|---|
| Each requirement has its own ID and one meaning | 01_requirements.md | FR-12: one host wall for each opening |
| Verifiable | Acceptance criterion and test for each requirement | NFR-03: 10 s or less (p95) |
| Traceable | Goal O1-O7 -> requirement -> test -> task | O5 -> FR-28 -> T-06 |
| Necessary and ranked | MoSCoW; "Could" may be dropped | FR-29 IFC |
| Feasible | Proof of concept before the plan | 05_proof_of_concept.md |
| Not applied | Separate business and stakeholder documents | Too large for a team of two; PA1 covers it |

## ISO/IEC/IEEE 42010:2022 (architecture description)

ISO page: <https://www.iso.org/standard/74393.html>. It does not prescribe a notation.

| Stakeholder | Concern | View |
|---|---|---|
| User | What can I do with it? | Use case diagram (2) |
| Supervisor, committee | Where are the borders of the system? | System context (1) |
| Developers | Which parts exist, what may depend on what? | Components (3), import rules in CI |
| Developers, testers | What happens in one generation, where is it checked? | Sequence (4) |
| Developers, data owner | What is stored, can old designs be opened? | Data model (5) |

The reasons for the architecture are kept as decision records (04_decisions.md).

## National requirements (Kazakhstan)

| Document | Applies? | What we do |
|---|---|---|
| Law No. 94-V of 21 May 2013 on personal data, <https://adilet.zan.kz/rus/docs/Z1300000094> | Yes: e-mail addresses, interviews | Only e-mail and name are stored, passwords are hashed; interviews use codes P01, P02 ...; no names in Git |
| Building norms for single-family houses | Only as information: the product makes concepts, not permit documents | We found SN RK 3.02-02-2018, but its order was cancelled by order No. 88-nq of 26 May 2023 (<https://zakon.uchet.kz/rus/docs/V1800017157>). **The norm in force now must be named with the supervisor** |
| ISO 16739-1:2024 (IFC) | Only if FR-29 is done | Used as the target format |

Our own limits (room sizes, stairs, glazing) come from the rules profile `generic-residential@1`. It is a general profile, not a national norm, and the app says so.

**Open:** the list of national requirements was made by the team and has not yet been confirmed by the supervisor.
