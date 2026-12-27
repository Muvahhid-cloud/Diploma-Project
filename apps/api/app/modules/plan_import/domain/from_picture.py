"""A house from pictures alone (docs/plan-import.md §6.6, user request 2026-11-16).

When a sheet shows the building only as photos, renders or elevations, there is no floor plan
to read rooms from. The facts the AI read (storeys, roof, garage, facade, colours, the estimated
facade widths and bedroom count) become a `BuildingSpecification` — intent only — and the
deterministic layout engine designs the plan, exactly as for a described house. Every estimate
is recorded as an assumption and listed in the review. Pure: no I/O.
"""

import re
from dataclasses import dataclass, field

from app.modules.building.elements import Element, Roof, Window
from app.modules.building.enums import RoofType, RoomType
from app.modules.building.essentials import complete_essentials
from app.modules.building.model import BuildingModel
from app.modules.building.specification import (
    ArchitecturalStyle,
    Assumption,
    BuildingSpecification,
    Composition,
    DesignIntent,
    Features,
    FootprintShape,
    Garage,
    RoofSpec,
    RoomRequirement,
    SpecRoomType,
    Style,
    Targets,
)
from app.modules.plan_import.domain.elevations import Appearance
from app.modules.plan_import.domain.reading import PlanReading
from app.modules.plan_import.domain.sheet import SheetReading

#: Views a house can be seen on without a floor plan.
PICTURE_KINDS = ("render", "elevation", "section")
#: Gross floor area range the estimate is kept in (the engine designs within the rules anyway).
MIN_GROSS_M2 = 60.0
MAX_GROSS_M2 = 450.0
#: Area an attached one-car garage takes out of the estimated footprint.
GARAGE_AREA_M2 = 21.0


@dataclass
class PictureSpec:
    #: Specifications to try in order: the closest to the picture first, then looser ones
    #: (size limits dropped) when the engine finds no valid plan for the stricter one.
    attempts: list[BuildingSpecification]
    applied: list[str] = field(default_factory=list)


def shows_the_house(sheet: SheetReading) -> bool:
    """True if the sheet shows the main building at all (a picture or elevation of it)."""
    return any(v.main_building and v.kind in PICTURE_KINDS for v in sheet.views)


def _bedrooms(storeys: int, gross: float | None) -> int:
    if gross is None:
        return 2 if storeys == 1 else 3
    per = 35.0 if storeys == 1 else 45.0  # gross m² per bedroom, typical for family houses
    return max(1, min(6, round(gross / per)))


#: Gross m² per bedroom above which a large house also gets a study and a second bathroom
#: (otherwise the engine would share the area among a few oversized rooms).
SPACIOUS_M2_PER_BEDROOM = 60.0


def _program(storeys: int, bedrooms: int, gross: float | None) -> list[RoomRequirement]:
    spacious = gross is not None and gross / bedrooms > SPACIOUS_M2_PER_BEDROOM
    baths = 2 if bedrooms >= 4 or spacious else 1
    extra = [RoomRequirement(key="study", type=SpecRoomType.STUDY, level=0)] if spacious else []
    if storeys == 1:
        return [
            RoomRequirement(key="living", type=SpecRoomType.LIVING, level=0),
            RoomRequirement(
                key="kitchen", type=SpecRoomType.KITCHEN, level=0, adjacent_to=["dining"]
            ),
            RoomRequirement(key="dining", type=SpecRoomType.DINING, level=0),
            RoomRequirement(key="bedroom", type=SpecRoomType.BEDROOM, count=bedrooms, level=0),
            RoomRequirement(key="bathroom", type=SpecRoomType.BATHROOM, count=baths, level=0),
            RoomRequirement(key="storage", type=SpecRoomType.STORAGE, level=0),
            *extra,
        ]
    upper = 1 if storeys == 2 else None  # three storeys: the engine spreads the bedrooms
    return [
        RoomRequirement(key="living", type=SpecRoomType.LIVING, level=0),
        RoomRequirement(key="kitchen", type=SpecRoomType.KITCHEN, level=0, adjacent_to=["dining"]),
        RoomRequirement(key="dining", type=SpecRoomType.DINING, level=0),
        RoomRequirement(key="wc", type=SpecRoomType.WC, level=0),
        RoomRequirement(key="storage", type=SpecRoomType.STORAGE, level=0),
        *extra,
        RoomRequirement(key="bedroom", type=SpecRoomType.BEDROOM, count=bedrooms, level=upper),
        RoomRequirement(key="bathroom", type=SpecRoomType.BATHROOM, count=baths, level=upper),
    ]


