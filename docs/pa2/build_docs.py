"""The PA2 requirements, plan and risks, written once: writes the Markdown files of this folder,
the CSV task board and `content.json` for the Word report. Run: python docs/pa2/build_docs.py"""

import csv
import json
from pathlib import Path

HERE = Path(__file__).parent
Z, E, BOTH = "Tursunaliev", "Usmanov", "both"
RATE = 2500  # KZT per hour, an assumed value of our own work (only for sizing risks)

A, W = "apps/api/tests/", "apps/web/src/"
# id, requirement, priority, acceptance criterion, acceptance test, status, goal
FR = [
 ("FR-01","Describe a house in plain language","Must","Text up to the configured limit is accepted; longer text gives an error",A+"ai/test_generation_api.py","Done","O1"),
 ("FR-02","Turn the text into a checked specification","Must","Output is used only after schema and rule checks; at most 1 repair call",A+"ai/test_interpreter.py","Done","O1"),
 ("FR-03","Ask questions when no house is described or wishes conflict","Should","At least 1 question; no version is saved",A+"ai/test_generation_api.py","Done","O1"),
 ("FR-04","Enter or edit the specification in a form","Must","The form gives a valid specification; errors point to the field",W+"features/generation/components/SpecForm.test.tsx","Done","MVP"),
 ("FR-05","Check specifications against the rules profile","Must","A value outside the limits is reported with its rule; nothing is built",A+"rules/test_spec_checks.py","Done","O2"),
 ("FR-06","Generate the floor plan and model from a specification","Must","12 reference houses: 0 errors, every room reachable, golden files equal",A+"layout/test_reference_specs.py","Done","O2"),
 ("FR-07","Model made of typed elements (walls, rooms, doors, roofs ...)","Must","Every element passes the schema; no untyped geometry",A+"building/test_validation.py","Done","O2"),
 ("FR-08","Show the model in 3D: turn, zoom, camera views","Must","The scene is built from the saved version; each mesh belongs to one element",W+"engine/scene/build-scene.test.ts","Done","MVP"),
 ("FR-09","Select an element and see its properties","Must","One click selects exactly one element",W+"engine/scene/selection.test.ts","Done","MVP"),
 ("FR-10","Show one floor, hide layers and the roof","Should","'Floor 2' shows floor 2 only",W+"engine/scene/visibility.test.ts","Done","MVP"),
 ("FR-11","Show requested against generated, warnings and assumptions","Must","The summary lists every difference and assumption",W+"features/ai/components/GenerationSummary.test.tsx","Done","O1"),
 ("FR-12","Doors and windows belong to a wall","Must","Each opening has one host wall, fits in it and overlaps no other",A+"building/test_geometry_checks.py","Done","O2"),
 ("FR-13","Check the geometry and report findings","Must","42 listed constraints; each finding names its rule and elements",A+"layout/test_geometry_constraints.py","Done","O2"),
 ("FR-14","Ask for colours, styles and window wishes","Should","A named colour is on every outside wall; a conflict is reported",A+"layout/test_design_layout.py","Done","MVP"),
 ("FR-15","Save every result as a new unchangeable version","Must","Generating twice gives v1 and v2; v1 stays equal",A+"test_versions_generation_api.py","Done","MVP"),
 ("FR-16","Keep the generation history of a project","Should","Prompt, status, provider and duration are listed",A+"ai/test_generation_api.py","Done","MVP"),
 ("FR-17","Choose the AI provider by settings only","Must","No model name in business code; a missing key stops the start",A+"ai/test_provider_selection.py","Done","O6"),
 ("FR-18","Sign in; see only your own projects","Must","No login: 401; a project of someone else: 404",A+"test_projects.py","Done","MVP"),
 ("FR-19","Open a demo house without an account","Could","The start page shows a validated model",A+"test_demo_api.py","Done","MVP"),
 ("FR-20","Draw floor plans and download SVG, PNG and PDF","Should","The plan is made from the model; areas are those of the model",W+"engine/drawing/plan.test.ts","Done","MVP"),
 ("FR-21","Edit rooms, walls, doors and windows by hand","Must","A change is saved only if it adds no error; undo works",A+"building/test_operations.py","Done","MVP"),
 ("FR-22","Change a design by text","Should","'Make the kitchen 2 m wider' gives a preview and a new version; unclear text gives a question",A+"modification/test_modification.py","Done","MVP"),
 ("FR-23","Compare and restore versions","Should","Differences are listed; a restore makes a new version",A+"test_modification_api.py","Done","MVP"),
 ("FR-24","Import a floor plan (DXF, PDF, picture)","Should","The user reviews the result before it is saved; the model is valid",A+"plan_import/test_dxf.py","Done","MVP"),
 ("FR-25","Build a house from photos","Could","The outside is built from the pictures; what was guessed is listed",A+"plan_import/test_shell_reading.py","Done","MVP"),
 ("FR-26","Read plans with our own trained reader, without an AI service","Could","At least 95 % of the rooms of 20 test plans are found, at most 5 % are extra",A+"plan_import/test_own_reader.py","In work","O6"),
 ("FR-27","Offer at least 3 different plans for one wish","Should","3 valid plans, clearly different, for each reference house","T-05: to be written with the feature","Planned","O4"),
 ("FR-28","Export the model as GLB","Should","12 reference houses pass the glTF validator","T-06: to be written with the feature","Planned","O5"),
 ("FR-29","Export the model as IFC","Could","An IFC viewer opens the file with typed walls and rooms","only if time is left","Stretch","O5"),
]
NFR = [
 ("NFR-01","Reproducible","Must","Same specification, seed and engine version give the same model, byte for byte",A+"layout/test_engine.py","Done","O2"),
 ("NFR-02","Valid","Must","100 % of the saved generated models have 0 validation errors",A+"layout/test_invariants.py","Done","O2"),
 ("NFR-03","Fast generation","Should","Specification to model in 10 s or less (p95)","apps/api/evals/proof_of_concept.py","Done","O6"),
 ("NFR-04","Smooth 3D","Should","30 frames per second or more while turning a 2-storey house","T-10: measured in the browser","Open","O6"),
 ("NFR-05","Safe login","Must","argon2id passwords; 15-minute access tokens; a reused refresh token closes the session",A+"test_auth.py","Done","O7"),
 ("NFR-06","No secrets in Git","Must","Keys only in .env; production refuses unsafe settings",A+"test_config.py","Done","O7"),
 ("NFR-07","AI output is not trusted","Must","User text is passed as data; nothing is used before the checks",A+"ai/test_prompts.py","Done","O1"),
 ("NFR-08","One schema","Must","TypeScript types are generated from Python; a difference fails the build",A+"building/test_schema_export.py","Done","O7"),
 ("NFR-09","Old versions stay readable","Must","Models of every older schema version load",A+"building/test_migrations.py","Done","O2"),
 ("NFR-10","Clean module borders","Must","Domain code imports no web, database or AI code (5 import rules)","CI job: lint-imports","Done","O7"),
 ("NFR-11","Easy to use","Should","5 or more test users; mean SUS 68 or more","T-08: usability test","Planned","O3"),
 ("NFR-12","Honest limits","Must","'Conceptual only' notice in the footer and the reports",W+"features/editor/components/ProjectEditor.test.tsx","Done","O7"),
 ("NFR-13","Easy to start","Should","Runs on Windows without Docker, and with Docker Compose","T-10: Docker run not checked yet","Open","O7"),
]
# id, task, owner, optimistic, likely, pessimistic hours, weeks, depends on, serves
TASKS = [
 ("T-01","Hold and analyse 3 or more user interviews",E,10,14,24,"4-5","-","O3"),
 ("T-02","Write 40 test briefs with expected facts",E,6,9,14,"4-5","-","O1, FR-01"),
 ("T-03","Build the evaluation script (briefs to scores)",Z,8,12,20,"5","T-02","O1, FR-02"),
 ("T-04","Measure baseline and LLM; write the result",Z,6,10,18,"6","T-03","O1, O6"),
 ("T-05","Show 3 design options",Z,14,20,32,"6-7","-","O4, FR-27"),
 ("T-06","GLB export and check with the glTF validator",Z,8,12,20,"7-8","-","O5, FR-28"),
 ("T-07","Review login and access security; fix findings",E,8,12,18,"6-7","-","O7, NFR-05"),
 ("T-08","Usability test with 5 or more people (SUS)",E,10,14,22,"8","T-05","O3, NFR-11"),
 ("T-09","Improve our own plan and photo reader",Z,12,18,30,"4-6","-","FR-26"),
 ("T-10","Measure 3D speed; check the Docker start",E,4,6,12,"7","-","NFR-04, NFR-13"),
 ("T-11","Fix bugs found, each with a test first",BOTH,10,14,24,"8-9","T-04, T-08","O7"),
 ("T-12","Write the thesis",BOTH,24,34,50,"6-10","T-01, T-04, T-08","all"),
 ("T-13","Prepare demo, slides and rehearsal",BOTH,8,12,18,"10","T-11, T-12","all"),
 ("T-14","Weekly review, board and supervisor meeting",BOTH,10,14,18,"4-10","-","all"),
]
# id, risk, probability, hours lost, direct cost KZT, owner, response, sign
RISKS = [
 ("R-01","Interviews are held too late or with fewer than 3 people",.5,14,0,E,"Reduce: invite 5 people now; online calls allowed","none booked by the end of week 4"),
 ("R-02","The LLM understands less than 90 % of the facts",.4,24,0,Z,"Reduce: measure early (week 6), then improve the prompt; report the true value","first 10 briefs below 80 %"),
 ("R-03","No money for LLM calls during the evaluation (credits are used up now)",.6,4,15000,Z,"Accept with a cap of 15 000 KZT; the offline interpreter works without cost","balance below the price of one run"),
 ("R-04","The AI provider changes or stops a model",.25,12,0,Z,"Reduce: provider is a setting; two providers and our own reader exist","errors in the weekly run"),
 ("R-05","Too many new features before the evaluation is done",.5,30,0,BOTH,"Avoid: features stop after week 8; T-03 and T-04 come first","T-03 not done in week 5"),
 ("R-06","The work of one student is not visible in Git",.6,20,0,BOTH,"Reduce: each student commits from their own account and reviews the other's pull requests","a week without a commit or review by one of us"),
 ("R-07","Plans and photos are read wrongly",.6,30,0,Z,"Reduce: the user reviews before saving; our own reader stays off until FR-26 is met","rooms found below 95 %"),
 ("R-08","The only development laptop fails",.15,40,250000,Z,"Reduce: push to GitHub at least weekly; the second student can run the project","last push older than 7 days"),
 ("R-09","A student cannot explain a part made with AI help",.3,20,0,BOTH,"Reduce: AI use is declared; one module per week is explained to each other","open questions after the weekly review"),
 ("R-10","A security error in our own login code",.2,16,0,E,"Reduce: T-07; no public server before it is done","a finding of high severity"),
 ("R-11","A picture or 3D model without a suitable licence",.1,10,0,E,"Avoid: only CC0, public domain and CC BY; sources are listed","a file without an entry in ASSETS.md"),
 ("R-12","Exams and holidays take the planned time",.4,20,0,BOTH,"Accept with a reserve; T-07 of FR-29 (IFC) is dropped first","two weeks below 20 team hours"),
]
RISKS[-1] = (*RISKS[-1][:6], "Accept with a reserve; IFC (FR-29) is dropped first", RISKS[-1][7])

