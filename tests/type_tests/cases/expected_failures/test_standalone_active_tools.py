from roboz.llm import MockLLMEndpoint, get_completion
from roboz.models import Message, Role, Str
from roboz.tools import stop

get_completion(
    messages=[Message(role=Role.USER, content="hello")],
    endpoint=MockLLMEndpoint([]),
    LlmOutputModel=Str,
    active_tools=[stop],
)
