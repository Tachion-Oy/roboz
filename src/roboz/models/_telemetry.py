"""Telemetry metadata carried by tool and model outputs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class LLMTelemetry(BaseModel):
    """Provider route id, model id, and billed usage; aligned with messages."""

    model_config = ConfigDict(extra="forbid")

    endpoint: str | None = None
    model: str | None = None
    token_input: int | None = None
    token_output: int | None = None


class ToolTelemetry(BaseModel):
    """Optional typed observations a result contributes to its success event."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_outcome: Literal["replied", "timed_out"] | None = None
