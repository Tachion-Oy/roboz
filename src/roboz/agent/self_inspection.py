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
            "to call each, naming first those added during this conversation "
            "and those switched off."
        )
    )
    model_config = ConfigDict(extra="forbid")


@factory
def inspect_self(
    input: SelfInspection, messages: list[Message], ctx: OwnAgentContext
) -> Str:
    """Read your own current state.

    Use it when you are told that tools or skills were added or switched off,
    or to check the input a tool takes.
    """
    agent = ctx.agent
    sections = {
        "Added during this conversation": [
            name for name in agent.loaded_from_queue if name not in agent.unavailable
        ],
        "No longer available": sorted(agent.unavailable),
    }
    parts = [
        f"## {title}\n\n" + "\n".join(f"- `{name}`" for name in names)
        for title, names in sections.items()
        if names
    ]
    parts.append(
        get_tool_instructions(
            [t for t in agent.active_tools.values() if t.name not in agent.unavailable],
            with_agent_tool_use_instructions=False,
        )
    )
    return Str(value="\n\n".join(parts))
