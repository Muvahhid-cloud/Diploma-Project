"""Building elements. Canonical schema — TS types and Zod validators are generated from these.

Every element carries: id, type, name, layer, level_id, position, rotation, dimensions,
material_id, properties, relationships, origin, locked, semantic_key (CLAUDE.md rule 3), and
since schema 1.1.0 an optional `type_ref` into `BuildingModel.types` (building/types.py).

`position` is an element-local anchor whose meaning is defined per type (see each class);
absolute elevation = level.elevation + position.z. Polygon properties (room boundary, slab and
roof outlines) are expressed relative to `position`, rotated by `rotation.z`.
"""

import uuid
from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.modules.building.enums import (
    DoorKind,
    DoorSwing,
    FurnitureKind,
    Layer,
    Origin,
    RailingKind,
    RelationshipKind,
    RoofType,
    RoomType,
    SlabKind,
    StairType,
    WallAlignment,
    WallKind,
    WindowKind,
    Zone,
)
from app.modules.building.primitives import (
    Frozen,
    HexColor,
    MaterialId,
    Meters,
    NonNegativeMeters,
    PositiveMeters,
    Rotation,
    SquareMeters,
    Vec2,
    Vec3,
)
from app.modules.building.specification import WindowStyle
from app.modules.building.types import AssemblyId, TypeId

Polygon = Annotated[list[Vec2], Field(min_length=3)]


class Relationship(Frozen):
    kind: RelationshipKind
    target_id: uuid.UUID


class ElementBase(Frozen):
    id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    layer: Layer
    level_id: uuid.UUID | None
    position: Vec3
    rotation: Rotation
    material_id: MaterialId | None
    relationships: list[Relationship]
    origin: Origin
    locked: bool = False
    semantic_key: str = Field(min_length=1, max_length=200)
    type_ref: TypeId | None = None  # id of a TypeSnapshot in BuildingModel.types (1.1.0)


# --- Wall ----------------------------------------------------------------------------------


class WallDimensions(Frozen):
    length: PositiveMeters
    thickness: PositiveMeters
    height: PositiveMeters


class WallProperties(Frozen):
    wall_kind: WallKind
    alignment: WallAlignment = WallAlignment.CENTER
    load_bearing: bool
    # Face finishes. "left" is the +normal side of the axis (normal = (-sin θ, cos θ)).
    # For exterior walls authored counter-clockwise, left = interior, right = exterior.
    finish_left_id: MaterialId | None
    finish_right_id: MaterialId | None
    # Display colors of the faces (1.2.0, K3 appearance intent): the finish material is drawn in
    # this color. Visual only; the finish material (and anything derived from it) is unchanged.
    finish_left_color: HexColor | None = None
    finish_right_color: HexColor | None = None
    # Base band (1.5.0, a stone or brick plinth): the outer (right) face from the wall's foot up
    # to `plinth_height` is in `plinth_material_id`, drawn slightly proud of the finish. Both or
    # neither; exterior walls only. Appearance only: the core and the finishes are unchanged.
    plinth_height: PositiveMeters | None = None
    plinth_material_id: MaterialId | None = None

    @model_validator(mode="after")
    def _plinth_pair(self) -> "WallProperties":
        if (self.plinth_height is None) != (self.plinth_material_id is None):
            raise ValueError("a plinth needs both its height and its material")
        if self.plinth_height is not None and self.wall_kind != WallKind.EXTERIOR:
            raise ValueError("only exterior walls have a plinth")
        return self


class Wall(ElementBase):
    """Straight wall. position = axis start point; rotation.z = axis direction."""

    type: Literal["wall"] = "wall"
    dimensions: WallDimensions
    properties: WallProperties

    @model_validator(mode="after")
    def _plinth_below_top(self) -> "Wall":
        plinth = self.properties.plinth_height
        if plinth is not None and plinth >= self.dimensions.height:
            raise ValueError("a plinth must stay below the top of its wall")
        return self


# --- Openings --------------------------------------------------------------------------------


class DoorDimensions(Frozen):
    width: PositiveMeters
    height: PositiveMeters
    thickness: PositiveMeters


class DoorProperties(Frozen):
    door_kind: DoorKind
    swing: DoorSwing
    frame_material_id: MaterialId | None


class Door(ElementBase):
    """Door hosted by a wall (relationship hosted_by).

    position is in HOST-WALL-LOCAL coordinates: x = offset of the opening's start edge from the
    wall start along the axis, y = 0, z = 0 (door sill). rotation is unused (zeros).
    """

    type: Literal["door"] = "door"
    dimensions: DoorDimensions
    properties: DoorProperties


class WindowDimensions(Frozen):
    width: PositiveMeters
    height: PositiveMeters


