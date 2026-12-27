"""Draws the PA2 diagrams as SVG (this script is their editable source; the SVG files open in
draw.io or Inkscape too). No dependency: python docs/pa2/diagrams/draw.py"""

from html import escape
from pathlib import Path

BLUE, GREY, GREEN, SAND, WHITE = "#dbe7f6", "#eef0f3", "#e0f0e3", "#faf0d7", "#ffffff"
INK, LINE = "#1d2733", "#44546a"


class Sheet:
    def __init__(self, w: int, h: int) -> None:
        self.w, self.h, self.out = w, h, []

    def text(self, x, y, s, size=15, bold=False, anchor="middle", italic=False, color=INK):
        style = ("font-weight:700;" if bold else "") + ("font-style:italic;" if italic else "")
        self.out.append(
            f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" fill="{color}" '
            f'style="{style}">{escape(s)}</text>'
        )

    def box(self, x, y, w, h, title, lines=(), fill=BLUE, dash=False, stereo=None, size=15):
        d = ' stroke-dasharray="6 5"' if dash else ""
        self.out.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="{fill}" '
            f'stroke="{LINE}" stroke-width="1.5"{d}/>'
        )
        rows = ([("s", stereo)] if stereo else []) + [("t", title)] + [("l", s) for s in lines]
        top = y + h / 2 - len(rows) * (size + 4) / 2 + size
        for n, (kind, s) in enumerate(rows):
            self.text(x + w / 2, top + n * (size + 4), s, size if kind == "t" else size - 2,
                      kind == "t", italic=kind == "s")

    def frame(self, x, y, w, h, title, fill="none"):
        self.out.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" '
            f'stroke="{LINE}" stroke-width="1.5"/>'
        )
        self.text(x + 12, y + 21, title, 15, True, "start")

    def arrow(self, pts, label="", at=None, dash=False, head=True, size=13, anchor="middle"):
        d = ' stroke-dasharray="6 4"' if dash else ""
        m = ' marker-end="url(#a)"' if head else ""
        p = " ".join(f"{x},{y}" for x, y in pts)
        self.out.append(
            f'<polyline points="{p}" fill="none" stroke="{LINE}" stroke-width="1.6"{d}{m}/>'
        )
        if label:
            x, y = at or ((pts[0][0] + pts[-1][0]) / 2, (pts[0][1] + pts[-1][1]) / 2 - 6)
            for n, s in enumerate(label.split("\n")):
                self.text(x, y + n * (size + 3), s, size, anchor=anchor)

    def actor(self, x, y, name, sub=""):
        self.out.append(
            f'<g stroke="{INK}" stroke-width="2" fill="none"><circle cx="{x}" cy="{y}" r="11"/>'
            f'<path d="M{x} {y+11}v27M{x-17} {y+21}h34M{x} {y+38}l-14 21M{x} {y+38}l14 21"/></g>'
        )
        self.text(x, y + 78, name, 14, True)
        if sub:
            self.text(x, y + 94, sub, 12)

    def case(self, x, y, s, rx=118, ry=23, dash=False):
        d = ' stroke-dasharray="6 5"' if dash else ""
        self.out.append(
            f'<ellipse cx="{x}" cy="{y}" rx="{rx}" ry="{ry}" fill="{WHITE if dash else BLUE}" '
            f'stroke="{LINE}" stroke-width="1.5"{d}/>'
        )
        parts = s.split("\n")
        for n, t in enumerate(parts):
            self.text(x, y + 5 - (len(parts) - 1) * 8 + n * 16, t, 14)

    def cylinder(self, x, y, w, h, title, lines=()):
        self.out.append(
            f'<path d="M{x} {y+12}a{w/2} 12 0 0 1 {w} 0v{h-24}a{w/2} 12 0 0 1 -{w} 0z" '
            f'fill="{GREEN}" stroke="{LINE}" stroke-width="1.5"/><path d="M{x} {y+12}'
            f'a{w/2} 12 0 0 0 {w} 0" fill="none" stroke="{LINE}" stroke-width="1.5"/>'
        )
        self.text(x + w / 2, y + 46, title, 15, True)
        for n, s in enumerate(lines):
            self.text(x + w / 2, y + 65 + n * 17, s, 13)

    def save(self, name):
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
            f'width="{self.w}" height="{self.h}" font-family="Arial, sans-serif">'
            f'<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" '
            f'markerHeight="8" orient="auto"><path d="M0 0L10 5L0 10z" fill="{LINE}"/></marker>'
            f'</defs><rect width="100%" height="100%" fill="#fff"/>' + "".join(self.out) + "</svg>"
        )
        Path(__file__).with_name(name + ".svg").write_text(svg, encoding="utf-8", newline="\n")


