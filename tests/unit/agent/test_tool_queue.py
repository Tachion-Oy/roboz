import pytest

from roboz.agent import Agent, OwnAgentContext, inspect_self
from roboz.llm.endpoints import MockLLMEndpoint
from roboz.models import Empty, Message, Str
from roboz.runtime.io import bind_api_user_io, reset_api_user_io
from roboz.skill.core import Skill
from roboz.tooling.decorators import tool
from roboz.tools import prompt_user_at_start, stop

WAIT_FOR_USER = dict(action="prompt_user", rationale="", value="waiting")
STOP = dict(action="stop", rationale="", value="done")


class HostAndUser:
    """While the agent waits for a reply, the host queues `items`; then the user replies."""

    def __init__(self, items: list) -> None:
        self.items = items
        self.agent: Agent

    def request_input(self, message, timeout=None, *, accepts_images=False):
        while self.items:
            self.agent.tool_queue.put(self.items.pop(0))
        return Str(value="I added tools for you")

    def notify(self, message: str) -> None:
        pass


@pytest.fixture
def waiting_agent():
    """Factory: an agent whose host queues `queued` while it waits for the user."""
    tokens = []

    def build(script: list[dict], *, queued: list, wait_by_default: bool = False):
        host = HostAndUser(queued)
        tokens.append(bind_api_user_io(host))
        host.agent = Agent(
            name="queue_agent",
            tools=[stop],
            default_tools=[prompt_user_at_start("hello")] if wait_by_default else None,
            system_prompt="prompt",
            agent_endpoint=MockLLMEndpoint(script),
        )
        return host.agent

    yield build

    for token in reversed(tokens):
        reset_api_user_io(token)


def _recording_tool(name: str, log: list[str]):
    @tool
    def recording_tool(input: Empty, messages: list[Message]) -> Str:
        log.append(name)
        return Str(value=name)

    recording_tool.name = name
    return recording_tool


def test_tool_queued_while_waiting_is_callable_after_the_reply(waiting_agent):
    log: list[str] = []
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="beta", rationale=""), STOP],
        queued=[_recording_tool("beta", log)],
    )

    out, _ = agent.invoke()

    assert out.value == "done"
    assert log == ["beta"]


def test_tool_queued_during_a_default_user_prompt_reaches_the_same_cycle(
    waiting_agent,
):
    log: list[str] = []
    agent = waiting_agent(
        [dict(action="beta", rationale=""), STOP],
        queued=[_recording_tool("beta", log)],
        wait_by_default=True,
    )

    out, _ = agent.invoke()

    assert out.value == "done"
    assert log == ["beta"]


def test_queued_chain_fires(waiting_agent):
    log: list[str] = []
    root = _recording_tool("root", log)

    @tool(chained_to=root)
    def follow(input: Str, messages: list[Message]) -> Str:
        log.append("follow")
        return input

    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="root", rationale=""), STOP],
        queued=[[root, follow]],
    )

    agent.invoke()

    assert log == ["root", "follow"]


def test_queued_skill_loads_on_demand(waiting_agent):
    log: list[str] = []
    skill = Skill(
        name="load_beta",
        description="makes beta available",
        instructions="use beta",
        tools=[_recording_tool("beta", log)],
    )
    agent = waiting_agent(
        [
            WAIT_FOR_USER,
            dict(action="load_beta", rationale=""),
            dict(action="beta", rationale=""),
            STOP,
        ],
        queued=[skill],
    )

    agent.invoke()

    assert log == ["beta"]
    assert skill in agent._loaded_skills


def test_inspect_self_names_queued_tools_and_how_to_call_them(waiting_agent):
    agent = waiting_agent(
        [
            WAIT_FOR_USER,
            dict(action="inspect_self", rationale="", operation="tools"),
            STOP,
        ],
        queued=[_recording_tool("beta", [])],
    )
    agent.add(tools=[inspect_self(OwnAgentContext(agent=agent))])

    _, messages = agent.invoke()

    listing = next(m.content for m in messages if "Added during" in m.content)
    assert "- `beta`" in listing
    assert "### `beta`" in listing
    assert "### `stop`" in listing
    assert agent.external_dependencies() == ()


def test_failed_add_registers_nothing(waiting_agent):
    agent = waiting_agent([], queued=[])
    before = dict(agent.active_tools)

    with pytest.raises(ValueError, match="Duplicate tool name"):
        agent.add(tools=[_recording_tool("fresh", []), _recording_tool("stop", [])])

    assert agent.active_tools == before
