"""Random but buildable houses: a seed gives a shell specification, the layout engine builds it."""

import random
import uuid
from functools import cache
from pathlib import Path
from typing import Any

from app.modules.building.model import BuildingModel
from app.modules.building.specification import BuildingSpecification
from app.modules.layout.config import DEFAULT_CONFIG
from app.modules.layout.engine import LayoutError, generate_layout
from app.modules.rules.profile import BuildingRulesProfile
from app.shared.data_files import material_ids, rules_profile

DATA = Path(__file__).resolve().parents[4] / "data"
CONFIG = DEFAULT_CONFIG.model_copy(update={"shell_rooms": False})  # only the outside is seen
FACADES = ("front", "rear", "left", "right")
SKINS = ("white_plaster", "brick", "stone", "timber_cladding", "light_oak_cladding", "dark_metal")
PAINTS = (
    *("#f3f2ec", "#ffffff", "#e9e4d6", "#d9d4c7", "#c9c2b2", "#b9b7b0", "#8f9aa0", "#6f7f8a"),
    *("#4f6272", "#39444f", "#7d8a72", "#5f6b55", "#a9bcc6", "#8fb3bf", "#d8c08a", "#a8553f"),
    *("#2b2c2e", "#54382c", "#c7a98a"),
)
COVERINGS = (
    *("tiles_anthracite", "tiles_brown", "tiles_terracotta"),
    *("standing_seam_graphite", "standing_seam_black"),
)
SHUTTERS = ("#1f2326", "#26364a", "#2f4a3a", "#5a2a26", "#e8e6e0")


@cache
def _data() -> tuple[BuildingRulesProfile, frozenset[str]]:
    return rules_profile(DATA, "generic-residential@1"), frozenset(material_ids(DATA))


def _roof(rng: random.Random, garage: bool, storeys: int) -> dict[str, Any]:
    kind = rng.choices(("gable", "hip", "flat", "shed"), (55, 22, 13, 10))[0]
    if kind == "flat":
        return {"type": "flat"}
    steep = (8, 18) if kind == "shed" else (18, 45)
    roof: dict[str, Any] = {
        "type": kind,
        "pitch_deg": round(rng.uniform(*steep), 1),
        "overhang_m": round(rng.uniform(0.15, 0.7), 2),
        "covering": rng.choices(
            COVERINGS,
            (45, 25, 8, 12, 10),
        )[0],
    }
    if kind == "gable":
        roof["ridge"] = rng.choice(("along_street", "across_street"))
        if storeys == 2 and not garage and rng.random() < 0.2:
            roof["eaves_m"] = round(rng.uniform(0.6, 1.6), 2)
    return roof


def _row(rng: random.Random, length: float, storey: int, ground_door: bool) -> list[dict[str, Any]]:
    """The windows of one storey of one facade: sizes repeat, as in real houses."""
    base_w = rng.choice((0.6, 0.8, 0.9, 1.0, 1.2, 1.5, 1.8, 2.4))
    base_h = rng.choice((0.6, 1.0, 1.2, 1.4, 1.5, 1.8))
    n = max(0, min(6, round(length / rng.uniform(2.2, 4.5))))
    out: list[dict[str, Any]] = []
    for i in range(n):
        if rng.random() < 0.12:
            continue
        other = rng.random() < 0.25
        width = rng.choice((0.5, 0.7, 1.6, 2.2, 3.0)) if other else base_w
        height = rng.choice((0.5, 0.9, 1.4)) if other else base_h
        glass_door = ground_door and storey == 0 and rng.random() < 0.3
        if glass_door:
            width, height = rng.choice((0.9, 1.8, 2.4, 3.0)), 2.15
        shift = rng.uniform(-0.12, 0.12)
        out.append(
            {
                "center": round(min(1.0, max(0.0, (i + 0.5 + shift) / n)), 3),
                "width_m": min(width, round(length * 0.8, 1)),
                "height_m": height,
                "sill_m": 0.0 if glass_door else round(max(0.2, 2.1 - height), 2),
                "kind": "glass_door" if glass_door else "window",
                "storey": storey,
            }
        )
    return out