# work already in Git: date, what, commit, author of the commit
DONE = [
 ("2026-09-27","Foundations: login, projects, database, CI","d2b3a28",Z),
 ("2026-09-27","Procedural 3D engine and viewer","fa2723c",Z),
 ("2026-09-28","Layout engine: specification to model","66066fb",Z),
 ("2026-09-28","AI generation from text","076bda2",Z),
 ("2026-09-28","Knowledge packs, types and assemblies","9d10661, b0ce43f",Z),
 ("2026-09-29","Geometry constraints; OpenRouter provider; design systems","28fb2bb, f9b02ef, 3fbd3c4",Z),
 ("2026-10-22","Pre-defense 1 documents","1cb4a27",Z),
 ("2026-10-22","Pull request 1 (pre-defense documents) opened and merged","PR 1, 8e48151",E),
 ("2026-11-02","Design quality; plan drawings; editing by hand","5fe9d2a, 2f175b7, 9680973",Z),
 ("2026-11-10","Change by text; compare versions","67bf997",Z),
 ("2026-12-23","Import of plans and photos; design composition","6198417",Z),
 ("2026-12-27","House scan, own plan and roof reader (off by default)","5e5eaff, e1f1de5",Z),
]


def pert(t):
    return (t[3] + 4 * t[4] + t[5]) / 6


