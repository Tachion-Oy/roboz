from roboz.llm import MockLLMEndpoint
from roboz.runtime import EventPipe
from roboz.shed.capabilities import Compactification


def endpoint_factory(pipe: EventPipe) -> MockLLMEndpoint:
    return MockLLMEndpoint([])


Compactification(endpoint=endpoint_factory)
