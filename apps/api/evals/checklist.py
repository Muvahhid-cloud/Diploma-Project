"""Picture checklists and the fidelity score (S6, docs/roadmap.md, decision 25).

A checklist (`evals/pictures/<name>.json`, version 2) lists what the picture shows that a built
house can be checked against: storeys, footprint, roofs, bands, garage, porch, skins, glazing,
set-backs. Every item has a weight; the fidelity score is the share of the weight the built
house earns (0-100). Items are measured on the model (`evals/fidelity_facts.py measure_house`),
never on the AI's reading, so the score says what was built, not what was understood.

Writing a checklist: only what is clearly visible in the picture; leave out what is hidden or
unsure (an item that is not listed is not scored). Never change a checklist to match a result.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Facade = Literal["front", "rear", "left", "right"]
CHECKLIST_VERSION = 2

# Weights: what makes the house recognisable weighs most (storeys, main roof, the volumes).
WEIGHTS: dict[str, int] = {
    "importable": 3,
    "storeys": 3,
    "footprint_shape": 2,
    "width_m": 1,
    "depth_m": 1,
    "main_roof": 3,
    "main_ridge": 1,
    "roof_types": 1,
    "roof_volumes": 2,
    "roof_bands": 2,
    "garage": 2,
    "garage_under_upper": 1,
    "garage_door_facade": 1,
    "entrance_facade": 1,
    "porch": 1,
    "balconies": 1,
    "covered_balcony": 1,
    "chimney": 1,
    "plinth": 1,
    "offsets": 2,
    "skins": 1,
    "floor_glass": 1,
    "ribbon_windows": 1,
    "windows_min": 1,
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Size(_Model):
    value: float = Field(gt=0)
    tolerance: float = Field(default=0.15, gt=0, le=1)  # relative


class Count(_Model):
    min: int = Field(default=0, ge=0)
    max: int | None = Field(default=None, ge=0)


class Skin(_Model):
    """A finish seen on a facade (null = any facade) and storey (null = any storey)."""

    facade: Facade | None = None
    storey: int | None = Field(default=None, ge=0, le=2)
    any_of: list[str] = Field(min_length=1)  # library finish ids


class Expect(_Model):
    importable: bool = True
    storeys: int | None = Field(default=None, ge=1, le=3)
    footprint_shape: list[str] = Field(default_factory=list)  # any of
    width_m: Size | None = None
    depth_m: Size | None = None
    main_roof: list[str] = Field(default_factory=list)  # any of
    main_ridge: Literal["along_street", "across_street"] | None = None
    roof_types: list[str] = Field(default_factory=list)  # each must be built somewhere
    roof_volumes: Count | None = None
    roof_bands: list[Facade] = Field(default_factory=list)
    garage: bool | None = None
    garage_under_upper: bool | None = None
    garage_door_facade: Facade | None = None
    entrance_facade: Facade | None = None
    porch: bool | None = None
    balconies: Count | None = None
    covered_balcony: bool | None = None
    chimney: bool | None = None
    plinth: bool | None = None
    # Per facade: the top storey "setback" (behind the ground storey's facade), "cantilever"
    # (beyond it) or "flush".
    offsets: dict[Facade, Literal["setback", "cantilever", "flush"]] = Field(default_factory=dict)
    skins: list[Skin] = Field(default_factory=list)
    floor_glass: list[int] = Field(default_factory=list)  # storeys with floor-to-ceiling glass
    ribbon_windows: bool | None = None
    windows_min: dict[Facade, int] = Field(default_factory=dict)


class Checklist(_Model):
    version: Literal[2] = 2
    source: str = Field(min_length=1)  # where the picture came from, in a sentence
    expect: Expect


class Item(_Model):
    id: str
    weight: int
    ok: bool
    expected: Any = None
    measured: Any = None


class Fidelity(_Model):
    score: float  # 0-100
    earned: int
    total: int
    items: list[Item]

    @property
    def missed(self) -> list[Item]:
        return [i for i in self.items if not i.ok]


# An offset counts as a set-back or cantilever from this many metres (the shell's own minimum
# for a separate volume is 0.3 m).
OFFSET_M = 0.3


def _offset_kind(value: float) -> str:
    if value >= OFFSET_M:
        return "cantilever"
    if value <= -OFFSET_M:
        return "setback"
    return "flush"


def score(facts: dict[str, Any] | None, importable: bool, expect: Expect) -> Fidelity:
    """Score a built house (`facts` = `measure_house(model).to_dict()`, None when nothing was
    built) against a checklist. Items the checklist leaves out are not scored."""
    items: list[Item] = []

    def add(key: str, ok: bool, expected: Any, measured: Any, *, label: str | None = None) -> None:
        items.append(
            Item(id=label or key, weight=WEIGHTS[key], ok=ok, expected=expected, measured=measured)
        )

    add("importable", importable == expect.importable, expect.importable, importable)
    if facts is None:
        # Nothing built: every other listed item is missed.
        for key in WEIGHTS:
            if key == "importable":
                continue
            value = getattr(expect, key)
            if value not in (None, [], {}):
                add(key, False, _plain(value), None)
        return _total(items)

    f = facts
    if expect.storeys is not None:
        add("storeys", f["storeys"] == expect.storeys, expect.storeys, f["storeys"])
    if expect.footprint_shape:
        add(
            "footprint_shape",
            f["footprint_shape"] in expect.footprint_shape,
            expect.footprint_shape,
            f["footprint_shape"],
        )
    for key in ("width_m", "depth_m"):
        size: Size | None = getattr(expect, key)
        if size is not None:
            ok = abs(f[key] - size.value) <= size.tolerance * size.value
            add(key, ok, size.value, f[key])
    if expect.main_roof:
        add("main_roof", f["main_roof"] in expect.main_roof, expect.main_roof, f["main_roof"])
    if expect.main_ridge is not None:
        main = _main_roof(f)
        ridge = main["ridge"] if main is not None else None
        add("main_ridge", ridge == expect.main_ridge, expect.main_ridge, ridge)
    for t in expect.roof_types:
        add("roof_types", t in f["roof_types"], t, f["roof_types"], label=f"roof_types:{t}")
    if expect.roof_volumes is not None:
        add(
            "roof_volumes",
            _in(f["roof_volumes"], expect.roof_volumes),
            expect.roof_volumes.model_dump(),
            f["roof_volumes"],
        )
    for side in expect.roof_bands:
        add("roof_bands", side in f["roof_bands"], side, f["roof_bands"], label=f"roof_band:{side}")
    if expect.garage is not None:
        add("garage", f["garage"] == expect.garage, expect.garage, f["garage"])
    if expect.garage_under_upper is not None:
        add(
            "garage_under_upper",
            f["garage_under_upper"] == expect.garage_under_upper,
            expect.garage_under_upper,
            f["garage_under_upper"],
        )
    if expect.garage_door_facade is not None:
        add(
            "garage_door_facade",
            expect.garage_door_facade in f["garage_door_facades"],
            expect.garage_door_facade,
            f["garage_door_facades"],
        )
    if expect.entrance_facade is not None:
        add(
            "entrance_facade",
            expect.entrance_facade in f["entrance_facades"],
            expect.entrance_facade,
            f["entrance_facades"],
        )
    for key in ("porch", "chimney", "plinth"):
        want = getattr(expect, key)
        if want is not None:
            add(key, f[key] == want, want, f[key])
    if expect.balconies is not None:
        add(
            "balconies",
            _in(f["balconies"], expect.balconies),
            expect.balconies.model_dump(),
            f["balconies"],
        )
    if expect.covered_balcony is not None:
        built = f["covered_balconies"] > 0
        add("covered_balcony", built == expect.covered_balcony, expect.covered_balcony, built)
    for side, kind in expect.offsets.items():
        value = f["offsets"].get(side)
        measured = _offset_kind(value) if value is not None else None
        add("offsets", measured == kind, kind, value, label=f"offset:{side}")
    for n, skin in enumerate(expect.skins):
        seen = _skins(f, skin)
        add(
            "skins",
            bool(seen & set(skin.any_of)),
            skin.model_dump(exclude_none=True),
            sorted(seen),
            label=f"skin:{n + 1}",
        )
    for storey in expect.floor_glass:
        add(
            "floor_glass",
            storey in f["floor_glass"],
            storey,
            f["floor_glass"],
            label=f"floor_glass:{storey}",
        )
    if expect.ribbon_windows is not None:
        built = f["ribbon_windows"] > 0
        add("ribbon_windows", built == expect.ribbon_windows, expect.ribbon_windows, built)
    for side, minimum in expect.windows_min.items():
        count = f["windows"].get(side, 0)
        add("windows_min", count >= minimum, minimum, count, label=f"windows:{side}")
    return _total(items)


def _total(items: list[Item]) -> Fidelity:
    total = sum(i.weight for i in items)
    earned = sum(i.weight for i in items if i.ok)
    return Fidelity(
        score=round(100.0 * earned / total, 1) if total else 0.0,
        earned=earned,
        total=total,
        items=items,
    )


def _in(value: int, count: Count) -> bool:
    return value >= count.min and (count.max is None or value <= count.max)


def _main_roof(f: dict[str, Any]) -> dict[str, Any] | None:
    for roof in f["roofs"]:
        if roof["band"] or roof["key"] == "roof:porch" or roof["key"].startswith("roof:balcony"):
            continue
        result: dict[str, Any] = roof
        return result
    return None


def _skins(f: dict[str, Any], skin: Skin) -> set[str]:
    if skin.storey is None:
        by_facade: dict[str, list[str]] = f["skins"]
        sides = [skin.facade] if skin.facade else list(by_facade)
        return {s for side in sides for s in by_facade.get(side, [])}
    storey: dict[str, list[str]] = f["skins_by_storey"].get(str(skin.storey), {})
    sides = [skin.facade] if skin.facade else list(storey)
    return {s for side in sides for s in storey.get(side, [])}


def _plain(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value
