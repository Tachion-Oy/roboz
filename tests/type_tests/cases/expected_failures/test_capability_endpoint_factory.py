from roboz.shed.capabilities import (
    Compactification,
    ConversationSnapshots,
    MemoryConsolidation,
)

from roboz.llm import MockLLMEndpoint
from roboz.runtime import EventPipe


def endpoint_factory(pipe: EventPipe) -> MockLLMEndpoint:
    return MockLLMEndpoint([])


capability = Compactification(endpoint=endpoint_factory)

snapshots = ConversationSnapshots(endpoint=endpoint_factory)
consolidation = MemoryConsolidation(endpoint=endpoint_factory)
