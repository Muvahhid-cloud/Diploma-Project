"""A house that stands above the ground (spec 1.7.0 `shell.raised_m`, docs/3d-engine.md §16.27 6d).

The floor of the ground storey stays at 0; the ground is lower. The ground slabs get a base down
to it, and the doors that open there get a deck, an outside stair and railings. Runs after the
porch is built. Pure: elements in, elements out; every part is kept only if the model stays valid.
"""

import math
import uuid
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import Polygon as ShapelyPolygon

from app.modules.building.elements import (
    Door,
    Element,
    Railing,
    RailingDimensions,
    RailingProperties,
    Slab,
    SlabBase,
    SlabDimensions,
    SlabProperties,
    Stair,
    StairDimensions,
    StairProperties,
    Wall,
    Window,
)
from app.modules.building.enums import (
    DoorKind,
    Layer,
    Origin,
    RailingKind,
    RelationshipKind,
    SlabKind,
    StairType,
    WallKind,
)
from app.modules.building.geometry import Point, to_absolute, wall_frame
from app.modules.building.issues import Issue
from app.modules.building.model import BuildingModel
from app.modules.building.primitives import Rotation, Vec2, Vec3
from app.modules.building.validation import error_keys, new_errors, validate_model
from app.modules.layout.config import LayoutConfig
from app.modules.rules.profile import BuildingRulesProfile

GARAGE_SLAB = "slab:garage:"
_RISER = 0.175  # aimed at; the profile's range decides
_DECK = {"front": 1.4, "garden": 2.2}  # depth of a deck where the house has no porch
_STAIR_WIDTH = {"front": 1.6, "garden": 1.1}
_MATERIAL = "stone_tile"


@dataclass
class Raised:
    model: BuildingModel
    notes: list[str] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


@dataclass(frozen=True)
class _Way:
    """A door to the outside: its middle on the wall's outer face, the wall's direction, out."""

    kind: str
    opening: Door | Window
    foot: Point
    along: Point
    out: Point

    def at(self, t: float, d: float) -> Point:
        return (
            round(self.foot[0] + self.along[0] * t + self.out[0] * d, 3),
            round(self.foot[1] + self.along[1] * t + self.out[1] * d, 3),
        )


def raise_house(
    model: BuildingModel,
    height: float,
    profile: BuildingRulesProfile,
    cfg: LayoutConfig,
    namespace: uuid.UUID,
) -> Raised:
    ground = model.levels[0].id
    walls = {e.id: e for e in model.elements if isinstance(e, Wall) and e.level_id == ground}
    skin = min(
        (w for w in walls.values() if w.properties.wall_kind == WallKind.EXTERIOR),
        key=lambda w: (w.position.z < 0, w.semantic_key),
    ).properties
    base = SlabBase(
        height=height,
        material_id=skin.plinth_material_id or skin.finish_right_id or "concrete",
        color=None if skin.plinth_material_id else skin.finish_right_color,
    )
    elements: list[Element] = [_based(e, ground, base) for e in model.elements]
    ways = _ways(elements, walls)
    chosen = {w.opening.id for w in ways}
    sill = profile.windows.guard_required_below_sill_m
    for i, e in enumerate(elements):
        # Glazing down to the floor above the ground needs a guard, as on an upper storey.
        if isinstance(e, Window) and e.level_id == ground and e.id not in chosen:
            host = _host(e, walls)
            if host is not None and host.position.z == 0 and e.position.z < sill:
                properties = e.properties.model_copy(update={"guard": "glass"})
                elements[i] = e.model_copy(update={"properties": properties})
    out = Raised(model.model_copy(update={"elements": elements}))
    out.notes.append(f"The ground floor stands {height:.1f} m above the ground.")
    for way in ways:
        name = "entrance" if way.kind == "front" else "garden door"
        known = set(error_keys(validate_model(out.model)))
        least = profile.stairs.min_width_m
        for wide in (max(_STAIR_WIDTH[way.kind], least), least):
            added = _steps(
                out.model,
                way,
                height,
                wide,
                profile,
                cfg,
                namespace,
            )
            tried = out.model.model_copy(update={"elements": [*out.model.elements, *added]})
            bad = new_errors(validate_model(tried), known)
            if not bad:
                out.model = tried
                out.notes.append(f"An outside stair leads up to the {name}.")
                break
        else:
            out.warnings.append(
                Issue(
                    severity="warning",
                    code="LAYOUT_SHELL_PART_SKIPPED",
                    path="/shell/raised_m",
                    message=f"The outside stair to the {name} was not built: {bad[0].message}",
                )
            )
    return out


