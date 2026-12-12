"""Typed events emitted by the agent runtime."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from roboz.models import Message
from roboz.runtime.observability import (
    RuntimeEventCategory,
    RuntimeEventKind,
    RuntimeEventLevel,
)
from roboz.runtime.persistence.schema import RunStatus
from roboz.models import Role


@dataclass(frozen=True)
class MessageEvent:
    """Completed conversation message emitted in sequence order."""

    message: Message
    sequence: int
    message_id: str | None = None


@dataclass(frozen=True)
class RunLifecycleEvent:
    """Start or stop transition for one agent run."""

    kind: Literal["started", "stopped"]
    agent_name: str
    sequence: int
    agent_description: str | None = None
    parent_agent_name: str | None = None
    status: RunStatus | None = None
    api_name: str | None = None
    model_name: str | None = None
    max_context_tokens: int | None = None
    temperature: float | None = None
    output_format: Literal["text", "json"] | None = None


@dataclass(frozen=True)
class ScriptOutputEvent:
    """Raw output a tool printed while it ran; ``caller`` names that tool."""

    content: str
    sequence: int
    caller: str | None = None


@dataclass(frozen=True)
class MessageDeltaEvent:
    """One streamed assistant-text fragment."""

    message_id: str
    delta: str
    chunk_index: int
    role: Role
    agent_name: str
    sequence: int


@dataclass(frozen=True)
class RuntimeEvent:
    """Structured lifecycle observation for a tool or model call."""

    category: RuntimeEventCategory
    kind: RuntimeEventKind
    level: RuntimeEventLevel
    message: str
    sequence: int
    agent_name: str
    data: dict[str, Any] | None = None


@dataclass(frozen=True)
class ScriptOutput:
    """Raw output a tool prints while it runs."""

    content: str


@dataclass(frozen=True)
class MessageDelta:
    """One streamed fragment of the assistant's answer."""

    delta: str


@dataclass(frozen=True)
class RuntimeObservation:
    """Structured lifecycle observation for a tool or model call."""

    category: RuntimeEventCategory
    kind: RuntimeEventKind
    level: RuntimeEventLevel
    message: str
    data: dict[str, Any] | None = None


PipeInput = Message | MessageDelta | ScriptOutput | RuntimeObservation
PipeEvent = (
    MessageEvent
    | RunLifecycleEvent
    | ScriptOutputEvent
    | MessageDeltaEvent
    | RuntimeEvent
)
EventSink = Callable[[PipeEvent], None]