# Room types a drawn plan names that the spec can request (circulation, garage and outdoor
# rooms come from the engine and `features`).
_PLAN_TYPES: dict[RoomType, SpecRoomType] = {
    RoomType.LIVING: SpecRoomType.LIVING,
    RoomType.DINING: SpecRoomType.DINING,
    RoomType.KITCHEN: SpecRoomType.KITCHEN,
    RoomType.OPEN_KITCHEN_LIVING: SpecRoomType.OPEN_KITCHEN_LIVING,
    RoomType.BEDROOM: SpecRoomType.BEDROOM,
    RoomType.BATHROOM: SpecRoomType.BATHROOM,
    RoomType.EN_SUITE: SpecRoomType.BATHROOM,
    RoomType.WC: SpecRoomType.WC,
    RoomType.STUDY: SpecRoomType.STUDY,
    RoomType.LAUNDRY: SpecRoomType.LAUNDRY,
    RoomType.UTILITY: SpecRoomType.UTILITY,
    RoomType.STORAGE: SpecRoomType.STORAGE,
    RoomType.WALK_IN_CLOSET: SpecRoomType.STORAGE,
    RoomType.PLANT_ROOM: SpecRoomType.PLANT_ROOM,
}
_CARS = re.compile(r"([1-4])\s*-?\s*(?:car|cas|авто|маш)", re.IGNORECASE)


@dataclass
class PlanProgram:
    """The rooms a drawn plan names (N4 step 2 fallback): used when the drawing's geometry
    cannot become a valid house, so BuildAI designs one with the same rooms."""

    rooms: list[RoomRequirement]
    garage_cars: int | None
    bedrooms: int
    notes: list[str] = field(default_factory=list)


def program_from_plan(reading: PlanReading, storeys: int) -> PlanProgram:
    rooms: list[RoomRequirement] = []
    garage: int | None = None
    keys: set[str] = set()
    for r in reading.rooms:
        if r.room_type == RoomType.GARAGE:
            found = _CARS.search(r.name)
            garage = max(garage or 0, int(found.group(1)) if found else 1)
            continue
        kind = _PLAN_TYPES.get(r.room_type) if r.room_type else None
        if kind is None:
            continue  # entrance, hall, corridor, stair, outdoor, unreadable: the engine's
        base = re.sub(r"[^a-z0-9]+", "_", r.name.lower()).strip("_") or kind.value
        if not base[0].isalpha():
            base = f"r_{base}"
        key, n = base[:36], 2
        while key in keys:
            key, n = f"{base[:33]}_{n}", n + 1
        keys.add(key)
        # On a house of several storeys the private rooms may go upstairs (the sheet's other
        # floors are not drawn); the day rooms stay on the ground floor the plan shows.
        private = kind in (SpecRoomType.BEDROOM, SpecRoomType.BATHROOM, SpecRoomType.STUDY)
        rooms.append(
            RoomRequirement(
                key=key,
                type=kind,
                name=r.name.strip().capitalize()[:80],
                level=None if private and storeys > 1 else 0,
            )
        )
    bedrooms = sum(1 for r in rooms if r.type == SpecRoomType.BEDROOM)
    notes = [f"Rooms from the drawn plan: {', '.join(r.name or r.key for r in rooms)}."]
    if bedrooms == 0:
        # A ground-floor plan without bedrooms: they are upstairs (or added on one storey).
        bedrooms = 3 if storeys > 1 else 2
        level = 1 if storeys == 2 else (None if storeys > 2 else 0)
        rooms.append(
            RoomRequirement(key="bedroom", type=SpecRoomType.BEDROOM, count=bedrooms, level=level)
        )
        rooms.append(
            RoomRequirement(
                key="bathroom_bedrooms", type=SpecRoomType.BATHROOM, count=1, level=level
            )
        )
        notes.append(
            f"The plan shows no bedrooms: {bedrooms} bedrooms and a bathroom were added"
            + (" upstairs." if storeys > 1 else ".")
        )
    # Rooms every home needs that the plan does not name (building/essentials.py).
    draft = BuildingSpecification(
        name="Plan program", targets=Targets(storeys=max(1, min(3, storeys))), rooms=rooms
    )
    completed, added = complete_essentials(draft)  # day rooms it adds go on the ground floor
    notes += added
    return PlanProgram(list(completed.rooms), garage, bedrooms, notes)


