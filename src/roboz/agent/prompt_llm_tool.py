"""Factory tool that asks a model to choose an agent action."""

from dataclasses import dataclass
from json import JSONDecodeError
from typing import Self

from pydantic import ValidationError

from roboz.dependencies import ExternalDependency
from roboz.exceptions import NonexistentTool
from roboz.llm import EndpointLike, call_llm_api
from roboz.llm.completion import JSONDict, _structured_completion, decode_raw_JSON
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


def _parse_action(raw_response: str, tools: tuple[Tool, ...]) -> JSONDict:
    """Validate the action envelope and the selected tool's input separately."""
    response = decode_raw_JSON(raw_response)
    action = Invoke.model_validate(response)
    for tool in tools:
        if tool.name == action.action:
            inputs = response.copy()
            del inputs[BaseNames.ACTION_FIELD]
            del inputs[BaseNames.RATIONALE_FIELD]
            tool.InputModel.model_validate(inputs)
            return response
    raise NonexistentTool


def _accepts_action(reply: str, tools: tuple[Tool, ...]) -> bool:
    try:
        _parse_action(reply, tools)
    except (NonexistentTool, JSONDecodeError, ValidationError):
        return False
    return True


@factory(default=True)
def prompt_llm(
    input: Empty, messages: list[Message], ctx: PromptLLMContext
) -> Invoke:
    """Ask the LLM to choose and prepare the next available agent action."""
    endpoint = ctx.endpoint

    def start_stream_attempt() -> None:
        ctx.pipe.start_message()

    response = _structured_completion(
        messages=messages,
        parse=lambda raw: _parse_action(raw, ctx.active_tools),
        call_llm_api=lambda x: call_llm_api(
            endpoint,
            x,
            on_delta=lambda delta: ctx.pipe(MessageDelta(delta)),
            pipe=ctx.pipe,
            notify_image_omission=True,
            start_replacement_stream=start_stream_attempt,
        ),
        error_pipe=ctx.pipe,
        on_attempt_start=start_stream_attempt,
    )
    return Invoke.model_validate(response)
