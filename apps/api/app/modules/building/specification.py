"""BuildingSpecification: what the client wants (intent), not geometry (docs/building-model.md §2).

Produced by a form today and by the AI interpreter later; consumed by the layout engine.
It never contains coordinates, wall geometry or element ids. Every vocabulary is closed (enums)
so both people and models can only ask for things the engine knows how to build.

Tier-1 validation (types, enums, ranges, required fields) is this Pydantic schema. Tier-2
(semantic, against the active BuildingRulesProfile) lives in `app.modules.rules.spec_checks`,
tier-3 (feasibility) in the layout engine.
"""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.building.enums import RoofType

SPEC_SCHEMA_VERSION = "1.7.0"
# 1.7.0 (additive): low eaves (`shell.volumes[].roof.eaves_m`: the top storey partly inside the
# roof) and dormers with a lean-to roof (`shell.gables[].type`).
# 1.6.0 (S1, decision 25, additive): `shell` — the house as its outside shell: boxes (volumes)
# with a position and size in metres, storeys and one roof each; roof bands along chosen faces;
# skins and window patterns per face; the entrance and garage door. The engine builds the shell
# (walls, slabs, roofs) deterministically and fits the rooms into it (S3).
# 1.5.0 (N4 step 6, additive): design.composition.roofs — one roof per volume (main block, wing
# of an L/T plan, attached garage), each with its own type, pitch, ridge direction and covering;
# features.porch roof (flat/gable/shed), covering and posts (metal/timber/stone); covered
# balconies (features.balconies[].covered: a roof on posts over the balcony); composition.plinth
# (a stone/brick base band) and composition.gable_skin (cladding of the roofs' gable ends);
# composition.projections (a part of a facade brought forward: a front wing or bay);
# features.garage.integrated (the garage inside the house, under the upper storey).
# 1.4.0 (N4, decision 24, additive): design.composition — the house as combinable parts: main
# volume size, upper-volume offsets per facade, face designs (skin + opening pattern per facade
# and storey), roof edge; facade finishes dark_metal and stone.
# 1.2.0 (Design Intelligence V1, additive): rooms[].max_area_m2 (permissible area range),
# rooms[].separate_from, design.priorities, requirements[] (priority + origin of spec values),
# design.footprint_shape (V1.1, added before 1.2.0 was released; values t_shape, u_shape and
# courtyard added in V1.3, still before release - additive enum values).
# 1.1.0 (K3, additive): style.design_system, design (facade color, window intent), rooms[].faces.
# Every added field is optional / empty by default with "not requested" meaning, so an older
# document is a valid newer document with unchanged meaning.
SUPPORTED_SPEC_VERSIONS = ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.5.0", "1.6.0", "1.7.0")