class WindowProperties(Frozen):
    window_kind: WindowKind
    frame_material_id: MaterialId | None
    mullions: int = Field(ge=0, le=12)  # vertical glazing bars; panes = mullions + 1
    # Design size class the engine chose it as (1.2.0): standard | large | panoramic for the
    # main windows of habitable rooms; None for service/stair windows and older models.
    size_class: WindowStyle | None = None
    # A guard built into the glazing (1.5.0): "glass" = a laminated glass guard / balustrade
    # behind an upper-floor pane whose sill is below the profile's guard height. None = none.
    guard: Literal["glass"] | None = None
    # Open shutters beside the window on the facade, in this colour (1.7.0). None = no shutters.
    # Appearance only: their width follows from the free wall (`hosting.shutter_width`).
    shutter_color: HexColor | None = None
    # A window in the triangle of a gable (1.7.0): it is hosted by the gable roof, whose end
    # walls are derived, on this end of it. None = hosted by a wall.
    gable_end: Literal["N", "S", "E", "W"] | None = None


class Window(ElementBase):
    """Window hosted by a wall. position (host-wall-local): x = start offset, z = sill height.
    Hosted by a gable roof (`gable_end`): x = start offset from the left end of the gable as
    seen from outside (the outline's corner), z = sill above the roof's `position.z`."""

    type: Literal["window"] = "window"
    dimensions: WindowDimensions
    properties: WindowProperties


# --- Spaces and horizontal elements -----------------------------------------------------------


class RoomDimensions(Frozen):
    area: SquareMeters  # of `boundary`
    perimeter: PositiveMeters
    height: PositiveMeters  # clear height


class RoomProperties(Frozen):
    room_type: RoomType
    zone: Zone
    boundary: Polygon  # CCW, rectilinear in v1, wall centerlines, relative to position
    floor_material_id: MaterialId | None
    ceiling_assembly_ref: AssemblyId | None = None  # AssemblySnapshot of kind ceiling (1.1.0)


class Room(ElementBase):
    """A space (not a solid). position = origin of `boundary`."""

    type: Literal["room"] = "room"
    dimensions: RoomDimensions
    properties: RoomProperties


class SlabDimensions(Frozen):
    thickness: PositiveMeters
    area: SquareMeters  # outline minus holes


class SlabBase(Frozen):
    """What a ground slab stands on where the ground is lower than the floor (1.7.0): a closed
    base from under the slab down to the ground, `height` below the slab's top."""

    height: PositiveMeters
    material_id: MaterialId
    color: HexColor | None = None


class SlabProperties(Frozen):
    slab_kind: SlabKind
    outline: Polygon  # CCW, relative to position
    holes: list[Polygon]
    base: SlabBase | None = None  # ground slabs only; None = the slab lies on the ground


class Slab(ElementBase):
    """Structural slab. position = outline origin; the TOP face is at position.z (slab hangs
    down by `thickness`)."""

    type: Literal["slab"] = "slab"
    dimensions: SlabDimensions
    properties: SlabProperties


class StairDimensions(Frozen):
    width: PositiveMeters  # of one flight
    run_length: PositiveMeters  # plan length along local x (half turn: flight + landing)
    rise_total: PositiveMeters
    # Half-turn stairs (1.5.0): depth of the landing between the flights, along local x.
    landing_depth: PositiveMeters | None = None


class StairProperties(Frozen):
    stair_type: StairType
    risers: int = Field(ge=2, le=40)
    riser_height: PositiveMeters
    tread_depth: PositiveMeters
    from_level_id: uuid.UUID
    to_level_id: uuid.UUID
    # An outside stair (1.7.0) from the ground up to a ground slab with a base: it starts and
    # arrives on its own level, `rise_total` below the floor.
    outside: bool = False


class Stair(ElementBase):
    """Straight flight: position = bottom corner at the first riser; the flight runs along local
    +x (rotation.z) and spans local +y by `width`. n risers, n-1 treads.

    Half turn (1.5.0, a dog-leg): the first flight (ceil(n/2) risers) runs along +x on local
    y 0..width up to a landing `landing_depth` deep that spans both flights (y 0..2 width); the
    second flight runs back along -x on y width..2 width and arrives beside the start. The plan
    footprint is run_length x 2 width (geometry.stair_parts)."""

    type: Literal["stair"] = "stair"
    dimensions: StairDimensions
    properties: StairProperties

    @model_validator(mode="after")
    def _landing_matches_type(self) -> "Stair":
        half_turn = self.properties.stair_type == StairType.HALF_TURN
        if half_turn != (self.dimensions.landing_depth is not None):
            raise ValueError("landing_depth is given for half-turn stairs only, and always")
        if half_turn and self.properties.risers < 4:
            raise ValueError("a half-turn stair needs at least 4 risers")
        return self


class RoofDimensions(Frozen):
    thickness: PositiveMeters
    overhang: NonNegativeMeters


class RoofNotch(Frozen):
    """A rectangle of a pitched roof that is left open (1.7.0), in the outline's local
    coordinates: a gable or dormer rises through the roof there."""

    x0: Meters
    y0: Meters
    x1: Meters
    y1: Meters


