"""Tool that lets an agent read its own current state."""

from dataclasses import dataclass
from typing import Literal

from pydantic import ConfigDict, Field

from roboz.agent.core import Agent
from roboz.models import Empty, Message, Str
from roboz.tooling._prompts import get_tool_instructions
from roboz.tooling.decorators import factory


@dataclass(frozen=True)
class OwnAgentContext:
    """The agent a self-inspection tool reports on.

    Wrap the agent instead of binding it directly: a tool bound to its own
    agent would send that agent's dependency inspection into itself.
    """

    agent: Agent


class SelfInspection(Empty):
    """Which part of its own state the agent wants to read."""

    operation: Literal["tools"] = Field(
        description=(
            "tools lists every tool and skill you can call right now and how "
            "to call each, naming first those added during this conversation."
        )
    )
    model_config = ConfigDict(extra="forbid")


@factory
def inspect_self(
    input: SelfInspection, messages: list[Message], ctx: OwnAgentContext
) -> Str:
    """Read your own current state.

    Use it when you are told that tools or skills were added, or to check the
    input a tool takes.
    """
    listing = get_tool_instructions(
        list(ctx.agent.active_tools.values()), with_agent_tool_use_instructions=False
    )
    added = ctx.agent.loaded_from_queue
    if not added:
        return Str(value=listing)
    names = "\n".join(f"- `{name}`" for name in added)
    return Str(value=f"## Added during this conversation\n\n{names}\n\n{listing}")