def random_shell(rng: random.Random) -> dict[str, Any]:
    storeys = rng.choices((1, 2), (40, 60))[0]
    width, depth = round(rng.uniform(7, 16), 1), round(rng.uniform(6.5, 11), 1)
    volumes: list[dict[str, Any]] = [
        {
            **{"key": "main", "x_m": 0, "y_m": 0, "width_m": width, "depth_m": depth},
            **{"storeys": storeys, "roof": _roof(rng, False, storeys)},
        }
    ]
    if rng.random() < 0.6:
        gw, gd = rng.choice((3.6, 4.2, 5.8, 6.4)), round(rng.uniform(5.8, 7), 1)
        left = rng.random() < 0.5
        volumes.append(
            {
                **{"key": "garage", "x_m": -gw if left else width, "storeys": 1, "garage": True},
                **{"y_m": round(rng.uniform(-1.5, max(0.1, depth - gd)), 1), "width_m": gw},
                **{"depth_m": gd, "roof": _roof(rng, True, 1)},
            }
        )
    if rng.random() < 0.35:  # a wing in front of or behind the house
        ww, wd = round(rng.uniform(3, width * 0.6), 1), round(rng.uniform(1, 4), 1)
        volumes.append(
            {
                **{"key": "wing", "x_m": round(rng.uniform(0, width - ww), 1), "width_m": ww},
                **{"y_m": -wd if rng.random() < 0.6 else depth, "depth_m": wd},
                **{"storeys": rng.randint(1, storeys), "roof": _roof(rng, False, 1)},
            }
        )
    openings: list[dict[str, Any]] = []
    shutters = rng.choice(SHUTTERS) if rng.random() < 0.2 else None
    for v in volumes:
        if v.get("garage"):
            continue
        for facade in FACADES:
            length = v["width_m"] if facade in ("front", "rear") else v["depth_m"]
            for storey in range(v["storeys"]):
                for o in _row(rng, length, storey, facade != "front"):
                    if shutters and facade == "front" and o["kind"] == "window":
                        o["shutters"] = shutters
                    openings.append({"volume": v["key"], "facade": facade, **o})
    faces: list[dict[str, Any]] = [{"color": rng.choice(PAINTS), "skin": "white_plaster"}]
    if rng.random() < 0.3:
        faces = [{"skin": rng.choice(SKINS)}]
    if rng.random() < 0.35:
        faces.append(
            {
                "storeys": rng.choice(("ground", "upper")),
                "skin": rng.choice(SKINS),
                "volume": "main",
            }
        )
    shell: dict[str, Any] = {"volumes": volumes, "openings": openings[:80], "faces": faces}
    if volumes[0]["roof"]["type"] in ("gable", "hip") and rng.random() < 0.4:
        shell["gables"] = [
            {
                **{"volume": "main", "facade": facade, "center": round(rng.uniform(0.2, 0.8), 2)},
                **{"width_m": round(rng.uniform(2.4, min(5.5, width * 0.5)), 1)},
                **{"type": rng.choices(("gable", "shed"), (80, 20))[0]},
                **({"skin": rng.choice(SKINS)} if rng.random() < 0.4 else {}),
            }
            for facade in rng.sample(("front", "rear"), rng.randint(1, 2))
        ]
    if rng.random() < 0.25:
        shell["chimneys"] = [
            {
                **{"volume": "main", "facade": rng.choice(FACADES)},
                **{
                    "center": round(rng.uniform(0.2, 0.8), 2),
                    "skin": rng.choice(("brick", "stone")),
                },
            }
        ]
    if rng.random() < 0.3:
        shell["plinth"] = {
            "height_m": round(rng.uniform(0.3, 1.0), 2),
            "skin": rng.choice(("stone", "brick", "exposed_concrete")),
        }
    if rng.random() < 0.15:
        shell["raised_m"] = round(rng.uniform(0.5, 1.5), 1)
    return shell


def random_spec(seed: int) -> BuildingSpecification:
    rng = random.Random(seed)  # noqa: S311
    shell = random_shell(rng)
    storeys = shell["volumes"][0]["storeys"]
    kinds = [("living", 0), ("kitchen", 0), ("bathroom", storeys - 1), ("bedroom", storeys - 1)]
    features: dict[str, Any] = {}
    for v in shell["volumes"]:
        if v.get("garage"):
            features["garage"] = {"cars": 1 if v["width_m"] < 5 else 2}
    if rng.random() < 0.6:
        features["porch"] = {
            **{"width_m": round(rng.uniform(2, 11), 1), "depth_m": round(rng.uniform(1.2, 2.6), 1)},
            **{"roof": rng.choice(("flat", "gable", "shed"))},
            **{"posts": rng.choice(("metal", "stone", "timber"))},
        }
    return BuildingSpecification.model_validate(
        {
            "schema_version": "1.6.0",
            "name": f"Training house {seed}",
            "targets": {"storeys": storeys},
            "rooms": [{"key": k, "type": k, "level": level} for k, level in kinds],
            "shell": shell,
            "features": features,
            "design": {
                "frame_finish": rng.choice(("anthracite", "black", "white", "brown", "white"))
            },
        }
    )


def random_house(seed: int) -> BuildingModel | None:
    """The built house, or None when this seed's shell cannot be built."""
    profile, materials = _data()
    try:
        return generate_layout(
            random_spec(seed),
            profile,
            id_namespace=uuid.UUID(int=seed),
            material_ids=materials,
            config=CONFIG,
        ).model
    except (LayoutError, ValueError):
        return None