KEY_PATTERN = r"^[a-z][a-z0-9_]*$"
SpecKey = Annotated[str, Field(pattern=KEY_PATTERN, min_length=1, max_length=40)]
# Design-system id, e.g. "modern-minimal" (catalog record; availability is checked in tier 2).
DesignSystemRef = Annotated[
    str, Field(pattern=r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$", min_length=2, max_length=64)
]
# A palette color name ("yellow", "warm_beige") or "#rrggbb". The name is resolved against the
# fixed palette in building/appearance.py by tier-2 checks (APPEARANCE_INVALID otherwise).
ColorValue = Annotated[str, Field(pattern=r"^(#[0-9a-f]{6}|[a-z][a-z_]{1,30})$")]


class SpecModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ArchitecturalStyle(StrEnum):
    MODERN = "modern"
    MINIMALIST = "minimalist"
    CONTEMPORARY = "contemporary"
    CLASSIC = "classic"
    TRADITIONAL = "traditional"
    SCANDINAVIAN = "scandinavian"
    INDUSTRIAL = "industrial"
    MEDITERRANEAN = "mediterranean"
    LUXURY = "luxury"


class InteriorStyle(StrEnum):
    MINIMALIST = "minimalist"
    MODERN = "modern"
    CLASSIC = "classic"
    SCANDINAVIAN = "scandinavian"
    INDUSTRIAL = "industrial"
    LUXURY = "luxury"
    COZY = "cozy"


class WindowStyle(StrEnum):
    STANDARD = "standard"
    LARGE = "large"
    PANORAMIC = "panoramic"


class FacadeMaterial(StrEnum):
    """High-level facade choice; the layout engine maps it to material-library ids."""

    RENDER = "render"
    BRICK = "brick"
    CONCRETE = "concrete"
    TIMBER = "timber"


class FacadeFinish(StrEnum):
    """A visible facade finish a zone of the facade can be clad in (1.3.0). Appearance only:
    the wall core keeps `style.facade_material`; LayoutConfig maps each to a library id."""

    WHITE_PLASTER = "white_plaster"
    GRAPHITE_CONCRETE_PANELS = "graphite_concrete_panels"
    EXPOSED_CONCRETE = "exposed_concrete"
    LIGHT_OAK_CLADDING = "light_oak_cladding"
    TIMBER_CLADDING = "timber_cladding"
    BRICK = "brick"
    DARK_METAL = "dark_metal"  # 1.4.0
    STONE = "stone"  # 1.4.0


class OpeningPattern(StrEnum):
    """How the openings of a face are made (1.4.0, design.composition.faces)."""

    PUNCHED = "punched"  # separate windows (the engine's own placement)
    RIBBON = "ribbon"  # continuous horizontal strips, one per room
    GLASS_WALL = "glass_wall"  # floor-to-ceiling glass across each room's whole face
    SOLID = "solid"  # no windows, where every room behind keeps its daylight elsewhere


class FrameFinish(StrEnum):
    """Window/door frames and exterior metalwork (railings, canopy) (1.3.0)."""

    ANTHRACITE = "anthracite"
    BLACK = "black"
    WHITE = "white"
    BROWN = "brown"


class RoomGlazing(StrEnum):
    """How a room's outside windows are made (1.3.0); applied after the layout, kept only
    where the rules profile stays met (guard sills on upper floors are never lowered)."""

    STANDARD = "standard"
    FLOOR_TO_CEILING = "floor_to_ceiling"  # glazed from the floor to just under the ceiling
    SHOPFRONT = "shopfront"  # one wide floor-to-ceiling glazing on the room's `faces` facade
    RIBBON = "ribbon"  # a continuous horizontal strip, high sill, as wide as the room


class FinishLevel(StrEnum):
    ECONOMY = "economy"
    STANDARD = "standard"
    PREMIUM = "premium"


class SpecRoomType(StrEnum):
    """Room types a specification may request. Circulation (entrance hall, corridors, stair
    core), the garage, balconies and terraces are produced by the engine from `features`."""

    BEDROOM = "bedroom"
    BATHROOM = "bathroom"
    WC = "wc"
    KITCHEN = "kitchen"
    LIVING = "living"
    DINING = "dining"
    OPEN_KITCHEN_LIVING = "open_kitchen_living"
    STUDY = "study"
    LAUNDRY = "laundry"
    UTILITY = "utility"
    STORAGE = "storage"
    PLANT_ROOM = "plant_room"


class FacadeSide(StrEnum):
    """Semantic facade of the house (building/facades.py). The street is on the model's south
    side (-y): front = street/entrance side, rear = garden/backyard side, left/right as seen
    from the street."""

    FRONT = "front"
    REAR = "rear"
    LEFT = "left"
    RIGHT = "right"


class RoomFeature(StrEnum):
    """Rooms attached to a bedroom and reached through it."""

    EN_SUITE = "en_suite"
    WALK_IN_CLOSET = "walk_in_closet"


class DesignPriority(StrEnum):
    """What the client cares about most (1.2.0). Each one raises the weight of the matching
    criterion in candidate evaluation (building/evaluation.py) and can select layout patterns;
    none of them is a hard requirement."""

    DAYLIGHT = "daylight"  # habitable rooms on facades, glazing
    PRIVACY = "privacy"  # bedrooms away from living spaces and the street
    GARDEN_CONNECTION = "garden_connection"  # living spaces on the garden (rear) side
    COMPACTNESS = "compactness"  # compact footprint, little circulation
    OPEN_PLAN = "open_plan"  # living, dining and kitchen as one connected space


class FootprintShape(StrEnum):
    """Footprint topology the client asks for (1.2.0). Recording a shape does not mean the
    engine can build it: what each shape needs and whether a generator exists is in
    building/footprint.py CAPABILITIES (docs/3d-engine.md §16.12). An unsupported shape is
    still recorded, so it is reported honestly instead of being dropped."""

    RECTANGULAR = "rectangular"
    L_SHAPE = "l_shape"
    T_SHAPE = "t_shape"  # one wing from the middle of the main bar (V1.3)
    U_SHAPE = "u_shape"  # two wings, one at each end, around a garden court (not generated)
    COURTYARD = "courtyard"  # rooms around an enclosed inner courtyard (not generated)


class Priority(StrEnum):
    """MUST = mandatory: a candidate that misses it is rejected and generation fails with the
    reason rather than relaxing it. SHOULD = preference: scored, reported when missed."""

    MUST = "must"
    SHOULD = "should"


class RequirementOrigin(StrEnum):
    USER_TEXT = "user_text"  # stated in the request
    FORM = "form"  # set in a form field
    ASSUMPTION = "assumption"  # inferred (see assumptions[])


class RequirementTrace(SpecModel):
    """Priority and origin of one spec value (1.2.0), so each design decision can be traced
    back to the request. `path` is a JSON pointer to a value that exists in the spec: a room's
    target_area_m2, an adjacent_to/open_to/separate_from entry, faces, or design.windows."""

    path: str = Field(pattern=r"^(/[a-z0-9_]+)+$", max_length=200)
    priority: Priority = Priority.SHOULD
    origin: RequirementOrigin = RequirementOrigin.USER_TEXT
    quote: str | None = Field(default=None, min_length=1, max_length=200)  # the user's words


class Targets(SpecModel):
    # Measured on wall centerlines over all storeys; excludes the attached garage, balconies
    # and terraces. None = derived from the room program by the layout engine.
    gross_floor_area_m2: float | None = Field(default=None, ge=20, le=2000)
    storeys: int = Field(ge=1, le=3)
    floor_to_floor_height_m: float = Field(default=3.0, ge=2.4, le=4.0)
    max_footprint_width_m: float | None = Field(default=None, gt=0, le=200)
    max_footprint_depth_m: float | None = Field(default=None, gt=0, le=200)


class Pond(SpecModel):
    """A pond on the plot (1.3.0): on which side of the house, how far from its facade."""

    side: FacadeSide
    distance_m: float = Field(default=12.0, ge=3, le=60)
    width_m: float = Field(default=10.0, ge=2, le=40)
    depth_m: float = Field(default=7.0, ge=2, le=30)


class Site(SpecModel):
    """Plot and setbacks. The street is on the model's south side (-y)."""

    plot_width_m: float | None = Field(default=None, gt=0, le=1000)
    plot_depth_m: float | None = Field(default=None, gt=0, le=1000)
    setback_front_m: float = Field(default=0, ge=0, le=100)
    setback_rear_m: float = Field(default=0, ge=0, le=100)
    setback_side_m: float = Field(default=0, ge=0, le=100)
    region_code: str | None = Field(default=None, min_length=2, max_length=16)
    # Landscape (1.3.0): drawn around the house by the viewer, never building geometry.
    pond: Pond | None = None
    parking: bool = False  # a driveway / parking area on the street side without a garage
    trees: int | None = Field(default=None, ge=0, le=8)  # None = the viewer's default
    facade_uplights: bool = False  # warm lights washing the facade from the ground


class RoofCovering(StrEnum):
    """Pitched-roof covering (1.3.0); LayoutConfig maps each to a library material."""

    TILES_ANTHRACITE = "tiles_anthracite"
    TILES_BROWN = "tiles_brown"
    TILES_TERRACOTTA = "tiles_terracotta"
    STANDING_SEAM_GRAPHITE = "standing_seam_graphite"
    STANDING_SEAM_BLACK = "standing_seam_black"


class RoofSpec(SpecModel):
    type: RoofType = RoofType.HIP
    pitch_deg: float | None = Field(default=None, ge=5, le=45)  # pitched roofs; None = default
    # Eaves overhang of pitched roofs; None = the engine's default ("minimal" ~ 0.2 m).
    overhang_m: float | None = Field(default=None, ge=0.1, le=1.5)
    # Covering of pitched roofs (1.3.0); None = the roof type's default. Flat roofs are a membrane.
    covering: RoofCovering | None = None


class Style(SpecModel):
    architectural_style: ArchitecturalStyle = ArchitecturalStyle.MODERN
    interior_style: InteriorStyle | None = None
    roof: RoofSpec = RoofSpec()
    # Building-wide default window size; `design.windows` can emphasise chosen facades.
    window_style: WindowStyle = WindowStyle.STANDARD
    facade_material: FacadeMaterial = FacadeMaterial.RENDER
    interior_finish_level: FinishLevel = FinishLevel.STANDARD
    # Coherent set of components, finishes and palette (catalog, K3). Explicit values in this
    # spec always win over the system's defaults; values outside its allow-lists are conflicts.
    design_system: DesignSystemRef | None = None


class WindowIntent(SpecModel):
    """Where the emphasised (large/panoramic) windows go. Facades not listed keep
    `style.window_style`; excluded facades never get emphasised windows (standard ones)."""

    emphasis: WindowStyle = WindowStyle.PANORAMIC
    preferred_facades: list[FacadeSide] = Field(min_length=1, max_length=4)
    excluded_facades: list[FacadeSide] = Field(default_factory=list, max_length=3)


class FacadeZoneRequest(SpecModel):
    """One zone of the facade (1.3.0): a finish on some storeys and some facades."""

    finish: FacadeFinish
    storeys: Literal["all", "ground", "upper"] = "all"
    facades: list[FacadeSide] = Field(default_factory=list, max_length=4)  # empty = all


class FacadeOffset(SpecModel):
    """One storey's facade moved inward (1.3.0, layout/massing.py)."""

    facade: FacadeSide
    depth_m: float = Field(ge=0.6, le=3.0)


class VolumeSize(SpecModel):
    """Plan size of the main volume (1.4.0): wall axes, metres. The engine keeps as close to it
    as the rooms and rules allow and reports the size it built."""

    width_m: float = Field(ge=4, le=40)  # along the street facade
    depth_m: float = Field(ge=4, le=40)


class VolumeOffset(SpecModel):
    """The upper storeys' facade moved relative to the storey below (1.4.0): `offset_m` > 0
    projects beyond it (a cantilever), < 0 recedes from it (a set-back, the ground storey's roof
    shows)."""

    facade: FacadeSide
    offset_m: float = Field(ge=-3.0, le=3.0)

    @model_validator(mode="after")
    def _not_zero(self) -> "VolumeOffset":
        if abs(self.offset_m) < 0.3:
            raise ValueError("an offset smaller than 0.3 m is not a separate volume")
        return self


class FaceDesign(SpecModel):
    """How faces of the house look (1.4.0): a skin and an opening pattern on some facades and
    storeys. Later entries win where they overlap."""

    facades: list[FacadeSide] = Field(default_factory=list, max_length=4)  # empty = all
    storeys: Literal["all", "ground", "upper"] = "all"
    skin: FacadeFinish | None = None
    openings: OpeningPattern | None = None


class RoofEdge(SpecModel):
    """The edge of a flat or shed roof (1.4.0): how far it overhangs the walls, and the finish
    of its fascia band (None = the roof trim)."""

    overhang_m: float = Field(default=0.0, ge=0.0, le=2.5)
    fascia: FacadeFinish | None = None


class PlinthDesign(SpecModel):
    """A base band along the foot of the ground storey's outside walls (1.5.0): `skin` from the
    ground up to `height_m`, slightly proud of the wall finish (a stone or brick plinth)."""

    height_m: float = Field(default=0.6, ge=0.2, le=1.5)
    skin: FacadeFinish = FacadeFinish.STONE
    facades: list[FacadeSide] = Field(default_factory=list, max_length=4)  # empty = all


class Projection(SpecModel):
    """A part of a facade brought forward (1.5.0): a front wing or bay with its own roof. The
    engine moves that stretch of the facade out by `depth_m` on the storeys asked for, the
    rooms behind it grow into it, and it gets its own roof (`roof` null = the house's roof
    type; a gable's end faces out). `place` is along the facade as seen from outside."""

    facade: FacadeSide = FacadeSide.FRONT
    place: Literal["left", "centre", "right"] = "left"
    width_m: float | None = Field(default=None, ge=2.0, le=12.0)  # None = one room's width
    depth_m: float = Field(default=2.0, ge=0.6, le=6.0)
    storeys: Literal["all", "ground"] = "all"
    roof: RoofType | None = None
    pitch_deg: float | None = Field(default=None, ge=5, le=60)
    covering: RoofCovering | None = None


RoofVolume = Literal["main", "wing", "garage"]


class VolumeRoof(SpecModel):
    """The roof of one volume (1.5.0, N4 step 6): the main block, the wing of an L/T plan and
    the attached garage can each have their own roof. `ridge` turns a gable or hip ridge (or a
    shed's slope) along or across the street facade — across = the gable end faces the street.
    Null = the engine's choice (the main roof's pitch and covering, the ridge along the longer
    side; a garage's ridge runs away from the house wall it stands against)."""

    volume: RoofVolume
    type: RoofType
    pitch_deg: float | None = Field(default=None, ge=5, le=60)
    ridge: Literal["along_street", "across_street"] | None = None
    covering: RoofCovering | None = None


class Composition(SpecModel):
    """The house as combinable parts (1.4.0, N4, decision 24): sizes in metres from the AI or
    the user; the engine still places every wall, opening, stair and room, and builds the
    closest valid composition, reporting every difference."""

    main: VolumeSize | None = None
    upper: list[VolumeOffset] = Field(default_factory=list, max_length=4)
    faces: list[FaceDesign] = Field(default_factory=list, max_length=12)
    roof_edge: RoofEdge | None = None
    roofs: list[VolumeRoof] = Field(default_factory=list, max_length=3)  # 1.5.0
    plinth: PlinthDesign | None = None  # 1.5.0
    projections: list[Projection] = Field(default_factory=list, max_length=2)  # 1.5.0
    # Cladding of the gable ends of the pitched roofs (1.5.0); None = the walls' finish.
    gable_skin: FacadeFinish | None = None

    @model_validator(mode="after")
    def _one_roof_per_volume(self) -> "Composition":
        volumes = [r.volume for r in self.roofs]
        if len(volumes) != len(set(volumes)):
            raise ValueError("each volume takes at most one roof")
        return self

    @model_validator(mode="after")
    def _one_offset_per_facade(self) -> "Composition":
        sides = [o.facade for o in self.upper]
        if len(sides) != len(set(sides)):
            raise ValueError("each facade takes at most one upper-volume offset")
        return self


class ShellRoof(SpecModel):
    """The roof of one shell volume (1.6.0). `ridge` as in VolumeRoof; `high_side` is the facade
    a shed rises toward (None = the engine's choice). Null numbers = the style's or engine's."""

    type: RoofType
    pitch_deg: float | None = Field(default=None, ge=5, le=60)
    ridge: Literal["along_street", "across_street"] | None = None
    high_side: FacadeSide | None = None
    overhang_m: float | None = Field(default=None, ge=0.0, le=1.5)
    covering: RoofCovering | None = None
    # Low eaves (1.7.0): the height of the walls under the eaves above the floor of the
    # volume's top storey, when that storey is partly inside the roof (a one-and-a-half storey
    # house, a roof that comes down to the ground storey). None = walls of full height.
    eaves_m: float | None = Field(default=None, ge=0.0, le=2.5)


class ShellVolume(SpecModel):
    """One box of the outside shell (1.6.0, decision 25). Plan position in metres in the
    street frame: `x_m` along the street facade from the left (as seen from the street), `y_m`
    back from the street; the first volume's front-left corner is usually (0, 0). Sizes are wall
    axes. The box stands on storey `base_storey` (0 = the ground; higher = it rests on, or
    projects beyond, the storey below) and has `storeys` storeys and its own roof."""

    key: SpecKey
    x_m: float = Field(ge=-40, le=40)
    y_m: float = Field(ge=-40, le=40)
    # From 0.6 m: a shallow bay or a front wing that stands forward of the facade is a box too.
    width_m: float = Field(ge=0.6, le=40)
    depth_m: float = Field(ge=0.6, le=40)
    storeys: int = Field(default=1, ge=1, le=3)
    base_storey: int = Field(default=0, ge=0, le=2)
    roof: ShellRoof
    # A garage box: its ground storey is the garage (door on its street-most free face);
    # storeys above it are house (an integrated garage under the upper storey). A one-storey
    # garage may overlap a house volume: it reaches under the house, which goes on above it.
    garage: bool = False

    @model_validator(mode="after")
    def _within_three_storeys(self) -> "ShellVolume":
        if self.base_storey + self.storeys > 3:
            raise ValueError(f"{self.key}: a volume ends at the third storey at the most")
        return self


StoreyScope = Literal["all", "ground", "upper"]


class RoofBand(SpecModel):
    """A narrow lean-to roof along faces of a volume at the top of a storey (1.6.0): the skirt
    roof between the ground and the upper storey. It hangs on the wall's outer face, rising
    toward it."""

    volume: SpecKey
    facades: list[FacadeSide] = Field(default_factory=list, max_length=4)  # empty = all free
    storey: int = Field(default=0, ge=0, le=1)  # the band runs along the top of this storey
    depth_m: float = Field(default=0.8, ge=0.3, le=1.5)
    pitch_deg: float | None = Field(default=None, ge=5, le=45)
    covering: RoofCovering | None = None


class ShellFace(SpecModel):
    """How faces of the shell look (1.6.0): a skin and an opening pattern on some facades and
    storeys of one volume (`volume` null = every volume). Later entries win where they
    overlap."""

    volume: SpecKey | None = None
    facades: list[FacadeSide] = Field(default_factory=list, max_length=4)  # empty = all
    storeys: StoreyScope = "all"
    skin: FacadeFinish | None = None
    openings: OpeningPattern | None = None
    # Display colour of these faces (a palette name or "#rrggbb"): painted siding or render
    # as seen; None = the house's facade colour on paintable skins, else the skin's own.
    color: ColorValue | None = None


class CrossGable(SpecModel):
    """A gable rising from a facade into the volume's pitched roof (1.6.0): the facade wall
    goes up into a triangle and a gabled roof runs back into the main roof (a cross gable, a
    wall dormer). `center` is along the facade as seen from outside (0 = its left end). With
    low eaves (`roof.eaves_m`) it is a dormer; `type` shed gives it a lean-to roof that rises
    gently toward the ridge (1.7.0)."""

    volume: SpecKey
    type: Literal["gable", "shed"] = "gable"
    facade: FacadeSide
    center: float = Field(default=0.5, ge=0.0, le=1.0)
    width_m: float = Field(ge=1.5, le=14.0)
    pitch_deg: float | None = Field(default=None, ge=5, le=60)
    skin: FacadeFinish | None = None  # cladding of the gable triangle; None = the wall's


class ShellOpening(SpecModel):
    """A window, glass door or the entrance door where the picture shows it (1.6.0, S4): on
    `facade` of `volume`, storey `storey` (0 = ground), its middle at `center` along that facade
    as seen from outside (0 = the left end). Where a facade's storey lists openings they
    replace the face's opening pattern there; the builder keeps margins, clearances and guard
    sills and reports what it cannot place."""

    volume: SpecKey
    facade: FacadeSide
    storey: int = Field(default=0, ge=0, le=2)
    center: float = Field(ge=0.0, le=1.0)
    width_m: float = Field(ge=0.4, le=8.0)
    height_m: float | None = Field(default=None, ge=0.4, le=4.0)
    # Above the walls: a window in the gable triangle (3d-engine.md §16.27, 6c).
    sill_m: float | None = Field(default=None, ge=0.0, le=6.0)
    # garage_door: only on the ground storey of a garage volume.
    kind: Literal["window", "glass_door", "entrance", "garage_door"] = "window"
    # The colour of the shutters beside a window or glass door; None = it has no shutters.
    shutters: ColorValue | None = None


class ShellChimney(SpecModel):
    """A chimney stack on the outside of a facade (1.6.0), from the ground up past the roof."""

    volume: SpecKey
    facade: FacadeSide
    center: float = Field(default=0.5, ge=0.0, le=1.0)
    skin: FacadeFinish | None = None  # None = stone


class Shell(SpecModel):
    """The house as its outside shell (1.6.0, S1, decision 25): what a picture shows. The AI
    may state each volume's position and size in metres; the engine builds every wall, slab
    and roof from it, validates the result and reports every part it could not build."""

    volumes: list[ShellVolume] = Field(min_length=1, max_length=8)
    bands: list[RoofBand] = Field(default_factory=list, max_length=8)
    faces: list[ShellFace] = Field(default_factory=list, max_length=16)
    gables: list[CrossGable] = Field(default_factory=list, max_length=8)
    chimneys: list[ShellChimney] = Field(default_factory=list, max_length=3)
    openings: list[ShellOpening] = Field(default_factory=list, max_length=80)
    # A stone or brick base course along the foot of the ground storey (as composition.plinth).
    plinth: PlinthDesign | None = None
    # The house stands above the ground (1.7.0): the ground floor is this much higher, on a base;
    # garages stay at ground level. None = on the ground.
    raised_m: float | None = Field(default=None, ge=0.5, le=2.5)
    # The volume with the entrance door (None = the first non-garage volume); it is on the
    # street-most free face of that volume's ground storey.
    entrance: SpecKey | None = None

    @model_validator(mode="after")
    def _references(self) -> "Shell":
        keys = [v.key for v in self.volumes]
        repeated = sorted({k for k in keys if keys.count(k) > 1})
        if repeated:
            raise ValueError(f"shell volume keys must be unique: {', '.join(repeated)}")
        named = [b.volume for b in self.bands] + [f.volume for f in self.faces if f.volume]
        named += [g.volume for g in self.gables] + [c.volume for c in self.chimneys]
        named += [o.volume for o in self.openings]
        if self.entrance is not None:
            named.append(self.entrance)
        unknown = sorted({k for k in named if k not in keys})
        if unknown:
            raise ValueError(f"unknown shell volume: {', '.join(unknown)}")
        if all(v.garage for v in self.volumes):
            raise ValueError("a shell needs at least one volume that is not a garage")
        if not any(not v.garage and v.base_storey == 0 for v in self.volumes):
            raise ValueError("a shell needs a house volume on the ground storey (base_storey 0)")
        if (
            self.entrance is not None
            and next(v for v in self.volumes if v.key == self.entrance).garage
        ):
            raise ValueError("the entrance cannot be in a garage volume")
        return self

    @property
    def storeys(self) -> int:
        return max(v.base_storey + v.storeys for v in self.volumes)


class MassingIntent(SpecModel):
    """Two offset volumes (1.3.0). `cantilever`: the ground storey's facade is set back, so
    the upper storey projects over it (a covered strip under the overhang). `upper_setback`:
    the upper storey's facade is set back, so the ground storey projects (a flat roof strip)."""

    cantilever: FacadeOffset | None = None
    upper_setback: FacadeOffset | None = None


class DesignIntent(SpecModel):
    """Explicit visual/directional design requests (1.1.0). Null = not requested."""

    # Display color of the exterior wall faces (render appearance, not a material change).
    facade_color: ColorValue | None = None
    windows: WindowIntent | None = None
    # What matters most to the client (1.2.0); ordered, no duplicates.
    priorities: list[DesignPriority] = Field(default_factory=list, max_length=5)
    # Footprint topology asked for (1.2.0); null = the engine chooses (rectangular by default).
    footprint_shape: FootprintShape | None = None
    # Facade clad in different finishes by storey and facade (1.3.0); later zones win where
    # they overlap. Empty = one finish (style.facade_material) or the style's zoning.
    facade_finishes: list["FacadeZoneRequest"] = Field(default_factory=list, max_length=6)
    # Frames and exterior metalwork (1.3.0); None = the default anthracite.
    frame_finish: FrameFinish | None = None
    # The house as combinable parts (1.4.0, N4). None = not used.
    composition: Composition | None = None
    # Offset volumes (1.3.0): the upper storey cantilevered and/or set back. Two-storey houses.
    massing: MassingIntent | None = None

    @model_validator(mode="after")
    def _unique_priorities(self) -> "DesignIntent":
        if len(set(self.priorities)) != len(self.priorities):
            raise ValueError("design priorities must not repeat")
        return self


class RoomRequirement(SpecModel):
    key: SpecKey  # stable semantic key, unique in the spec (used for ID stability)
    type: SpecRoomType
    name: str | None = Field(default=None, min_length=1, max_length=80)
    count: int = Field(default=1, ge=1, le=12)
    target_area_m2: float | None = Field(default=None, ge=1, le=200)  # per room
    min_area_m2: float | None = Field(default=None, ge=1, le=200)  # per room, on top of rules
    # Upper end of the permissible range (1.2.0): with min_area_m2 it bounds the delivered area.
    max_area_m2: float | None = Field(default=None, ge=1, le=200)  # per room
    level: int | None = Field(default=None, ge=0, le=2)  # 0 = ground floor; None = engine picks
    adjacent_to: list[SpecKey] = Field(default_factory=list, max_length=8)  # share a wall
    open_to: list[SpecKey] = Field(default_factory=list, max_length=4)  # open plan (no wall)
    features: list[RoomFeature] = Field(default_factory=list, max_length=2)
    # Facade the room should face (1.1.0). The double-loaded plan honours front and rear.
    faces: FacadeSide | None = None
    # Rooms that must not share a wall or an opening with this one (1.2.0), e.g. bedrooms
    # kept apart from the living room.
    separate_from: list[SpecKey] = Field(default_factory=list, max_length=8)
    # Window treatment of this room (1.3.0); None = the house's window style.
    glazing: RoomGlazing | None = None
    # A door from outside straight into this room on its `faces` facade (1.3.0), e.g. a
    # workshop or atelier with its own street entrance. Ground floor rooms only.
    own_entrance: bool = False
    # A fireplace (1.3.0): a chimney stack on an outside wall of the room, up past the roof.
    fireplace: bool = False

    @model_validator(mode="after")
    def _area_range(self) -> "RoomRequirement":
        low, high = self.min_area_m2, self.max_area_m2
        if low is not None and high is not None and low > high:
            raise ValueError(f"{self.key}: min_area_m2 is larger than max_area_m2")
        if high is not None and self.target_area_m2 is not None and self.target_area_m2 > high:
            raise ValueError(f"{self.key}: target_area_m2 is larger than max_area_m2")
        return self


class Garage(SpecModel):
    cars: int = Field(ge=1, le=3)
    # 1.5.0: inside the house — under the upper storey (or the main roof of a one-storey
    # house) — instead of a low annex beside it.
    integrated: bool = False


PostMaterial = Literal["metal", "timber", "stone"]


class BalconyCover(SpecModel):
    """A roof over a balcony on posts that stand on the ground (1.5.0): flat, or a lean-to
    (`shed`) rising toward the house. The balcony must be on the top storey (below it, the
    storey above already covers it) and the roof stays below the main roof's eaves."""

    roof: Literal["flat", "shed"] = "shed"
    pitch_deg: float | None = Field(default=None, ge=5, le=35)  # shed; None = engine default
    covering: RoofCovering | None = None
    posts: PostMaterial = "timber"


class Balcony(SpecModel):
    level: int = Field(ge=1, le=2)
    attached_to: SpecKey | None = None  # room key; None = engine picks a room on that level
    side: Literal["garden", "street"] = "garden"
    width_m: float | None = Field(default=None, ge=1.2, le=12)
    depth_m: float = Field(default=1.5, ge=0.8, le=3.0)
    covered: BalconyCover | None = None  # 1.5.0


class Terrace(SpecModel):
    """Ground-level terrace on the garden side, reached from a living space."""

    attached_to: SpecKey | None = None
    width_m: float | None = Field(default=None, ge=2, le=20)
    depth_m: float = Field(default=3.0, ge=1.5, le=8)


class Porch(SpecModel):
    """A covered porch over the main entrance (1.3.0): a roof on posts in front of the door.
    1.5.0: the roof's type — flat, `gable` (its gable end facing out, the ridge running from
    the house wall) or `shed` (a lean-to rising toward the house) — pitch and covering, and
    the posts' material."""

    width_m: float | None = Field(default=None, ge=1.8, le=12)  # None = door + 2.4 m
    depth_m: float = Field(default=2.0, ge=1.2, le=4.0)
    roof: Literal["flat", "gable", "shed"] = "flat"  # 1.5.0
    pitch_deg: float | None = Field(default=None, ge=5, le=50)  # pitched; None = engine default
    covering: RoofCovering | None = None
    posts: PostMaterial = "metal"


class Features(SpecModel):
    garage: Garage | None = None
    balconies: list[Balcony] = Field(default_factory=list, max_length=4)
    terrace: Terrace | None = None
    porch: Porch | None = None  # 1.3.0


class Budget(SpecModel):
    """A constraint recorded with the spec. Nothing is costed from it in Phase 2."""

    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


JsonScalar = str | int | float | bool | None


class Assumption(SpecModel):
    """Something that was inferred rather than stated (shown to the user)."""

    path: str = Field(max_length=200)  # JSON pointer into the spec
    value: JsonScalar = None
    reason: str = Field(max_length=500)


class BuildingSpecification(SpecModel):
    schema_version: Literal[
        "1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.5.0", "1.6.0", "1.7.0"
    ] = "1.7.0"
    building_type: Literal["single_family_house"] = "single_family_house"
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    targets: Targets
    site: Site | None = None
    style: Style = Style()
    rooms: list[RoomRequirement] = Field(min_length=1, max_length=40)
    features: Features = Features()
    design: DesignIntent = DesignIntent()
    budget: Budget | None = None
    # The outside shell (1.6.0, S1): when set, the house is built shell-first.
    shell: Shell | None = None
    # Priority and origin of individual values (1.2.0). Values without a trace are SHOULD.
    requirements: list[RequirementTrace] = Field(default_factory=list, max_length=60)
    assumptions: list[Assumption] = Field(default_factory=list, max_length=50)
    open_questions: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _unique_keys(self) -> "BuildingSpecification":
        keys = [r.key for r in self.rooms]
        duplicates = sorted({k for k in keys if keys.count(k) > 1})
        if duplicates:
            raise ValueError(f"room keys must be unique: {', '.join(duplicates)}")
        paths = [t.path for t in self.requirements]
        repeated = sorted({p for p in paths if paths.count(p) > 1})
        if repeated:
            raise ValueError(f"requirements must not repeat a path: {', '.join(repeated)}")
        return self

    def priority_of(self, path: str) -> Priority:
        """MUST or SHOULD for the value at `path` (SHOULD when it has no trace)."""
        trace = self.trace(path)
        return trace.priority if trace is not None else Priority.SHOULD

    def trace(self, path: str) -> RequirementTrace | None:
        return next((t for t in self.requirements if t.path == path), None)
