from __future__ import annotations

from roboz.models import Int, Message, Str
from roboz import tool


@tool(default=True)
def default_parent_str(input: Str, messages: list[Message]) -> Str:
    return input


@tool(chained_to=default_parent_str)
def child_expects_int(input: Int, messages: list[Message]) -> Int:
    return input
