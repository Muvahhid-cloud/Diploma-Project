"""Provider-neutral request/response types shared by prompts, providers and the interpreter."""

import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from app.modules.ai.schemas.generation import GenerationOptions

# Receives the answer's text as it is produced (streaming), piece by piece, in order.
TextCallback = Callable[[str], Awaitable[None]]


class AITask(StrEnum):
    GENERATE_SPECIFICATION = "generate_specification"
    REPAIR_SPECIFICATION = "repair_specification"
    PLAN_MODIFICATION = "plan_modification"
    READ_FLOOR_PLAN = "read_floor_plan"
    READ_DRAWING_SHEET = "read_drawing_sheet"
    CHECK_COMPOSITION = "check_composition"  # N4 step 4: our 3D vs the uploaded picture
    CHECK_SHELL = "check_shell"  # S5: our rendered shell vs the uploaded picture
    READ_SHELL_OPENINGS = "read_shell_openings"  # S4: windows/doors of a picture's shell
    MARK_PICTURE = "mark_picture"  # decision 26: positions the sizes are measured from


@dataclass(frozen=True)
class AIImage:
    """An image sent with a message (vision models), provider-neutral."""

    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    data: bytes

    def base64(self) -> str:
        return base64.b64encode(self.data).decode("ascii")


@dataclass(frozen=True)
class AIMessage:
    role: Literal["user", "assistant"]
    content: str
    # Images come before the text (vision models read them first).
    images: tuple[AIImage, ...] = ()


@dataclass(frozen=True)
class StructuredRequest:
    task: AITask
    prompt_version: str
    system: str
    messages: tuple[AIMessage, ...]
    output_name: str
    output_description: str
    output_schema: dict[str, Any]
    max_tokens: int
    # The user's original request, for providers that do not run a language model (mock).
    user_prompt: str = ""
    options: GenerationOptions | None = None
    # Modification requests: the model digest (for providers that do not run a model: mock).
    modification_context: dict[str, Any] | None = None
    # Overrides the provider's timeout for this call (long vision answers, e.g. drawing sheets).
    timeout_s: float | None = None


@dataclass(frozen=True)
class StructuredResult:
    data: dict[str, Any] | None  # the structured output; None if the model returned none
    raw_output: str  # what the model returned, serialized (stored in ai_runs for debugging)
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    stop_reason: str | None = None
    # Provider-reported request cost in USD (OpenRouter credits); None when not reported.
    cost_usd: Decimal | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RepairInput:
    previous_output: str  # raw output of the rejected attempt
    issues: tuple[str, ...]  # "path: message" lines
