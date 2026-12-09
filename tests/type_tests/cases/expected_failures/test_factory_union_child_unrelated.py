from __future__ import annotations

from roboz.models import Int, Message, Str, Strs
from roboz import factory


@factory
def factory_union_parent(input: Int, messages: list[Message], ctx: None) -> Int | Str:
    return input


@factory(chained_to=factory_union_parent, chain_condition=lambda x: True)
def factory_union_child_bad(input: Strs, messages: list[Message], ctx: None) -> Strs:
    return input
