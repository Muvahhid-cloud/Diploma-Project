"""Consensus of several readings of the same picture (S2.1, plan-import.md §6.15).

One AI reading of a picture-only sheet varies from run to run (the roof read as hip in one,
gable in the next; a garage seen or missed). The sheet is read several times and the readings
vote fact by fact: storeys, the number of house volumes, the garage, the main roof's type,
ridge and pitch, roof bands, chimneys and the base course. The reading that agrees with the
most majorities is kept whole (its boxes stay consistent with each other), then the main
roof, bands, chimneys and base course are set to the majority. Pure and deterministic: ties go
to the earlier reading.
"""

from collections import Counter
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from statistics import median
from typing import Any

from app.modules.building.specification import Shell, ShellVolume
from app.modules.plan_import.domain.sheet import SheetReading


@dataclass(frozen=True)
class Vote:
    sheet: SheetReading  # the agreed reading
    chosen: int  # index of the reading kept whole
    notes: list[str]  # what was agreed, "fact: value (k/n)"


def _main(shell: Shell) -> ShellVolume:
    house = [v for v in shell.volumes if not v.garage]
    return max(house, key=lambda v: (v.width_m * v.depth_m * v.storeys, -shell.volumes.index(v)))


def facts_of(shell: Shell) -> dict[str, Hashable]:
    """The facts the readings vote on (also kept by the refine round, service.py)."""
    main = _main(shell)
    return {
        "storeys": max(v.base_storey + v.storeys for v in shell.volumes if not v.garage),
        "house volumes": sum(1 for v in shell.volumes if not v.garage),
        "garage": any(v.garage for v in shell.volumes),
        "main roof": main.roof.type.value,
        "main ridge": main.roof.ridge if main.roof.type.value == "gable" else None,
        "low eaves": main.roof.eaves_m is not None,
        "roof bands": frozenset(
            f.value for b in shell.bands if b.volume == main.key for f in b.facades
        )
        or (frozenset({"all"}) if any(b.volume == main.key for b in shell.bands) else frozenset()),
        "chimney": bool(shell.chimneys),
        "base course": shell.plinth is not None,
    }


def _majority(values: list[Hashable]) -> tuple[Hashable, int]:
    counts = Counter(values)
    best = max(counts.values())
    value = next(v for v in values if counts[v] == best)  # ties: the earliest reading
    return value, best


def vote(sheets: list[SheetReading]) -> Vote:
    """The agreed reading of `sheets` (readings of one picture, in reading order)."""
    with_shell = [
        (i, s, s.building.shell) for i, s in enumerate(sheets) if s.building.shell is not None
    ]
    if len(with_shell) < 2:
        if with_shell:
            return Vote(with_shell[0][1], with_shell[0][0], [])
        return Vote(sheets[0], 0, [])
    shells: list[Shell] = [sh for _, _, sh in with_shell]
    facts = [facts_of(sh) for sh in shells]
    n = len(facts)
    agreed: dict[str, tuple[Hashable, int]] = {
        k: _majority([f[k] for f in facts]) for k in facts[0]
    }
    scores = [sum(f[k] == agreed[k][0] for k in agreed) for f in facts]
    pick = max(range(n), key=lambda j: (scores[j], -j))
    index, sheet, shell = with_shell[pick]
    main = _main(shell)

    def donor(test: Callable[[dict[str, Hashable]], bool]) -> Shell | None:
        return next((shells[j] for j in range(n) if test(facts[j])), None)

    roof: dict[str, Any] = {}
    if facts[pick]["main roof"] != agreed["main roof"][0] or (
        facts[pick]["main ridge"] != agreed["main ridge"][0]
    ):
        same = donor(
            lambda f: (
                f["main roof"] == agreed["main roof"][0]
                and f["main ridge"] == agreed["main ridge"][0]
            )
        )
        if same is not None:
            roof = {"type": _main(same).roof.type, "ridge": _main(same).roof.ridge}
    pitches: list[float] = [
        p
        for sh, f in zip(shells, facts, strict=True)
        if f["main roof"] == agreed["main roof"][0] and (p := _main(sh).roof.pitch_deg) is not None
    ]
    if pitches:
        roof["pitch_deg"] = round(median(pitches), 1)
    # Low eaves (1.7.0) as the majority saw them, at their median height.
    low: list[float] = [e for sh in shells if (e := _main(sh).roof.eaves_m) is not None]
    roof["eaves_m"] = round(median(low), 2) if agreed["low eaves"][0] and low else None
    volumes = [
        v.model_copy(update={"roof": v.roof.model_copy(update=roof)}) if v is main else v
        for v in shell.volumes
    ]
    update: dict[str, Any] = {"volumes": volumes}
    # Bands, chimneys and the base course of the main volume as the majority saw them, taken
    # from a reading that agrees (its main volume renamed to this reading's).
    if facts[pick]["roof bands"] != agreed["roof bands"][0]:
        src = donor(lambda f: f["roof bands"] == agreed["roof bands"][0])
        if src is not None:
            key = _main(src).key
            others = [b for b in shell.bands if b.volume != main.key]
            update["bands"] = others + [
                b.model_copy(update={"volume": main.key}) for b in src.bands if b.volume == key
            ]
    if facts[pick]["chimney"] != agreed["chimney"][0]:
        src = donor(lambda f: f["chimney"] == agreed["chimney"][0])
        if src is not None:
            key = _main(src).key
            update["chimneys"] = [
                c.model_copy(update={"volume": main.key}) for c in src.chimneys if c.volume == key
            ]
    if facts[pick]["base course"] != agreed["base course"][0]:
        src = donor(lambda f: f["base course"] == agreed["base course"][0])
        if src is not None:
            update["plinth"] = src.plinth
    voted = Shell.model_validate(shell.model_copy(update=update).model_dump())
    building = sheet.building.model_copy(update={"shell": voted})
    notes = [
        f"Read {n} times; kept reading {index + 1} (agrees on {scores[pick]} of {len(agreed)} "
        "facts). Agreed: "
        + ", ".join(f"{k} {_show(v)} ({c}/{n})" for k, (v, c) in agreed.items())
        + "."
    ]
    return Vote(sheet.model_copy(update={"building": building}), index, notes)


def _show(value: Hashable) -> str:
    if isinstance(value, frozenset):
        return "+".join(sorted(value)) or "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value) if value is not None else "-"