def _based(e: Element, ground: uuid.UUID, base: SlabBase) -> Element:
    if (
        not isinstance(e, Slab)
        or e.level_id != ground
        or e.properties.slab_kind != SlabKind.GROUND
        or e.position.z != 0
    ):
        return e
    return e.model_copy(update={"properties": e.properties.model_copy(update={"base": base})})


def _host(e: Door | Window, walls: dict[uuid.UUID, Wall]) -> Wall | None:
    ids = [r.target_id for r in e.relationships if r.kind == RelationshipKind.HOSTED_BY]
    return walls.get(ids[0]) if ids else None


def _ways(elements: list[Element], walls: dict[uuid.UUID, Wall]) -> list[_Way]:
    """The entrance, and the widest glass door on the garden side."""
    front: _Way | None = None
    garden: _Way | None = None
    for e in elements:
        if not isinstance(e, Door | Window):
            continue
        host = _host(e, walls)
        if host is None or host.properties.wall_kind != WallKind.EXTERIOR or host.position.z != 0:
            continue
        f = wall_frame(host)
        way = _Way(
            "front",
            e,
            f.at(e.position.x + e.dimensions.width / 2, f.v0),
            (f.ux, f.uy),
            (f.uy, -f.ux),
        )
        if isinstance(e, Door):
            if e.properties.door_kind == DoorKind.ENTRANCE and front is None:
                front = way
        elif (
            e.position.z < 0.05
            and e.dimensions.height > 1.9
            and way.out[1] > 0.5
            and (garden is None or e.dimensions.width > garden.opening.dimensions.width)
        ):
            garden = _Way("garden", e, way.foot, way.along, way.out)
    return [w for w in (front, garden) if w is not None]