def spec_from_pictures(
    sheet: SheetReading,
    *,
    name: str,
    storey_height: float | None,
    roof_type: RoofType,
    roof_pitch_deg: float | None,
    block: tuple[float, float] | None = None,
    wall_thickness: float = 0.3,
    plan: PlanProgram | None = None,
) -> PictureSpec:
    """The house the pictures show, as a specification (and what was used, for the review).

    `storey_height`, `roof_type` and `roof_pitch_deg` are the sheet choices already resolved
    (written heights, the user's input); the rest comes from the facts read here."""
    b = sheet.building
    applied: list[str] = []
    assumptions: list[Assumption] = []
    storeys = max(1, min(3, b.storeys or 1))
    if b.storeys and b.storeys > 3:
        applied.append(f"The pictures show {b.storeys} storeys; up to 3 can be designed.")
    width, depth = block or (b.estimated_width_m, b.estimated_depth_m)
    gross: float | None = None
    if block is not None:
        # The main block from the elevations' massing, on wall centrelines (as the engine
        # measures); lower wings and terraces are added beside it afterwards.
        cw, cd = block[0] - wall_thickness, block[1] - wall_thickness
        gross = round(max(MIN_GROSS_M2, min(MAX_GROSS_M2, cw * cd * storeys)))
        applied.append(
            f"Main block about {block[0]:.2f} x {block[1]:.2f} m, so about {gross:.0f} m²."
        )
        assumptions.append(
            Assumption(
                path="/targets/gross_floor_area_m2",
                value=gross,
                reason=f"The main block on the elevations: {block[0]:.2f} x {block[1]:.2f} m.",
            )
        )
    elif width and depth:
        footprint = width * depth - (GARAGE_AREA_M2 if b.garage else 0.0)
        gross = round(max(MIN_GROSS_M2, min(MAX_GROSS_M2, footprint * storeys)))
        applied.append(
            f"Size from the pictures: about {width:.1f} x {depth:.1f} m, so about {gross:.0f} m² "
            f"over {storeys} storey(s)."
        )
        assumptions.append(
            Assumption(
                path="/targets/gross_floor_area_m2",
                value=gross,
                reason=f"Estimated from the pictures: facades about {width:.1f} x {depth:.1f} m.",
            )
        )
    bedrooms = (
        plan.bedrooms if plan is not None else (b.estimated_bedrooms or _bedrooms(storeys, gross))
    )
    if plan is not None:
        source = " on the plan (or added where it shows none)."
        reason = "From the drawn plan."
    elif b.estimated_bedrooms:
        source = " as estimated from the pictures."
        reason = "Not visible on the pictures: estimated by the AI."
    else:
        source = ", a typical number."
        reason = "Not visible on the pictures: typical for the size."
    applied.append(f"{bedrooms} bedroom(s){source}")
    assumptions.append(Assumption(path="/rooms/bedroom/count", value=bedrooms, reason=reason))
    style = Style(
        architectural_style=b.architectural_style or ArchitecturalStyle.MODERN,
        roof=RoofSpec(type=roof_type, pitch_deg=roof_pitch_deg),
        **({"facade_material": b.facade_material} if b.facade_material else {}),
    )
    rooms = plan.rooms if plan is not None else _program(storeys, bedrooms, gross)
    cars = plan.garage_cars if plan is not None and plan.garage_cars else (1 if b.garage else None)
    # The porch and balconies the pictures show (1.5.0): balconies only on storeys built.
    balconies = [bal for bal in b.balconies if bal.level < storeys]
    features = Features(
        garage=Garage(cars=min(3, cars), integrated=bool(b.garage_integrated)) if cars else None,
        porch=b.porch,
        balconies=balconies,
    )
    if b.porch is not None:
        applied.append(
            f"A covered porch at the entrance ({b.porch.roof} roof, "
            f"{b.porch.posts} posts), as the pictures show."
        )
    if balconies:
        applied.append(
            f"{len(balconies)} balcony(ies) as the pictures show"
            + (" (covered)." if any(x.covered for x in balconies) else ".")
        )
    if plan is not None:
        applied += plan.notes
    # The look read from the pictures (N4 step 2) goes into the spec: the layout engine builds
    # it like a text prompt's composition (docs/3d-engine.md §16.21).
    design = DesignIntent(
        facade_color=b.facade_color,
        footprint_shape=FootprintShape.RECTANGULAR,
        composition=b.composition,
    )
    if b.composition is not None:
        applied.append(
            "The look from the pictures (volumes, skins, glazing, roof edge) is built as "
            "a design composition."
        )
    description = (
        "Designed from pictures of the house (no floor plan on the sheet): "
        + "; ".join(v.summary for v in sheet.views if v.main_building)[:1800]
    )

    def spec(**targets: float | None) -> BuildingSpecification:
        return BuildingSpecification(
            name=name,
            description=description,
            targets=Targets(
                storeys=storeys,
                **({"floor_to_floor_height_m": storey_height} if storey_height else {}),
                **{k: v for k, v in targets.items() if v is not None},
            ),
            style=style,
            rooms=rooms,
            features=features,
            design=design,
            assumptions=assumptions,
        )

    attempts = []
    if block is not None and gross is not None:
        cw, cd = block[0] - wall_thickness, block[1] - wall_thickness
        for slack in (0.3, 0.8):
            attempts.append(
                spec(
                    gross_floor_area_m2=gross,
                    max_footprint_width_m=round(cw + slack, 2),
                    max_footprint_depth_m=round(cd + slack, 2),
                )
            )
        attempts.append(spec(gross_floor_area_m2=gross))
    elif gross is not None and width and depth:
        # A little room around the estimate: the engine designs on its own grid.
        attempts.append(
            spec(
                gross_floor_area_m2=gross,
                max_footprint_width_m=round(width + 1.5, 1),
                max_footprint_depth_m=round(depth + 1.5, 1),
            )
        )
        attempts.append(spec(gross_floor_area_m2=gross))
    attempts.append(spec())
    return PictureSpec(attempts, applied)


