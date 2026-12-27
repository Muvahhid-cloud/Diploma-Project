"""Gable fronts of low volumes beside a taller one (docs/3d-engine.md §16.27 6e). Pure.

A garage beside a two-storey house may show a gable to the street, but its ridge cannot run
back from the street: one of its eaves would drain against the house wall. Such a roof has its
ridge along the street, toward the house, and a cross gable on its front.
"""

from app.modules.building.enums import RoofType
from app.modules.building.specification import CrossGable, FacadeSide, Shell, ShellVolume

_TOUCH = 0.35  # boxes this close stand against each other (m)
_WIDEST = 14.0  # of a cross gable (specification)
_NARROWEST = 2.4


def _beside_taller(v: ShellVolume, shell: Shell) -> bool:
    top = v.base_storey + v.storeys
    for o in shell.volumes:
        if o.key == v.key or o.base_storey >= top or o.base_storey + o.storeys <= top:
            continue
        touches = min(abs(o.x_m + o.width_m - v.x_m), abs(v.x_m + v.width_m - o.x_m)) <= _TOUCH
        shared = min(o.y_m + o.depth_m, v.y_m + v.depth_m) - max(o.y_m, v.y_m)
        if touches and shared >= v.depth_m / 2:
            return True
    return False


def with_street_gables(shell: Shell) -> Shell:
    """The shell with each such roof as it is built: ridge along the street, a gable in front."""
    volumes, gables = [], list(shell.gables)
    for v in shell.volumes:
        turned = v.roof.type == RoofType.GABLE and v.roof.ridge == "across_street"
        if turned and v.width_m >= _NARROWEST and _beside_taller(v, shell):
            roof = v.roof.model_copy(update={"ridge": "along_street"})
            if not any(g.volume == v.key and g.facade == FacadeSide.FRONT for g in gables):
                gables.append(
                    CrossGable(
                        volume=v.key,
                        facade=FacadeSide.FRONT,
                        width_m=min(v.width_m, _WIDEST),
                    )
                )
            v = v.model_copy(update={"roof": roof})
        volumes.append(v)
    if volumes == list(shell.volumes):
        return shell
    return shell.model_copy(update={"volumes": volumes, "gables": gables})