def money(v):
    return f"{round(v):,}".replace(",", " ")


def table(head, rows):
    line = lambda r: "| " + " | ".join(str(c).replace("|", "/") for c in r) + " |"  # noqa: E731
    return "\n".join([line(head), "|" + "---|" * len(head), *map(line, rows)]) + "\n"


def write(name, text):
    (HERE / name).write_text(text.strip() + "\n", encoding="utf-8", newline="\n")


total = sum(map(pert, TASKS))
share = {who: sum(pert(t) * (1 if t[2] == who else .5 if t[2] == BOTH else 0) for t in TASKS) for who in (Z, E)}
risk_rows = []
for r in RISKS:
    cost = r[3] * RATE + r[4]
    level = r[2] * cost
    grade = "High" if level >= 30000 else "Medium" if level >= 12000 else "Low"
    risk_rows.append((*r, cost, level, grade))
reserve = sum(r[9] for r in risk_rows)
reserve_hours = sum(r[2] * r[3] for r in RISKS)

req = lambda rows: [(i, t, p, c, f"`{x}`" if "/" in x else x, s, g) for i, t, p, c, x, s, g in rows]  # noqa: E731
HEAD = ("ID", "Requirement", "Priority", "Acceptance criterion", "Acceptance test", "Status", "Goal")
write("01_requirements.md", f"""
# Requirements specification and backlog

State of 27 December 2026. Priorities: MoSCoW, set by the team; they are checked again after the interviews (T-01).
"Goal" is the objective O1-O7 of PA1 (MVP: the agreed first product). The IDs of this list are the valid ones; it
replaces the draft in `docs/pre-defense-1/06_requirements_specification.md`.

## Functional requirements

{table(HEAD, req(FR))}
## Non-functional requirements

{table(HEAD, req(NFR))}
## Product backlog (what is not finished, in order)

{table(("Order","Requirement","Task","Priority"), [(n+1,*x) for n,x in enumerate([
 ("O1: interpretation accuracy on 40 briefs","T-02, T-03, T-04","Must"),
 ("O3: interviews and usability test (NFR-11)","T-01, T-08","Must"),
 ("FR-27 design options","T-05","Should"),("FR-28 GLB export","T-06","Should"),
 ("NFR-05 security review","T-07","Should"),("FR-26 own plan reader","T-09","Could"),
 ("NFR-04, NFR-13 measurements","T-10","Should"),
 ("Bug: a small bedroom window is not reported to the user (found by the proof of concept)","T-11","Should"),
 ("FR-29 IFC export","only if time is left","Could")])])}
""")
write("07_project_plan.md", f"""
# Project plan: effort, schedule, sprints

**Assumption to confirm:** week 4 is 28 December 2026 - 3 January 2027 and the course has 10 weeks.
Effort is a three-point estimate: (optimistic + 4 x likely + pessimistic) / 6. Capacity: 2 students x 16 hours x 7 weeks = 224 hours.

{table(("ID","Task","Owner","Hours (o/l/p)","Estimate","Week","Depends on","Serves"), [(t[0],t[1],t[2],f"{t[3]}/{t[4]}/{t[5]}",f"{pert(t):.1f}",*t[6:]) for t in TASKS])}
Total: **{total:.0f} hours** ({Z} {share[Z]:.0f}, {E} {share[E]:.0f}); reserve against the capacity: {224-total:.0f} hours. The risks
together are worth {reserve_hours:.0f} hours on average (08_risk_register.md), which is more than this reserve: if several happen, T-09 stops first, then T-06.

## Definition of done

Code reviewed by the other student, tests added and passing, lint and type checks clean, documents updated, task moved on the board.
""")
write("08_risk_register.md", f"""
# Risk register

Cost = hours lost x {money(RATE)} KZT + money paid. The hourly value is **our assumption**, only used to compare risks.
Expected loss = probability x cost. High: from 30 000 KZT; medium: from 12 000 KZT; low: below. Reviewed every week (T-14).

{table(("ID","Risk","Probability","Hours","Cost, KZT","Expected loss, KZT","Level","Owner","Response","Warning sign"), [(r[0],r[1],f"{r[2]:.0%}",r[3],money(r[8]),money(r[9]),r[10],r[5],r[6],r[7]) for r in risk_rows])}
Sum of the expected losses: **{money(reserve)} KZT**, of it {reserve_hours:.0f} hours of work.
""")
board = [("Done", d[1], d[3], d[0], d[2]) for d in DONE]
board += [("To do" if t[0] not in ("T-09",) else "In progress", f"{t[0]} {t[1]}", t[2], f"week {t[6]}", t[8]) for t in TASKS]
write("09_task_board.md", f"""
# Task board

"Done" lists only work that is in Git; the name is the author of the commit or pull request. "To do" is the agreed plan.
`task-board.csv` holds the same tasks for an import into GitHub Projects, YouTrack or Trello.

{table(("State","Task","Person","Date or week","Commit / serves"), board)}
""")
with (HERE / "task-board.csv").open("w", encoding="utf-8-sig", newline="") as f:
    csv.writer(f).writerows([("State","Task","Person","Date or week","Commit or goal"), *board])
json.dump({"fr": FR, "nfr": NFR, "tasks": [(*t, round(pert(t), 1)) for t in TASKS], "risks": risk_rows, "total": total,
           "share": share, "reserve": reserve, "reserve_hours": reserve_hours, "done": DONE},
          (HERE.parents[1] / ".tmp" / "pa2-content.json").open("w", encoding="utf-8"), ensure_ascii=False)
print(f"hours {total:.1f}", {k: round(v, 1) for k, v in share.items()}, "reserve", round(reserve), "KZT", round(reserve_hours, 1), "h",
      len(FR), "FR", len(NFR), "NFR", [(r[0], round(r[9]), r[10]) for r in risk_rows])
missing = [x for *_, x, _s, _g in FR + NFR if x.startswith("apps/") and not (HERE.parents[1] / x).is_file()]
print("missing tests:", missing)
