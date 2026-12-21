"""Tools for sending messages to and requesting input from users."""

from pydantic import ConfigDict, Field, field_validator

from roboz.models import All, Message, Role, Str, StrImage, ToolTelemetry
from roboz.models.truncation import NO_MESSAGE
from roboz.runtime.io import interact_with_user
from roboz.tooling.decorators import factory

NO_REPLY = "The user did not respond"


class PromptUser(Str):
    """User prompt text with an optional bounded reply wait."""

    timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        description=(
            "If set, wait at most this many seconds for a reply before continuing. "
            "The user can reply at any time before then to interrupt the wait."
        ),
    )
    model_config = ConfigDict(extra="forbid")

    @field_validator("value")
    @classmethod
    def validate_prompt_text(cls, value: str) -> str:
        """Reject unexpected C0 controls so the model can repair the prompt."""
        for character in value:
            if ord(character) < 32 and character not in "\t\r\n":
                raise ValueError(
                    f"Replace control character U+{ord(character):04X} with the intended text."
                )
        return value


def _result(reply: Str | StrImage | None, fallback: str) -> Str | StrImage:
    if reply is None:
        return Str(value=fallback, tool_telemetry=ToolTelemetry(input_outcome="timed_out"))
    return reply.model_copy(update={"tool_telemetry": ToolTelemetry(input_outcome="replied")})


@factory
def prompt_user(input: PromptUser, messages: list[Message], ctx: str) -> Str | StrImage:
    """Send the user a message and wait for their reply.

    Set a timeout only when the task requires a bounded wait; otherwise wait
    indefinitely. A timed-out request continues with the configured fallback.
    """
    reply = interact_with_user(
        input.value, with_reply=True, timeout=input.timeout_seconds, accepts_images=True
    )
    return _result(reply, ctx)


@factory
def message_user(input: Str, messages: list[Message], ctx: str) -> Str:
    """Send the configured fixed message to the user without awaiting a reply."""
    _ = interact_with_user(ctx, with_reply=False)
    return Str(value=ctx)


@factory(default=True)
def prompt_user_at_start(input: All, messages: list[Message], ctx: str) -> Str | StrImage:
    """Prompt the user only at the start of a conversation.

    Use this as a default tool when the agent needs an initial user response.
    """
    if any([m.role == Role.ASSISTANT for m in messages]):
        return Str(value="", truncation=NO_MESSAGE)
    reply = interact_with_user(ctx, with_reply=True, accepts_images=True)
    return _result(reply, NO_REPLY)