def _steps(
    model: BuildingModel,
    way: _Way,
    height: float,
    width: float,
    profile: BuildingRulesProfile,
    cfg: LayoutConfig,
    namespace: uuid.UUID,
) -> list[Element]:
    level = model.levels[0].id
    rules = profile.stairs
    out: list[Element] = []

    def common(key: str, name: str, at: Point, z: float, yaw: float) -> dict[str, Any]:
        return {
            "id": uuid.uuid5(namespace, key),
            "name": name,
            "level_id": level,
            "position": Vec3(x=at[0], y=at[1], z=round(z, 3)),
            "rotation": Rotation(z=yaw),
            "relationships": [],
            "origin": Origin.GENERATED,
            "semantic_key": key,
        }

    # The deck: the porch where the entrance has one, else a landing of its own.
    porch = next((e for e in model.elements if e.semantic_key == "slab:porch"), None)
    if way.kind == "front" and isinstance(porch, Slab):
        pts = to_absolute(porch.properties.outline, porch.position, porch.rotation)
        spans = [
            (
                (x - way.foot[0]) * way.along[0] + (y - way.foot[1]) * way.along[1],
                (x - way.foot[0]) * way.out[0] + (y - way.foot[1]) * way.out[1],
            )
            for x, y in pts
        ]
        lo, hi = min(t for t, _ in spans), max(t for t, _ in spans)
        depth = max(d for _, d in spans)
    else:
        side = max(way.opening.dimensions.width / 2 + 0.4, width / 2 + 0.1)
        lo, hi, depth = -side, side, _DECK[way.kind]
        ring = [way.at(lo, 0), way.at(hi, 0), way.at(hi, depth), way.at(lo, depth)]
        if not ShapelyPolygon(ring).exterior.is_ccw:
            ring.reverse()
        ox, oy = min(x for x, _ in ring), min(y for _, y in ring)
        house = next(
            e.properties.base
            for e in model.elements
            if isinstance(e, Slab) and e.properties.base is not None
        )
        out.append(
            Slab(
                **common(f"slab:deck:{way.kind}", "Deck", (ox, oy), 0.0, 0.0),
                layer=Layer.STRUCTURE,
                material_id=_MATERIAL,
                dimensions=SlabDimensions(thickness=0.15, area=round((hi - lo) * depth, 3)),
                properties=SlabProperties(
                    slab_kind=SlabKind.GROUND,
                    outline=[Vec2(x=round(x - ox, 3), y=round(y - oy, 3)) for x, y in ring],
                    holes=[],
                    base=house,
                ),
            )
        )

    n = max(math.ceil(height / min(_RISER, rules.riser_m.max) - 1e-6), 2)
    riser = height / n
    comfort = (rules.comfort_rule.min + rules.comfort_rule.max) / 2
    tread = round(min(max(comfort - 2 * riser, rules.tread_m.min, 0.27), rules.tread_m.max), 3)
    run = round((n - 1) * tread, 3)
    width = round(min(width, hi - lo), 3)
    middle = min(max(0.0, lo + width / 2), hi - width / 2)
    # The flight climbs toward the house; its width runs to the left of that direction.
    up = (-way.out[0], -way.out[1])
    left = (-up[1], up[0])
    sign = left[0] * way.along[0] + left[1] * way.along[1]
    yaw = math.atan2(up[1], up[0])
    out.append(
        Stair(
            **common(
                f"stair:outside:{way.kind}",
                "Outside stair",
                way.at(middle - sign * width / 2, depth + run),
                -height,
                yaw,
            ),
            layer=Layer.ARCHITECTURE,
            material_id=_MATERIAL,
            dimensions=StairDimensions(width=width, run_length=run, rise_total=height),
            properties=StairProperties(
                stair_type=StairType.STRAIGHT,
                risers=n,
                riser_height=riser,
                tread_depth=tread,
                from_level_id=level,
                to_level_id=level,
                outside=True,
            ),
        )
    )

    edge = 0.05  # rails stand this far in from the deck's edge
    a, b = middle - width / 2, middle + width / 2
    lines = [
        ("left", way.at(lo + edge, 0.05), way.at(lo + edge, depth - edge), 0.0),
        ("right", way.at(hi - edge, 0.05), way.at(hi - edge, depth - edge), 0.0),
        ("front:1", way.at(lo + edge, depth - edge), way.at(a, depth - edge), 0.0),
        ("front:2", way.at(b, depth - edge), way.at(hi - edge, depth - edge), 0.0),
        ("stair:1", way.at(a + edge, depth + run), way.at(a + edge, depth), height),
        ("stair:2", way.at(b - edge, depth + run), way.at(b - edge, depth), height),
    ]
    for tag, p, q, rise in lines:
        length = math.dist(p, q)
        if length < 0.2:
            continue
        out.append(
            Railing(
                **common(
                    f"railing:outside:{way.kind}:{tag}",
                    "Outside railing",
                    p,
                    -rise,
                    math.atan2(q[1] - p[1], q[0] - p[0]),
                ),
                layer=Layer.ARCHITECTURE,
                material_id="roof_trim",
                dimensions=RailingDimensions(
                    length=round(length, 3),
                    height=cfg.stair_railing_height if rise else cfg.balcony_railing_height,
                ),
                properties=RailingProperties(
                    railing_kind=RailingKind.BARS,
                    rise=rise,
                    post_spacing=cfg.railing_post_spacing,
                ),
            )
        )
    return out
