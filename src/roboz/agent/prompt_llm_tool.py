"""Factory tool that asks a model to choose an agent action."""

from dataclasses import dataclass
from typing import Self

from roboz.dependencies import ExternalDependency
from roboz.exceptions import NonexistentTool
from roboz.llm import (
    EndpointLike,
    LLMTelemetryDict,
    call_llm_api,
    get_truncated_messages_for_context,
)
from roboz.llm.completion import JSONDict, _structured_completion
from roboz.models import BaseNames, Empty, Invoke, Message, MessageDelta
from roboz.runtime.pipe import EventPipe
from roboz.tooling.context import HasExternalDependencies, Materializable
from roboz.tooling.core import Tool
from roboz.tooling.decorators import factory


@dataclass(frozen=True, kw_only=True)
class PromptLLMContext(HasExternalDependencies, Materializable):
    """Model, available actions, and output pipe for one LLM prompt."""

    endpoint: EndpointLike
    active_tools: tuple[Tool, ...]
    pipe: EventPipe

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Report the prompt's endpoint; the agent owns its action-tool graph."""
        return self.endpoint.external_dependencies()

    def materialize(self) -> Self:
        """Initialize the prompt endpoint before the factory callable runs."""
        if not self.active_tools:
            raise ValueError("Action selection requires at least one active tool.")
        if isinstance(self.endpoint, Materializable):
            self.endpoint.materialize()
        return self


def _validate_action(response: JSONDict, tools: tuple[Tool, ...]) -> None:
    """Check the action envelope and the selected tool's inputs without dispatch."""
    action = Invoke.model_validate(response)
    for tool in tools:
        if tool.name == action.action:
            inputs = response.copy()
            del inputs[BaseNames.ACTION_FIELD]
            del inputs[BaseNames.RATIONALE_FIELD]
            tool.InputModel.model_validate(inputs)
            return
    raise NonexistentTool


@factory(default=True)
def prompt_llm(input: Empty, messages: list[Message], ctx: PromptLLMContext) -> Invoke:
    """Ask the LLM to choose and prepare the next available agent action."""

    def start_stream_attempt() -> None:
        ctx.pipe.start_message()

    def request() -> tuple[str, LLMTelemetryDict]:
        visible = get_truncated_messages_for_context(messages)
        start_stream_attempt()
        return call_llm_api(
            ctx.endpoint,
            visible,
            on_delta=lambda delta: ctx.pipe(MessageDelta(delta)),
            pipe=ctx.pipe,
            notify_image_omission=True,
            start_replacement_stream=start_stream_attempt,
        )

    response = _structured_completion(
        messages,
        request,
        lambda data: _validate_action(data, ctx.active_tools),
        ctx.pipe,
    )
    return Invoke.model_validate(response)