def context():
    s = Sheet(900, 470)
    s.box(330, 165, 240, 130, "BuildAI 3D", ["web app + API", "text, plan or photo", "to a validated 3D house"],
          stereo="«system»", size=17)
    s.actor(95, 60, "House owner,", "student, designer")
    s.actor(95, 285, "Operator", "(the team)")
    s.box(680, 45, 200, 78, "LLM service", ["OpenRouter / Anthropic"], GREY, stereo="«external»")
    s.box(680, 195, 200, 70, "PostgreSQL 16", ["users, projects, versions"], GREEN)
    s.box(680, 335, 200, 78, "CAD / 3D tools", ["DXF in; GLB out (planned)"], GREY, stereo="«external»")
    s.box(330, 375, 240, 62, "Rules, knowledge, materials", ["versioned data files"], GREEN)
    s.arrow([(150, 95), (240, 95), (330, 185)], "brief, plan, photo, edits", (252, 82))
    s.arrow([(330, 235), (215, 235), (128, 172)], "3D model, plan, report", (218, 254))
    s.arrow([(140, 325), (330, 272)], "settings", (238, 318))
    s.arrow([(570, 190), (680, 95)], "text", (610, 130))
    s.arrow([(680, 112), (570, 212)], "intent only (JSON)", (642, 168), dash=True, anchor="start")
    s.arrow([(570, 262), (680, 240)], "", None)
    s.arrow([(680, 365), (570, 285)], "drawings", (600, 352))
    s.arrow([(450, 375), (450, 295)], "")
    s.save("01-system-context")


def use_cases():
    s = Sheet(900, 560)
    s.frame(190, 14, 520, 532, "BuildAI 3D")
    s.actor(75, 210, "User")
    s.actor(75, 420, "Guest")
    s.actor(815, 100, "LLM service", "«external»")
    s.actor(815, 400, "Operator")
    left = [(68, "Describe a house in text"), (124, "Fill in the\nspecification form"),
            (180, "Import a plan or photo"), (236, "Edit rooms, walls\nand openings"),
            (292, "Change by text (AI)"), (348, "Compare and\nrestore versions"),
            (404, "Get plan as PDF/SVG"), (460, "Inspect model in 3D")]
    for y, t in left:
        s.case(325, y, t)
        s.arrow([(100, 240), (207, y)], head=False)
    s.arrow([(100, 450), (209, 466)], head=False)
    s.case(325, 514, "See 3 design options", dash=True)
    s.arrow([(100, 240), (207, 514)], head=False, dash=True)
    s.case(580, 68, "Answer questions", 108)
    s.case(580, 180, "Generate and\nvalidate the model", 108, 28)
    s.case(580, 292, "Save a new version", 108)
    s.case(580, 430, "Choose the AI\nprovider and rules", 108, 28)
    s.arrow([(472, 68), (443, 68)], "«extend»", (458, 54), dash=True)
    for y in (68, 124, 180):
        s.arrow([(430, y + 9), (482, 168 + (y - 124) / 9)], dash=True)
    s.text(496, 134, "«include»", 13)
    s.arrow([(580, 208), (580, 269)], "«include»", (618, 243), dash=True)
    s.arrow([(443, 236), (490, 276)], dash=True)
    s.arrow([(443, 292), (472, 292)], dash=True)
    s.arrow([(785, 135), (684, 172)], head=False)
    s.arrow([(785, 430), (688, 430)], head=False)
    s.text(580, 522, "dashed = planned for this course", 12, italic=True)
    s.save("02-use-case")


