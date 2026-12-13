from __future__ import annotations

from typing import assert_type

from roboz import Factory, Tool, factory, tool
from roboz.models import Int, Message, Str


@tool(default=True)
def default_tool(input: Str, messages: list[Message]) -> Int:
    return Int(value=len(input.value))


assert_type(default_tool, Tool[Str, Int])
assert_type(default_tool.copy(), Tool[Str, Int])


@factory(default=True)
def default_factory(input: Str, messages: list[Message], ctx: int) -> Int:
    return Int(value=ctx)


assert_type(default_factory, Factory[Str, Int, int])
assert_type(default_factory(1), Tool[Str, Int])
assert_type(default_factory(1, default=False), Tool[Str, Int])
