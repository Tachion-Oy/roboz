"""Tests for roboz.agent.background_agent."""

import logging
from collections.abc import Callable
from threading import Event
from typing import cast

import pytest

from roboz.agent.background_agent import (
    BackgroundAgentContext,
    BackgroundAgentState,
    run_background_agent,
)
from roboz.agent.core import Agent, AgentMode
from roboz.llm import MockLLMEndpoint
from roboz.models import Empty, Message, Stop, Str
from roboz.runtime import EventPipe, interact_with_user
from roboz.runtime.persistence import RunStatus
from roboz.tooling import tool


class _TestAgent(Agent):
    def __init__(self, name: str, behavior: Callable[[], None]) -> None:
        super().__init__(
            name=name,
            system_prompt="Test background lifecycle.",
            agent_endpoint=MockLLMEndpoint([]),
        )
        self._behavior = behavior
        self.calls = 0

    def invoke(
        self, *, input: Empty | None = None, dry_run: bool = False
    ) -> tuple[Stop, list[Message]]:
        del input
        self.calls += 1
        status = RunStatus.FAILED
        self._initialize_pipe_for_invoke(dry_run=dry_run)
        try:
            self._behavior()
            status = RunStatus.COMPLETED
            return Stop(), []
        finally:
            self.pipe.finalize_run(status=status)


def test_run_background_agent_starts_once_while_thread_alive() -> None:
    started = Event()
    release = Event()

    def block() -> None:
        started.set()
        release.wait(timeout=2)

    agent = _TestAgent("blocking", block)
    ctx = BackgroundAgentContext(agent=agent, state=BackgroundAgentState())
    tool = run_background_agent(ctx)

    try:
        first = tool(input=Empty(), messages=[])
        assert started.wait(timeout=2)

        second = tool(input=Empty(), messages=[])

        assert first.status == "started"
        assert second.status == "alive"
        assert second.checks == 2
        assert agent.calls == 1
        assert ctx.state.thread is not None
        assert ctx.state.thread.is_alive()
    finally:
        release.set()
        assert ctx.state.thread is not None
        ctx.state.thread.join(timeout=2)


def test_run_background_agent_respawns_dead_thread() -> None:
    agent = _TestAgent("returning", lambda: None)
    events = []
    agent.pipe.add_sink(events.append)
    ctx = BackgroundAgentContext(agent=agent, state=BackgroundAgentState())
    tool = run_background_agent(ctx)

    first = tool(input=Empty(), messages=[])
    first_thread = ctx.state.thread
    assert first_thread is not None
    first_thread.join(timeout=2)

    second = tool(input=Empty(), messages=[])
    second_thread = ctx.state.thread
    assert second_thread is not None
    second_thread.join(timeout=2)

    assert first.status == "started"
    assert second.status == "restarted"
    assert first_thread is not second_thread
    assert agent.calls == 2
    assert [event.agent_type for event in events] == ["background"] * 4


def test_run_background_agent_isolates_exceptions_without_logging_their_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail() -> None:
        raise RuntimeError("provider-secret-value")

    agent = _TestAgent("failing", fail)
    ctx = BackgroundAgentContext(agent=agent, state=BackgroundAgentState())
    tool = run_background_agent(ctx)

    with caplog.at_level(logging.ERROR, logger="roboz.agent.background_agent"):
        out = tool(input=Empty(), messages=[])
        thread = ctx.state.thread
        assert thread is not None
        thread.join(timeout=2)

    assert out.status == "started"
    assert agent.calls == 1
    assert not thread.is_alive()
    assert "error_type=RuntimeError" in caplog.text
    assert "provider-secret-value" not in caplog.text


def test_autonomous_background_agent_has_no_direct_interaction_sidecar(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @tool
    def ask(input: Empty, messages: list[Message]) -> Str:
        reply = interact_with_user("question", with_reply=True)
        return Str(value="") if reply is None else reply

    agent = Agent(
        name="autonomous_background",
        mode=AgentMode.AUTONOMOUS,
        tools=[ask],
        system_prompt="Run the configured action.",
        agent_endpoint=MockLLMEndpoint(
            [{"action": "ask", "rationale": "run"}]
        ),
    )
    ctx = BackgroundAgentContext(agent=agent)

    with caplog.at_level(logging.ERROR, logger="roboz.agent.background_agent"):
        run_background_agent(ctx)(input=Empty(), messages=[])
        thread = ctx.state.thread
        assert thread is not None
        thread.join(timeout=2)

    assert not thread.is_alive()
    assert "error_type=UserInputUnavailableError" in caplog.text


def test_run_background_agent_times_out_without_started_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SilentAgent:
        name = "silent"
        pipe = EventPipe()

        @staticmethod
        def invoke() -> None:
            return None

    monkeypatch.setattr("roboz.agent.background_agent.BACKGROUND_START_TIMEOUT_S", 0.01)
    ctx = BackgroundAgentContext(
        agent=cast(Agent, SilentAgent()), state=BackgroundAgentState()
    )

    with pytest.raises(RuntimeError, match="did not persist its lifecycle event"):
        run_background_agent(ctx)(input=Empty(), messages=[])

    assert ctx.state.thread is not None
    ctx.state.thread.join(timeout=1)
    assert not ctx.state.thread.is_alive()


def test_context_constructors_own_fresh_state_and_can_explicitly_share_it():
    agent = _TestAgent("state_owner", lambda: None)
    first = BackgroundAgentContext(agent=agent)
    second = BackgroundAgentContext(agent=agent)
    shared = BackgroundAgentContext(agent=agent, state=first.state)
    bound = run_background_agent(first)
    rebound = run_background_agent(first)
    copied = bound.copy()

    assert first.state is not second.state
    assert shared.state is first.state
    assert first.state.thread is None
    assert first.state.checks == second.state.checks == 0
    assert agent.calls == 0
    assert (
        bound.external_dependencies()
        == rebound.external_dependencies()
        == copied.external_dependencies()
        == ()
    )

    bound(input=Empty(), messages=[])
    assert first.state.thread is not None
    first.state.thread.join(timeout=2)
    copied(input=Empty(), messages=[])
    assert first.state.thread is not None
    first.state.thread.join(timeout=2)
    assert shared.state.checks == 2
    assert second.state.checks == 0
