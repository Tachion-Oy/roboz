"""Plain contexts still require the concrete class declared by the factory."""

from roboz.models import Message, Str
from roboz import factory
from roboz.dependencies import ExecutableDependency
from tests.type_tests.fixtures.primitive_contexts import PrefixContext, ProgramContext


@factory
def add_prefix(input: Str, messages: list[Message], ctx: PrefixContext) -> Str:
    return Str(value=ctx.prefix + input.value)


add_prefix(ProgramContext(executable=ExecutableDependency("python")))
