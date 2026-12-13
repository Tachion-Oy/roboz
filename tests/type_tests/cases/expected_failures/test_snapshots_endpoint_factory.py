from roboz.llm import MockLLMEndpoint
from roboz.runtime import EventPipe
from roboz.shed.capabilities import ConversationSnapshots


def endpoint_factory(pipe: EventPipe) -> MockLLMEndpoint:
    return MockLLMEndpoint([])


ConversationSnapshots(endpoint=endpoint_factory)
