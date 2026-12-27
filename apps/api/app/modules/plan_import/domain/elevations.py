"""Sheet facts → what the builder adds to the floor plan (docs/plan-import.md §6.4). Pure.

The elevations say how many storeys the house has, where its windows are and whether a garage
stands beside it. These hints are read, never measured: storeys and the garage's side come from
the elevations; window and garage positions are fractions of the drawn building width.
"""

from dataclasses import dataclass, field

from app.modules.building.enums import RoomType
from app.modules.layout.config import LayoutConfig
from app.modules.plan_import.domain.complete import ElevationWindows
from app.modules.plan_import.domain.fit import GarageHint
from app.modules.plan_import.domain.frame import PLAN_SIDE, Compass, facade_compass
from app.modules.plan_import.domain.reading import PlanReading
from app.modules.plan_import.domain.sheet import SheetReading

Palette = tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Appearance:
    """Library materials and display colours for the house's outside (decision 22)."""

    facade_material_id: str | None = None
    facade_finish_id: str | None = None
    facade_color: str | None = None
    roof_material_id: str | None = None
    frame_material_id: str | None = None


def _rgb(hex_color: str) -> tuple[int, int, int]:
    return int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)


def nearest(palette: Palette, category: str, color: str, ids: tuple[str, ...] = ()) -> str | None:
    """The library material of `category` (or among `ids`) whose colour is closest."""
    r, g, b = _rgb(color)
    options = [(i, c) for i, cat, c in palette if (i in ids if ids else cat == category)]
    if not options:
        return None
    return min(
        options,
        key=lambda o: (
            sum((x - y) ** 2 for x, y in zip(_rgb(o[1]), (r, g, b), strict=True)),
            o[0],
        ),
    )[0]


#: Pitched roof coverings the colour may choose from.
TILES = ("roof", "roof_brown", "roof_terracotta")
METAL_ROOFS = ("roof_metal_seam", "roof_metal_seam_black", "roof_metal_seam_light")
GREY = 24  # largest difference between a grey's red, green and blue
FRAMES = ("window_frame", "window_frame_white", "window_frame_brown")


def roof_covering(palette: Palette, color: str, material: str | None) -> str | None:
    """The library covering closest to a roof as read: metal for a roof described as metal, and
    never a red or brown tile for a grey roof (light grey is "near" terracotta by distance)."""
    said = (material or "").lower()
    if any(word in said for word in ("metal", "seam", "steel", "zinc")):
        found = nearest(palette, "roofing", color, METAL_ROOFS)
        if found is not None:
            return found
    rgb = _rgb(color)
    grey = max(rgb) - min(rgb) <= GREY
    return nearest(palette, "roofing", color, TILES[:1] if grey else TILES)


def appearance(
    sheet: SheetReading, palette: Palette, config: LayoutConfig
) -> tuple[Appearance, list[str]]:
    facts = sheet.building
    used: list[str] = []
    facade = facts.facade_material
    core = config.facade_materials[facade] if facade else None
    finish = config.facade_finishes[facade] if facade else None
    if facade:
        used.append(
            f"Facade: {facade.value}"
            + (f", colour {facts.facade_color}" if facts.facade_color else "")
            + "."
        )
    elif facts.facade_color:
        used.append(f"Facade colour {facts.facade_color}.")
    roof = (
        roof_covering(palette, facts.roof_color, facts.roof_material) if facts.roof_color else None
    )
    if roof:
        used.append(f"Roof covering: {roof.replace('_', ' ')} (closest to {facts.roof_color}).")
    frame = (
        nearest(palette, "frames", facts.window_frame_color, FRAMES)
        if facts.window_frame_color
        else None
    )
    if frame:
        used.append(f"Window frames: {frame.replace('_', ' ')}.")
    return Appearance(core, finish, facts.facade_color, roof, frame), used


@dataclass
class BuildHints:
    front: Compass = "south"
    storeys: int = 1
    garage: GarageHint | None = None
    windows: ElevationWindows = field(default_factory=dict)
    applied: list[str] = field(default_factory=list)


def build_hints(sheet: SheetReading, view: str, plan: PlanReading) -> BuildHints:
    hints = BuildHints()
    facts = sheet.building
    if facts.plan_front_side is not None:
        hints.front = PLAN_SIDE[facts.plan_front_side]
        hints.applied.append(
            f"Front of the house: the {facts.plan_front_side} side of the plan (from the "
            "elevations)."
        )
    plan_view = next((v for v in sheet.views if v.ref == view), None)
    is_ground = plan_view is None or plan_view.storey_index in (None, 0)
    counts = [e.storeys for e in sheet.elevations if e.storeys] + (
        [facts.storeys] if facts.storeys else []
    )
    storeys = max(counts) if counts else 1
    if storeys > 1 and is_ground:
        hints.storeys = storeys
        hints.applied.append(
            f"{storeys} storeys from the elevations; the plan is the ground floor, the upper "
            "floors stand on its outline (their rooms are not on the sheet)."
        )
    elif storeys > 1:
        hints.applied.append(
            f"The elevations show {storeys} storeys, but this plan is not the ground floor: "
            "it is built as one storey."
        )
    front = sheet.elevation("front")
    has_garage = any(r.room_type == RoomType.GARAGE for r in plan.rooms)
    if front is not None and front.garage is not None and not has_garage and is_ground:
        g = front.garage
        share = g.u1 - g.u0
        side = "left" if (g.u0 + g.u1) / 2 < 0.5 else "right"
        ratio = share / (1 - share) if share < 0.9 else None
        hints.garage = GarageHint(front=hints.front, side=side, width_ratio=ratio)
    elif facts.garage and not has_garage:
        hints.applied.append(
            "A garage is drawn, but its place beside the plan could not be read; left out."
        )
    for e in sheet.elevations:
        if e.facade is None:
            continue
        compass = facade_compass(hints.front, e.facade)
        wins = [(o.storey, o.span.u0, o.span.u1) for o in e.openings if o.kind == "window"]
        if wins and compass not in hints.windows:
            hints.windows[compass] = wins
    if hints.windows and hints.storeys > 1:
        shown = ", ".join(sorted(hints.windows))
        hints.applied.append(f"Upper-floor windows placed as the {shown} elevation(s) show.")
    return hints
