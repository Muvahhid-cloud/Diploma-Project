"""The AI's comparison of the built house with the uploaded picture (N4 step 4).

The app renders the imported house from a three-quarter view and the AI compares it with the
picture on the sheet; its answer is a corrected design composition (spec 1.4.0 — intent, never
geometry, decision 24) and the differences it saw, in plain sentences. The composition goes
back into the reading and the import is rebuilt from it deterministically, so the house is
corrected only through the same checked steps as the first import (docs/plan-import.md §6.11).
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.building.specification import Composition, Shell
from app.modules.plan_import.domain.sheet import sanitize_shell


class CompositionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    differences: list[str] = Field(
        default_factory=list,
        max_length=12,
        description="What differs between the picture and the 3D house, one short sentence "
        "each, most visible first; empty when they match.",
    )
    composition: Composition = Field(
        description="The corrected composition: the previous one with every difference that "
        "the composition can express fixed."
    )


class ShellCheck(BaseModel):
    """S5: the picture vs BuildAI's rendered house (plan-import.md §6.13): how close it is, what
    differs, and the corrected shell (intent in metres, decision 25). Invalid parts of the shell
    are left out one by one (`sanitize_shell`), never the whole answer."""

    model_config = ConfigDict(extra="forbid")

    match: int = Field(
        ge=0, le=10, description="How closely the 3D house already looks like the picture."
    )
    differences: list[str] = Field(
        default_factory=list,
        max_length=12,
        description="What differs, one short sentence each, most visible first.",
    )
    shell: Shell = Field(description="The corrected shell.")
    shell_dropped: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="before")
    @classmethod
    def _tolerant(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("shell"), dict):
            shell, dropped = sanitize_shell(data["shell"])
            data = {**data, "shell_dropped": dropped}
            if shell is not None:
                data["shell"] = shell
        return data
