"""Shutter width from the free wall (hosting.shutter_width); the same cases as the viewer's
`engine/builders/shutters.test.ts`."""

from uuid import uuid4

import pytest

from app.modules.building.elements import Window, WindowDimensions, WindowProperties
from app.modules.building.enums import Layer, Origin, WindowKind
from app.modules.building.hosting import shutter_width
from app.modules.building.primitives import Rotation, Vec3


def window(x: float, width: float = 1.0, color: str | None = "#223344") -> Window:
    return Window(
        id=uuid4(),
        name="W",
        layer=Layer.ARCHITECTURE,
        level_id=uuid4(),
        position=Vec3(x=x, y=0, z=0.9),
        rotation=Rotation(),
        material_id="glass",
        relationships=[],
        origin=Origin.GENERATED,
        semantic_key="window:x",
        dimensions=WindowDimensions(width=width, height=1.4),
        properties=WindowProperties(
            window_kind=WindowKind.CASEMENT,
            frame_material_id=None,
            mullions=0,
            shutter_color=color,
        ),
    )


@pytest.mark.parametrize(("length", "width"), [(6.0, 0.5), (3.3, 0.27), (3.1, None)])
def test_half_the_window_less_where_the_wall_is_short(length: float, width: float | None) -> None:
    w = window(2.0)
    assert shutter_width(w, [w], length) == width


def test_none_asked_none_drawn() -> None:
    assert shutter_width(window(2.0, color=None), [], 6.0) is None


def test_neighbours_share_the_wall_between_them() -> None:
    w = window(2.0)
    assert shutter_width(w, [w, window(3.7)], 8.0) == 0.32
    assert shutter_width(w, [w, window(3.4, color=None)], 8.0) == 0.37
