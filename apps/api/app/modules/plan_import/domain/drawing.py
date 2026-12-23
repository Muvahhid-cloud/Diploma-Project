"""What a file adapter hands to the recognizer: lines, arcs and texts in plan meters.

Plan coordinates as everywhere in the model: x east, y north, meters. Adapters (DXF, images)
convert their units and may attach a `hint` from the source (e.g. a CAD layer named "WALL" or
"WINDOW"); the recognizer uses hints when present and geometry otherwise.
"""

from dataclasses import dataclass, field
from typing import Literal

Hint = Literal["wall", "window", "door", "other"]


@dataclass(frozen=True)
class Segment:
    x0: float
    y0: float
    x1: float
    y1: float
    hint: Hint | None = None


@dataclass(frozen=True)
class Arc:
    """A circular arc (door swings): centre, radius, start/end angle in radians (CCW)."""

    cx: float
    cy: float
    r: float
    a0: float
    a1: float
    hint: Hint | None = None


@dataclass(frozen=True)
class Text:
    x: float
    y: float
    text: str


@dataclass
class Drawing:
    segments: list[Segment] = field(default_factory=list)
    arcs: list[Arc] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
