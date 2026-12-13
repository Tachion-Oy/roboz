from roboz.models import Message, Str
from roboz import factory


@factory(default=True)
def default_without_context(input: Str, messages: list[Message]) -> Str:
    return input
