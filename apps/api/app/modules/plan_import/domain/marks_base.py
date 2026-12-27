"""What every mark on a picture shares (marks.py, angled.py): positions as fractions of the
image, answered by the AI on a 0-1000 grid."""

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.modules.building.appearance import resolve_color

ViewSide = Literal["front", "rear", "left", "right"]
Fraction = Field(ge=0, le=1)


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpanMark(Mark):
    x0: float = Fraction
    x1: float = Fraction

    @model_validator(mode="after")
    def _ordered(self) -> "SpanMark":
        if self.x1 - self.x0 < 0.002:
            raise ValueError("x0 must be left of x1 (fractions of the image width)")
        return self


def _known_color(value: object) -> str | None:
    found = resolve_color(value.strip().lower()) if isinstance(value, str) else None
    return found.hex if found else None


#: A colour as an AI writes it; one that is no colour is left out, it costs no mark.
ColorText = Annotated[str | None, BeforeValidator(_known_color)]


class OpeningMark(SpanMark):
    kind: Literal["window", "glass_door", "entrance", "garage_door"]
    volume: str | None = Field(default=None, max_length=40)
    y0: float = Fraction
    y1: float = Fraction
    #: It has open shutters beside it.
    shutters: bool = False

    @field_validator("shutters", mode="before")
    @classmethod
    def _unknown_is_none(cls, value: object) -> object:
        """An answer of null says nothing about shutters; it does not cost the window."""
        return value if isinstance(value, bool) else False

    @model_validator(mode="after")
    def _upright(self) -> "OpeningMark":
        if self.y1 - self.y0 < 0.002:
            raise ValueError("y0 must be above y1 (fractions of the image height)")
        return self


def valid(model: type[BaseModel], value: object) -> bool:
    try:
        model.model_validate(value)
    except ValidationError:
        return False
    return True


POSITIONS = {
    *("ground_y", "x0", "x1", "y0", "y1", "eaves_y", "top_y"),
    *("left_x", "left_top_y", "left_bottom_y", "right_x", "right_top_y", "right_bottom_y"),
}


def fractions(view: dict[str, Any]) -> dict[str, Any]:
    """An answer in thousandths of the image (as asked: vision models mark best on a 0-1000
    grid) as fractions; one that is already in fractions is left alone."""

    def values(node: Any) -> list[float]:
        if isinstance(node, dict):
            own = [v for k, v in node.items() if k in POSITIONS and isinstance(v, int | float)]
            return own + [x for v in node.values() for x in values(v)]
        return [x for v in node for x in values(v)] if isinstance(node, list) else []

    def scaled(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: v / 1000 if k in POSITIONS and isinstance(v, int | float) else scaled(v)
                for k, v in node.items()
            }
        return [scaled(v) for v in node] if isinstance(node, list) else node

    out: dict[str, Any] = scaled(view) if max(values(view), default=0) > 1 else dict(view)
    return out


def grid_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON Schema of marks as the AI answers them: positions 0-1000."""

    def grid(node: Any) -> Any:
        if isinstance(node, dict):
            # `checked` is the user's word, never the AI's.
            node = {k: v for k, v in node.items() if k != "checked"}
            return {
                k: {**v, "maximum": 1000} if k in POSITIONS and isinstance(v, dict) else grid(v)
                for k, v in node.items()
            }
        return [grid(v) for v in node] if isinstance(node, list) else node

    schema: dict[str, Any] = grid(model.model_json_schema(mode="validation"))
    return schema
