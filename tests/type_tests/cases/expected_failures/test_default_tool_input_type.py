from roboz.models import Message, Str
from roboz import tool


@tool(default=True)
def default_takes_text(input: str, messages: list[Message]) -> Str:
    return Str(value=input)