class DormerCheeks(Frozen):
    """The side walls of a dormer (1.7.0), derived like gable triangles: from the eaves of the
    dormer's roof down `height` at its front wall, running back `depth` to where the main roof
    reaches those eaves. `front` is the side the dormer faces."""

    front: Literal["N", "S", "E", "W"]
    height: PositiveMeters
    depth: PositiveMeters


class RoofProperties(Frozen):
    roof_type: RoofType
    outline: Polygon  # eaves outline (incl. overhang), rectangle for pitched roofs in v1
    pitch_deg: float = Field(ge=0, le=60)
    ridge_axis: Literal["x", "y"]
    parapet_height: NonNegativeMeters  # flat roofs only
    # Shed roofs (1.4.0): the side whose eaves are high. The eaves run along `ridge_axis`, so
    # x pairs with N/S and y with E/W. None for every other roof type.
    high_side: Literal["N", "S", "E", "W"] | None = None
    # Flat roofs (1.5.0): material of the roof's edge band (fascia); None = the roof trim.
    fascia_material_id: MaterialId | None = None
    # Gable and shed roofs (1.5.0): material of the derived end walls (gable triangles, the
    # shed's side triangles and high band); None = the supporting walls' finishes (V3).
    gable_material_id: MaterialId | None = None
    # 1.6.0: "band" = a roof band (a skirt roof): a narrow shed strip hung on the outer face of
    # exterior walls, its high side along them, carried by the wall (no `supports`). None = a
    # roof that bears on the walls or posts that support it.
    role: Literal["band"] | None = None
    # Hip roofs (1.6.0): the end that is a gable instead of a hip, where the roof stands against
    # a taller wall (a hipped garage against the house): the ridge runs to that side. The ridge
    # axis is across it (x pairs with E/W, y with N/S). None = hipped at both ends.
    gable_end: Literal["N", "S", "E", "W"] | None = None
    # Pitched roofs (1.7.0): where the covering is cut open for a gable or dormer.
    notches: list[RoofNotch] = Field(default_factory=list, max_length=12)
    # A dormer's roof (1.7.0): its derived side walls. None = not a dormer.
    cheeks: DormerCheeks | None = None


class Roof(ElementBase):
    """Roof. position = outline origin; position.z = top of the roof covering at the eaves."""

    type: Literal["roof"] = "roof"
    dimensions: RoofDimensions
    properties: RoofProperties


class RailingDimensions(Frozen):
    length: PositiveMeters
    height: PositiveMeters


class RailingProperties(Frozen):
    railing_kind: RailingKind
    rise: Meters  # vertical rise over `length` (0 = level; stairs are sloped)
    post_spacing: PositiveMeters


class Railing(ElementBase):
    """Guard rail. position = start of its base line; runs along local +x."""

    type: Literal["railing"] = "railing"
    dimensions: RailingDimensions
    properties: RailingProperties


class ColumnDimensions(Frozen):
    width: PositiveMeters  # local x
    depth: PositiveMeters  # local y (= width for round columns: the diameter)
    height: PositiveMeters


class ColumnProperties(Frozen):
    shape: Literal["square", "round"]


class Column(ElementBase):
    """Free-standing post or column (1.4.0), e.g. under a terrace roof. position = base centre
    (position.z above the level's elevation). It may `supports` a roof or slab it carries."""

    type: Literal["column"] = "column"
    dimensions: ColumnDimensions
    properties: ColumnProperties


class ChimneyDimensions(Frozen):
    width: PositiveMeters  # local x
    depth: PositiveMeters  # local y
    height: PositiveMeters  # from its base to the top of the cap


class ChimneyProperties(Frozen):
    # Display color of the masonry (like a facade color); None = the material's own color.
    finish_color: HexColor | None = None


class Chimney(ElementBase):
    """Chimney stack (1.4.0), from its base on its level up through the floors and the roof.
    position = base centre (position.z above the level's elevation)."""

    type: Literal["chimney"] = "chimney"
    dimensions: ChimneyDimensions
    properties: ChimneyProperties


class FurnitureDimensions(Frozen):
    width: PositiveMeters  # local x
    depth: PositiveMeters  # local y; the front faces local -y
    height: PositiveMeters


class FurnitureProperties(Frozen):
    furniture_kind: FurnitureKind
    # Catalog id of a real GLB/glTF asset. null = procedural placeholder geometry.
    asset_id: str | None


class Furniture(ElementBase):
    """Furniture/fixture placeholder. position = base center on the floor."""

    type: Literal["furniture"] = "furniture"
    dimensions: FurnitureDimensions
    properties: FurnitureProperties


Element = Annotated[
    Wall | Door | Window | Room | Slab | Stair | Roof | Railing | Column | Chimney | Furniture,
    Field(discriminator="type"),
]

ElementType = Literal[
    "wall",
    "door",
    "window",
    "room",
    "slab",
    "stair",
    "roof",
    "railing",
    "column",
    "chimney",
    "furniture",
]
