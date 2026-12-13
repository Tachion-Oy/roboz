from __future__ import annotations

from roboz.models import Int, Message, Str
from roboz import factory, tool


@factory(default=True)
def default_parent_str(input: Str, messages: list[Message], ctx: None) -> Str:
    return input


@tool(chained_to=default_parent_str)
def child_expects_int(input: Int, messages: list[Message]) -> Int:
    return input
