from __future__ import annotations

from roboz.models import Message, Str
from roboz import tool


@tool
def parent(input: Str, messages: list[Message]) -> Str:
    return input


@tool(chained_to=parent, default=True)
def chained_default(input: Str, messages: list[Message]) -> Str:
    return input