def components():
    s = Sheet(1000, 560)
    s.frame(14, 14, 300, 532, "Web app (Next.js, TypeScript)", "#f7faff")
    s.box(34, 52, 260, 66, "features/*", ["projects, AI, import, editing"])
    s.box(34, 146, 260, 58, "stores", ["Zustand: model, view, edits"])
    s.box(34, 232, 260, 66, "engine/ (pure TypeScript)", ["3D builders, floor-plan drawing"])
    s.box(34, 326, 260, 58, "viewer/", ["React Three Fiber scene"])
    s.box(34, 452, 260, 66, "packages/schema", ["types + checks, generated"], GREEN)
    s.arrow([(164, 118), (164, 146)]); s.arrow([(164, 204), (164, 232)]); s.arrow([(164, 298), (164, 326)])
    s.frame(360, 14, 626, 420, "API (FastAPI, Python): one modular monolith", "#f7faff")
    s.box(380, 52, 150, 66, "Routers", ["/api/v1, login"])
    s.box(565, 52, 195, 66, "ai", ["interpreter, providers"])
    s.box(795, 52, 172, 66, "plan_import", ["DXF, image, photo"])
    s.box(565, 150, 402, 48, "generation / editing / modification services", [], size=14)
    s.frame(380, 226, 587, 124, "Pure domain: no web, database or AI imports (checked in CI)", "#eef5ee")
    s.box(396, 262, 150, 72, "layout", ["seeded search"], GREEN)
    s.box(562, 262, 212, 72, "building", ["model, operations,", "42 constraints"], GREEN)
    s.box(790, 262, 162, 72, "rules, catalog", ["limits, types"], GREEN)
    s.box(380, 374, 587, 44, "repositories (SQLAlchemy): immutable versions", [], size=14)
    s.arrow([(294, 85), (380, 85)], "JSON", (337, 76))
    s.arrow([(530, 85), (565, 85)])
    s.arrow([(662, 118), (662, 150)]); s.arrow([(881, 118), (881, 150)])
    s.arrow([(668, 198), (668, 226)])
    s.arrow([(546, 298), (562, 298)]); s.arrow([(790, 298), (774, 298)])
    s.arrow([(455, 118), (455, 136), (366, 136), (366, 396), (380, 396)], head=True)
    s.box(560, 470, 200, 62, "PostgreSQL 16", ["model stored as JSONB"], GREEN)
    s.box(800, 470, 186, 62, "LLM service", ["external"], GREY)
    s.arrow([(660, 418), (660, 470)])
    s.arrow([(760, 100), (778, 100), (778, 134), (976, 134), (976, 470)], "", None)
    s.arrow([(440, 434), (440, 485), (294, 485)], "generated from the\nPydantic models", (432, 506), dash=True)
    s.save("03-component")


def sequence():
    s = Sheet(1000, 520)
    names = [(80, "User"), (240, "Web app"), (410, "API + pipeline"), (590, "LLM service"),
             (760, "Layout engine"), (920, "Database")]
    for x, n in names:
        s.box(x - 68, 12, 136, 36, n, [], GREY if n == "LLM service" else BLUE)
        s.arrow([(x, 48), (x, 508)], head=False, dash=True)
    def msg(a, b, y, t, back=False):
        s.arrow([(names[a][0], y), (names[b][0], y)], t, ((names[a][0] + names[b][0]) / 2, y - 6), dash=back)
    msg(0, 1, 82, "describes a house")
    msg(1, 2, 112, "POST generation")
    msg(2, 3, 142, "text + schema + rules")
    msg(3, 2, 172, "draft: intent only", True)
    s.box(420, 186, 178, 40, "check: schema, rules", ["(at most 1 repair)"], SAND, size=13)
    s.frame(20, 240, 560, 60, "alt: too little said or a conflict", "none")
    msg(2, 0, 288, "questions; no version is saved", True)
    msg(2, 4, 332, "valid specification + seed")
    s.box(768, 344, 176, 40, "place walls, rooms,", ["openings, stairs, roof"], SAND, size=13)
    msg(4, 2, 402, "building model, unmet wishes", True)
    s.box(420, 414, 178, 28, "validate_model", [], SAND, size=13)
    msg(2, 5, 462, "save new immutable version")
    msg(2, 1, 480, "model JSON", True)
    msg(1, 0, 500, "3D house, plan, report", True)
    s.save("04-sequence-generate")


