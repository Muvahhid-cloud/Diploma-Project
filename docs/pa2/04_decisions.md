# Architecture decisions

The complete list (ADR-001 ... ADR-018) is in [../architecture.md](../architecture.md). These three shape the project most.

## ADR-1: the AI gives intent, our engine makes the geometry (ADR-001)

- **Status:** accepted, in use. **Requirements:** FR-02, FR-06, NFR-01, NFR-02, NFR-07.
- **Context:** language models are weak at consistent coordinates; users need walls and doors that fit.
- **Options:** (a) the LLM writes the model or code and a checker repairs it; (b) a trained network draws plans; (c) the LLM fills a specification and a deterministic engine builds.
- **Decision:** (c).
- **Gains:** valid and repeatable results; tests without paid calls; the provider can be changed.
- **Costs:** every new shape needs our own code; some house forms (U shape, courtyard) are refused.
- **Exceptions, recorded:** for pictures and drawings the AI may also give approximate positions or outer sizes; our code still makes and checks every element (roadmap decisions 21, 22, 24-26).

## ADR-2: one unchangeable JSON document per version (ADR-003)

- **Status:** accepted, in use. **Requirements:** FR-15, FR-23, NFR-09.
- **Context:** a design is always loaded and saved as a whole; old versions must stay equal.
- **Options:** (a) one row per wall, room and door; (b) a document database; (c) PostgreSQL with a JSONB column.
- **Decision:** (c).
- **Gains:** simple versions and comparison; users and projects keep normal relations; old formats are upgraded when read.
- **Costs:** no simple SQL question like "all houses with a 5 m kitchen"; the whole document is written again for a small change.

## ADR-3: our own small reader for drawings, off until it is good enough

- **Status:** on trial, off by default. **Requirements:** FR-24, FR-26.
- **Context:** paid AI reads plans well, but each call costs money and results change between runs.
- **Options:** (a) only paid AI; (b) only hand-written rules; (c) small models trained by us that name the pixels, followed by the same deterministic code.
- **Decision:** keep (a) as the standard, build (c) beside it; it becomes the standard only when FR-26 is met.
- **Evidence:** in photos, the hand-written version found 43 % of the windows. Our reader now finds 127 of 137 rooms on 20 test plans, but also 33 that do not exist.
- **Costs:** training time on one laptop; a small set of real pictures; models of about 300 MB.
