from __future__ import annotations

from roboz.models import Message, Str
from roboz import factory


@factory
def parent(input: Str, messages: list[Message], ctx: None) -> Str:
    return input


@factory(chained_to=parent, default=True)
def chained_default(input: Str, messages: list[Message], ctx: None) -> Str:
    return input
