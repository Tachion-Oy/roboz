"""Agent action validation and model repair contracts."""

import json

import pytest

from roboz import Agent, tool
from roboz.agent import AgentMode
from roboz.llm import MockLLMEndpoint
from roboz.models import Empty, Message, Role, Stop
from roboz.runtime.events import MessageDeltaEvent
from roboz.tools import stop


@pytest.mark.parametrize(
    "reply, accepted",
    [
        ("plain text", False),
        ("[]", False),
        pytest.param('{"value":' + "9" * 5000 + "}", False, id="oversized-integer"),
        pytest.param('{"value":' + "[" * 5000, False, id="deep-nesting"),
        ('{"action":"stop"}', False),
        ('{"action":"unknown","rationale":"done"}', False),
        ('{"action":"stop","rationale":"done","extra":1}', False),
        ('{"action":"stop","rationale":"done","value":"ok"}', True),
    ],
)
def test_accepts_action_checks_the_registered_schema_without_execution(reply, accepted):
    endpoint = MockLLMEndpoint(["unused"])
    agent = Agent(
        name="probe", system_prompt="Test.", tools=[stop], agent_endpoint=endpoint
    )
    assert agent.accepts_action(reply) is accepted
    assert agent.messages == []
    assert endpoint.mock_responses == ["unused"]


def test_accepts_action_follows_changes_to_the_active_tools():
    @tool
    def finish(input: Empty, messages: list[Message]) -> Stop:
        raise AssertionError("validation executed a tool")

    agent = Agent(name="probe", system_prompt="Test.", agent_endpoint=MockLLMEndpoint([]))
    reply = json.dumps({"action": "finish", "rationale": "ok", "extra": 1})
    assert not agent.accepts_action(reply)
    agent.add(tools=[finish])
    assert agent.accepts_action(reply)


def test_no_actions_fails_before_request_or_repair():
    endpoint = MockLLMEndpoint(["unused"])
    agent = Agent(
        name="empty", mode=AgentMode.AUTONOMOUS,
        system_prompt="Test.", agent_endpoint=endpoint,
    )
    assert not agent.accepts_action('{"action":"stop","rationale":"done"}')
    with pytest.raises(ValueError, match="active tool"):
        agent.invoke()
    assert endpoint.mock_responses == ["unused"]
    assert all(m.role != Role.ERROR for m in agent.messages)


def test_invalid_actions_retry_in_separate_streams():
    events = []
    agent = Agent(
        name="repair", system_prompt="Test.", tools=[stop], event_sinks=[events.append],
        agent_endpoint=MockLLMEndpoint([
            {"action": "missing", "rationale": "test"},
            {"action": "stop"},
            {"action": "stop", "rationale": "test", "value": 1},
            {"action": "stop", "rationale": "test", "value": "ok"},
        ]),
    )
    result, messages = agent.invoke()
    assert result.value == "ok"
    assert len([m for m in messages if m.role == Role.ERROR]) == 3
    assert len({e.message_id for e in events if isinstance(e, MessageDeltaEvent)}) == 4
