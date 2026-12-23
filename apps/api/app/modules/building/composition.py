"""Reading the design composition (spec 1.4.0, N4, decision 24) into the engine's terms.

`design.composition` describes the house as combinable parts — main volume size, upper-volume
offsets, face designs (skin + opening pattern), roof edge. These helpers merge it with the 1.3.0
design fields the engine already reads, so every engine step reads one place:

- `facade_zone_requests`: 1.3.0 `design.facade_finishes` followed by the composition's skins
  (later entries win where they overlap, as in 1.3.0).
- `opening_requests`: the composition's opening patterns, per facade and storey band.

Pure; no engine imports.
"""

from dataclasses import dataclass
from typing import Literal

from app.modules.building.specification import (
    BuildingSpecification,
    FacadeSide,
    FacadeZoneRequest,
    OpeningPattern,
)

StoreyBand = Literal["all", "ground", "upper"]


def facade_zone_requests(spec: BuildingSpecification) -> list[FacadeZoneRequest]:
    zones = list(spec.design.facade_finishes)
    composition = spec.design.composition
    if composition is not None:
        zones += [
            FacadeZoneRequest(finish=f.skin, storeys=f.storeys, facades=list(f.facades))
            for f in composition.faces
            if f.skin is not None
        ]
    return zones


@dataclass(frozen=True)
class OpeningRequest:
    index: int  # position in composition.faces (for the issue path)
    facades: tuple[FacadeSide, ...]  # empty = all
    storeys: StoreyBand
    pattern: OpeningPattern

    def covers(self, facade: FacadeSide, level: int) -> bool:
        if self.storeys == "ground" and level != 0:
            return False
        if self.storeys == "upper" and level == 0:
            return False
        return not self.facades or facade in self.facades


def opening_requests(spec: BuildingSpecification) -> list[OpeningRequest]:
    composition = spec.design.composition
    if composition is None:
        return []
    return [
        OpeningRequest(i, tuple(f.facades), f.storeys, f.openings)
        for i, f in enumerate(composition.faces)
        if f.openings is not None
    ]


def opening_pattern(
    spec: BuildingSpecification, facade: FacadeSide, level: int
) -> tuple[OpeningPattern, int] | None:
    """The pattern asked for one facade of one storey (the last face design that covers it),
    with its index in composition.faces; None when no face design says."""
    found = None
    for req in opening_requests(spec):
        if req.covers(facade, level):
            found = (req.pattern, req.index)
    return found
