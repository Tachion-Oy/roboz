from roboz.models import Empty, Message
from roboz import factory
from roboz.llm import LLMEndpoint, LLMEndpointRoute


@factory
def fixed(input: Empty, messages: list[Message], ctx: LLMEndpoint) -> Empty:
    return input


def bind(endpoint: LLMEndpoint) -> None:
    fixed(LLMEndpointRoute(lambda: endpoint))