def apply_look(model: BuildingModel, look: Appearance) -> BuildingModel:
    """Roof covering (pitched roofs) and window frames chosen from the pictures' colours. The
    facade material and colour are already in the specification (the engine applies them)."""
    if not (look.roof_material_id or look.frame_material_id):
        return model
    out: list[Element] = []
    for e in model.elements:
        if (
            isinstance(e, Roof)
            and look.roof_material_id
            and e.properties.roof_type != RoofType.FLAT
        ):
            e = e.model_copy(update={"material_id": look.roof_material_id})
        elif isinstance(e, Window) and look.frame_material_id:
            e = e.model_copy(
                update={
                    "properties": e.properties.model_copy(
                        update={"frame_material_id": look.frame_material_id}
                    )
                }
            )
        out.append(e)
    return model.model_copy(update={"elements": out})


def spec_from_shell(
    sheet: SheetReading,
    *,
    name: str,
    storey_height: float | None,
    plan: PlanProgram | None = None,
    known_width_m: float | None = None,
) -> PictureSpec | None:
    """Shell-first (S2, decision 25): the shell the AI read becomes the spec's `shell`, so the
    house is built from the outside in (layout/shell.py); the room program is the same as for
    the pictures-only path. None when the reading has no shell. `known_width_m` (the user's one
    known size: the house's overall width along the street) scales the whole shell."""
    b = sheet.building
    shell = b.shell
    if shell is None:
        return None
    applied: list[str] = []
    if known_width_m is not None:
        x0 = min(v.x_m for v in shell.volumes)
        x1 = max(v.x_m + v.width_m for v in shell.volumes)
        if x1 - x0 > 0:
            k = known_width_m / (x1 - x0)
            shell = shell.model_copy(
                update={
                    "volumes": [
                        v.model_copy(
                            update={
                                "x_m": round(v.x_m * k, 3),
                                "y_m": round(v.y_m * k, 3),
                                "width_m": round(v.width_m * k, 3),
                                "depth_m": round(v.depth_m * k, 3),
                            }
                        )
                        for v in shell.volumes
                    ]
                }
            )
            applied.append(
                f"The house was scaled to the known width of {known_width_m:.2f} m "
                f"(x{k:.2f} on the sizes read)."
            )
    storeys = shell.storeys
    house = [v for v in shell.volumes if not v.garage]
    footprint = sum(v.width_m * v.depth_m for v in house if v.base_storey == 0)
    gross = round(
        max(
            MIN_GROSS_M2,
            min(MAX_GROSS_M2, sum(v.width_m * v.depth_m * v.storeys for v in house)),
        )
    )
    main = max(house, key=lambda v: (v.width_m * v.depth_m * v.storeys, -shell.volumes.index(v)))
    picture = spec_from_pictures(
        sheet.model_copy(
            update={"building": b.model_copy(update={"storeys": storeys, "composition": None})}
        ),
        name=name,
        storey_height=storey_height,
        roof_type=main.roof.type,
        # The shell has its own, possibly steeper, roof; the spec-wide pitch ends at its limit.
        roof_pitch_deg=min(main.roof.pitch_deg, 45.0) if main.roof.pitch_deg else None,
        plan=plan,
    )
    base = picture.attempts[-1]  # no size limits: the shell sets the size
    garage_boxes = [v for v in shell.volumes if v.garage]
    features = base.features
    if garage_boxes and features.garage is None:
        features = features.model_copy(update={"garage": Garage(cars=1)})
    if not garage_boxes and features.garage is not None:
        # A garage the facts mention but no garage box was read: the shell decides.
        features = features.model_copy(update={"garage": None})
    composition = b.composition
    kept = (
        Composition(plinth=composition.plinth, gable_skin=composition.gable_skin)
        if composition is not None and (composition.plinth or composition.gable_skin)
        else None
    )
    evidence = {e.part: e.basis for e in b.shell_evidence}
    guessed = [
        v.key for i, v in enumerate(shell.volumes) if evidence.get(f"/volumes/{i}") == "guessed"
    ]
    assumptions = [
        *(a for a in base.assumptions if a.path != "/targets/gross_floor_area_m2"),
        Assumption(
            path="/targets/gross_floor_area_m2",
            value=gross,
            reason=f"The volumes read from the pictures ({footprint:.0f} m² on the ground).",
        ),
        *(
            Assumption(
                path=f"/shell/volumes/{i}",
                value=v.key,
                reason=f"Not visible on the pictures: {v.key} was guessed by the AI.",
            )
            for i, v in enumerate(shell.volumes)
            if v.key in guessed
        ),
    ]
    spec = base.model_copy(
        update={
            "schema_version": "1.7.0",
            "targets": base.targets.model_copy(
                update={
                    "storeys": storeys,
                    "gross_floor_area_m2": gross,
                    "max_footprint_width_m": None,
                    "max_footprint_depth_m": None,
                }
            ),
            "features": features,
            "design": base.design.model_copy(
                update={"composition": kept, "footprint_shape": None, "massing": None}
            ),
            "shell": shell,
            "assumptions": assumptions[:50],
        }
    )
    spec = BuildingSpecification.model_validate(spec.model_dump())  # re-run every validator
    applied += [
        f"Built shell-first from the pictures: {len(shell.volumes)} volume(s) as read "
        f"({', '.join(v.key for v in shell.volumes)}), {storeys} storey(s).",
        *[a for a in picture.applied if not a.startswith("Size from the pictures")],
    ]
    if guessed:
        applied.append(f"Guessed, not seen: {', '.join(guessed)}.")
    if b.shell_dropped:
        applied.append("Left out of the shell as read (not valid): " + "; ".join(b.shell_dropped))
    return PictureSpec([spec], applied)