def data():
    s = Sheet(1000, 450)
    def table(x, y, w, name, rows, fill=GREEN):
        h = 30 + 19 * len(rows)
        s.out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="#fff" stroke="{LINE}" stroke-width="1.5"/>'
                     f'<rect x="{x}" y="{y}" width="{w}" height="25" rx="4" fill="{fill}" stroke="{LINE}" stroke-width="1.5"/>')
        s.text(x + w / 2, y + 18, name, 14, True)
        for n, r in enumerate(rows):
            s.text(x + 9, y + 43 + 19 * n, r, 13, anchor="start")
    s.text(20, 24, "Stored tables (ER)", 15, True, "start")
    table(20, 40, 170, "users", ["PK id", "email, password hash"])
    table(20, 165, 170, "refresh_tokens", ["PK id, FK user_id", "token hash, family"])
    table(250, 40, 190, "projects", ["PK id, FK owner_id", "name, currency", "rules_profile_id"])
    table(250, 185, 190, "project_versions", ["PK id, FK project_id", "number, seed", "spec JSONB", "model JSONB", "engine version"])
    table(20, 330, 170, "ai_generations", ["PK id, FK project_id", "prompt, stage, tokens"])
    table(250, 350, 190, "ai_runs / jobs", ["FK generation / project", "provider, duration"])
    s.arrow([(190, 70), (250, 70)], "1    *", (220, 63), head=False)
    s.arrow([(105, 108), (105, 165)], "1  *", (124, 142), head=False)
    s.arrow([(345, 127), (345, 185)], "1  *", (364, 161), head=False)
    s.arrow([(250, 105), (215, 105), (215, 350), (190, 350)], "1  *", (228, 300), head=False)
    s.arrow([(190, 385), (250, 385)], "1    *", (220, 378), head=False)
    s.out.append(f'<path d="M475 20V430" stroke="{LINE}" stroke-dasharray="4 4"/>')
    s.text(500, 24, "Inside the model JSON (class view)", 15, True, "start")
    table(500, 40, 200, "BuildingSpecification", ["storeys, area, rooms", "style, wishes (MUST/SHOULD)"], BLUE)
    table(770, 40, 210, "BuildingModel", ["levels, types", "seed, engine version"], BLUE)
    table(770, 170, 210, "Element", ["id, semantic_key, locked", "position, dimensions", "material, relationships"], BLUE)
    table(500, 180, 200, "Operation (typed)", ["move_wall, add_opening,", "resize_room, set_room_type …"], SAND)
    s.arrow([(700, 78), (770, 78)], "engine", (735, 70))
    s.arrow([(875, 108), (875, 170)], "1  *", (894, 143), head=False)
    s.arrow([(700, 215), (770, 215)], "changes", (735, 207))
    for x, n in ((500, "Wall"), (584, "Room"), (668, "Opening"), (752, "Slab"), (836, "Stair"), (920, "Roof …")):
        s.box(x, 345, 72, 34, n, [], BLUE, size=13)
        s.arrow([(x + 36, 345), (x + 36, 312), (875, 312)], head=False)
    s.arrow([(875, 312), (875, 257)])
    s.arrow([(704, 379), (704, 408), (536, 408), (536, 379)], "hosted_by", (620, 402))
    s.save("05-data-model")


if __name__ == "__main__":
    for draw in (context, use_cases, components, sequence, data):
        draw()
