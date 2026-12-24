from typing import Any, assert_type

from pydantic import BaseModel

from roboz import Agent
from roboz.llm import LLMTelemetryDict, MockLLMEndpoint, call_llm_api, get_completion
from roboz.llm.completion import JSONDict
from roboz.models import Message, Role, Str
from roboz.runtime import EventPipe

messages = [Message(role=Role.USER, content="hi")]
endpoint = MockLLMEndpoint(["raw", {"value": "structured"}])
assert_type(
    call_llm_api(endpoint, messages, pipe=EventPipe(), notify_image_omission=True),
    tuple[str, LLMTelemetryDict],
)


def caller(messages: list[Message]) -> tuple[str, LLMTelemetryDict]:
    return "text", {}


assert_type(get_completion(endpoint=endpoint, messages=messages), str)
assert_type(get_completion(call_llm_api=caller, messages=messages), str)
assert_type(
    get_completion(endpoint=endpoint, messages=messages, LlmOutputModel=None), str
)
assert_type(
    get_completion(endpoint=endpoint, messages=messages, LlmOutputModel=Str), JSONDict
)
assert_type(
    get_completion(call_llm_api=caller, messages=messages, LlmOutputModel=Str), JSONDict
)


def dynamic_options(model: type[BaseModel] | None, agent: Agent) -> None:
    assert_type(
        get_completion(endpoint=endpoint, messages=messages, LlmOutputModel=model),
        str | JSONDict,
    )
    assert_type(agent.accepts_action("reply"), bool)


def previous_mock_script(
    responses: list[dict[str, Any] | Exception],
) -> MockLLMEndpoint:
    return MockLLMEndpoint(responses)


def text_mock_script(responses: list[str]) -> MockLLMEndpoint:
    return MockLLMEndpoint(responses)
