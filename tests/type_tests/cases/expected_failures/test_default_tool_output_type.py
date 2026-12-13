from roboz.models import Message, Str
from roboz import tool


@tool(default=True)
def default_returns_text(input: Str, messages: list[Message]) -> str:
    return input.value
