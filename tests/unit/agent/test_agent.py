import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from roboz.models import render_content
from roboz.agent._notifications import (
    INTERRUPT_PROMPT_TO_USER,
    INTERRUPTED_GENERATION_CONTEXT,
)
from roboz.agent.core import Agent, AgentMode
from roboz.exceptions import (
    ExternalCallInterruptedError,
    LLMAuthError,
    LLMCallCancelledError,
    LLMContentFilteredError,
    LLMImageInputError,
    StopAgent,
)
from roboz.llm.endpoints import MockLLMEndpoint, MockProviderError
from roboz.llm.prompts import EMPTY_FIX_PROMPT
from roboz.models import (
    BaseNames,
    Image,
    StrImage,
    Empty,
    Int,
    Invoke,
    Message,
    MessageKind,
    Role,
    Stop,
    Str,
    ToolType,
)
from roboz.models._schema import messages_scrubber
from roboz.models.truncation import ERROR_RETRY, NO_MESSAGE, Severity
from roboz.runtime import EventPipe, PersistenceSink, RuntimeEvent
from roboz.runtime.events import MessageDeltaEvent, RunLifecycleEvent
from roboz.skill.core import Skill
from roboz.tooling.decorators import factory, tool
from roboz.tools import stop, stop_after

call_counts = defaultdict(list)


@tool(default=True)
def default_tool(input: Empty, messages: list[Message]) -> Empty:
    call_counts["default_tool"].append(1)
    return Empty()


@tool
def tool_a(input: Empty, messages: list[Message]) -> Int:
    call_counts["a"].append(1)
    return Int(value=1)


@tool
def tool_b(input: Int, messages: list[Message]) -> Int:
    call_counts["b"].append(1)
    return Int(value=2)


@tool(chained_to=[tool_a, tool_b])
def tool_c(input: Int, messages: list[Message]) -> Int:
    call_counts["c"].append(1)
    return Int(value=input.value)


@tool
def tool_d(input: Int, messages: list[Message]) -> Int | Str:
    return Int(value=input.value)


@tool(chained_to=tool_d, chain_condition=lambda x: int(x.value) > 1)
def tool_e(input: Int, messages: list[Message]) -> Int:
    return Int(value=input.value)


@tool(chained_to=tool_d, chain_condition=lambda x: abs(int(x.value)) > 5)
def tool_f(input: Str, messages: list[Message]) -> Str:
    return Str(value=input.value)


@tool
def tool_g(input: Int, messages: list[Message]) -> Int:
    return Int(value=input.value)


@tool
def noop_entry(input: Empty, messages: list[Message]) -> Str:
    """Simple agent action for default-tool integration (no passive chains)."""
    return Str(value="ok")


@factory(default=True)
def default_emit_integration(
    input: Empty, messages: list[Message], ctx: list[int]
) -> Str:
    """Default-tool stub: alternates truncation severities so the loop can be asserted."""
    box = ctx
    box[0] += 1
    if box[0] % 2 == 1:
        return Str(
            value="ping",
            truncation=NO_MESSAGE,
        )
    return Str(
        value="ping",
        truncation=ERROR_RETRY,
    )


@tool
def skill_tool(input: Str, messages: list[Message]) -> Str:
    return Str(value="default")


skill = Skill(
    name="test_skill",
    description="A test skill",
    instructions="Do something!",
    tools=[tool_a, skill_tool],
)

auto_skill = Skill(
    name="test_auto_skill",
    description="A test skill to be called automatically",
    instructions="Do something automatically!",
    tools=[tool_a, skill_tool],
    auto_load=True,
)


@pytest.fixture
def agent():
    tools = [tool_a, tool_b, tool_c, tool_d, tool_e, tool_f, stop]
    script = [
        dict(action="tool_a", rationale=""),
        dict(action="tool_b", rationale="", value=1),
        dict(action="test_skill", rationale="calling skill"),
        dict(
            action="test_skill",
            rationale="calling skill twice to see if something breaks",
        ),
        dict(action="stop", rationale="", value="Run finished!"),
    ]
    return Agent(
        name="fixture_agent",
        description="Fixture agent description.",
        tools=[*tools, default_tool],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(script),
        custom_prompt_user_tool=tool_g,
        skills=[skill, auto_skill],
        initial_messages=None,
    )


def test_init(agent):
    assert isinstance(agent.pipe, EventPipe)
    assert len(agent.active_tools) + len(agent.passive_tools) == 10
    active_tool_names = [t.name for t in agent.active_tools.values()]
    passive_tool_names = [t.name for t in agent.passive_tools.values()]

    assert "tool_a" in active_tool_names
    assert "tool_b" in active_tool_names
    assert "tool_d" in active_tool_names
    assert "test_skill" in active_tool_names
    assert "skill_tool" not in active_tool_names
    assert "stop" in active_tool_names
    assert "tool_c" in passive_tool_names
    assert "tool_e" in passive_tool_names
    assert "tool_f" in passive_tool_names
    assert agent._prompt_llm_tool is not None
    assert "prompt_llm" == agent._prompt_llm_tool.name
    assert agent._prompt_llm_tool.default


def test_scheduler_rejects_non_default_tool(agent):
    agent.default_tools = [tool_a]

    with pytest.raises(RuntimeError, match="tool_a.*default=False"):
        agent.get_next_tool(None, Empty())


def test_get_next_tool_invoke_valid(agent):
    output = Invoke(action="tool_a", rationale="test")
    next_tool = agent.get_next_tool(tool_a, output)
    assert next_tool.name == "tool_a"


def test_get_next_tool_invoke_invalid(agent):
    output = Invoke(action="non_existent", rationale="test")
    with pytest.raises(RuntimeError, match="does not exist"):
        agent.get_next_tool(tool_a, output)


def test_consolidation(agent):
    output_a = tool_a(input=Empty(), messages=[])
    next_tool = agent.get_next_tool(tool_a, output_a)
    assert next_tool.name == "tool_c"
    result = next_tool(input=output_a, messages=[])
    assert result.value == 1

    output_b = tool_b(input=Int(value=99), messages=[])
    next_tool_2 = agent.get_next_tool(tool_b, output_b)
    assert next_tool_2.name == "tool_c"
    result_2 = next_tool_2(input=output_b, messages=[])
    assert result_2.value == 2


def test_fork_no_match(agent):
    output, _ = agent.invoke()
    assert output.value == "Run finished!"


@tool
def raise_stop_agent(input: Empty, messages: list[Message]) -> Str:
    raise StopAgent


@tool
def raise_llm_cancelled(input: Empty, messages: list[Message]) -> Str:
    raise LLMCallCancelledError("cancelled")


@tool
def raise_interrupted_once(input: Empty, messages: list[Message]) -> Empty:
    if not call_counts["raise_interrupted_once"]:
        call_counts["raise_interrupted_once"].append(1)
        raise ExternalCallInterruptedError("interrupted")
    return Empty()


def test_invoke_stop_agent_finalizes_run_cancelled(
    tmp_path: Path,
) -> None:
    rbz_root = tmp_path / "roboz_data"
    sink = PersistenceSink.for_path(rbz_root)
    agent = Agent(
        name="stop_agent_run",
        event_sinks=(sink,),
        tools=[raise_stop_agent],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="raise_stop_agent", rationale="stop")]
        ),
        initial_messages=None,
    )
    agent.invoke()
    path = sink.conversations_location
    assert path is not None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "cancelled"
    assert data["ended_at"] is not None


def test_invoke_llm_cancelled_error_finalizes_run_cancelled(
    tmp_path: Path,
) -> None:
    rbz_root = tmp_path / "roboz_data"
    sink = PersistenceSink.for_path(rbz_root)
    agent = Agent(
        name="llm_cancelled_run",
        event_sinks=(sink,),
        tools=[raise_llm_cancelled],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="raise_llm_cancelled", rationale="stop")]
        ),
        initial_messages=None,
    )
    agent.invoke()
    path = sink.conversations_location
    assert path is not None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "cancelled"
    assert data["ended_at"] is not None
    started, cancelled = data["runtime_events"][-2:]
    assert cancelled["kind"] == "cancelled"
    assert started["data"]["tool_type"] == cancelled["data"]["tool_type"] == "active"
    assert started["data"]["tool_call_id"] == cancelled["data"]["tool_call_id"]
    assert agent.pipe.running_tool is None
    after = Message(role=Role.USER, content="after cancellation")
    agent.pipe(after)
    assert after.tool_call_id is None


def test_invoke_pipe_cancelled_between_tools_stops_before_next_tool(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    agent: Agent

    @tool(default=True)
    def cancel_after_first(input: Empty, messages: list[Message]) -> Empty:
        calls.append("cancel_after_first")
        agent.pipe.cancel()
        return Empty()

    @tool(default=True)
    def must_not_run(input: Empty, messages: list[Message]) -> Stop:
        calls.append("must_not_run")
        return Stop()

    sink = PersistenceSink.for_path(tmp_path / "roboz_data")
    agent = Agent(
        name="cancel_between_tools",
        mode=AgentMode.DETERMINISTIC,
        tools=[cancel_after_first, must_not_run],
        system_prompt="",
        agent_endpoint=None,
        initial_messages=None,
        event_sinks=(sink,),
    )

    agent.invoke()

    assert calls == ["cancel_after_first"]
    path = sink.conversations_location
    assert path is not None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "cancelled"


def test_invoke_cancelled_during_message_stream_is_not_reported_as_success() -> None:
    events: list[object] = []
    agent: Agent

    def cancel_on_delta(event: object) -> None:
        events.append(event)
        if isinstance(event, MessageDeltaEvent):
            agent.pipe.cancel()

    agent = Agent(
        name="cancel_during_stream",
        tools=[stop],
        system_prompt="Stop immediately.",
        event_sinks=(cancel_on_delta,),
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="done", value="ok")]
        ),
        initial_messages=None,
    )

    agent.invoke()

    lifecycle = [event for event in events if isinstance(event, RunLifecycleEvent)]
    llm_events = [
        event for event in events
        if isinstance(event, RuntimeEvent) and event.category == "llm"
    ]
    assert any(isinstance(event, MessageDeltaEvent) for event in events)
    assert lifecycle[-1].status == "cancelled"
    assert [event.kind for event in llm_events] == ["started", "cancelled"]


def test_invoke_interrupt_prompts_user_and_resumes(bind_user_io) -> None:
    call_counts["raise_interrupted_once"].clear()
    events = []
    io = bind_user_io([Str(value="detour reply")])
    agent = Agent(
        name="interrupt_resume_run",
        event_sinks=[events.append],
        tools=[raise_interrupted_once, stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [
                {"action": "raise_interrupted_once", "rationale": "interrupt now"},
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        ),
        initial_messages=None,
    )

    output, messages = agent.invoke()

    assert output.value == "ok"
    assert call_counts["raise_interrupted_once"] == [1]
    assert io.prompts[-1] == INTERRUPT_PROMPT_TO_USER
    assert io.image_capabilities == [True]

    structured_user_messages: list[tuple[int, Message, dict[str, object]]] = []
    for index, message in enumerate(messages):
        if message.role != Role.USER:
            continue
        try:
            payload = json.loads(message.content)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            structured_user_messages.append((index, message, payload))

    interrupt_markers = [
        (index, payload)
        for index, message, payload in structured_user_messages
        if message.message_kind == MessageKind.INTERRUPTED_GENERATION
    ]
    assert len(interrupt_markers) == 1
    marker_index, marker_payload = interrupt_markers[0]
    assert marker_payload.get(BaseNames.VALUE_FIELD) == INTERRUPTED_GENERATION_CONTEXT

    follow_up_replies = [
        (index, payload)
        for index, message, payload in structured_user_messages
        if message.caller == "prompt_user"
        and payload.get(BaseNames.VALUE_FIELD) == "detour reply"
    ]
    assert len(follow_up_replies) == 1
    assert marker_index < follow_up_replies[0][0]
    interrupted_id = messages[marker_index].tool_call_id
    recovery_id = messages[follow_up_replies[0][0]].tool_call_id
    assert interrupted_id and recovery_id and interrupted_id != recovery_id
    assert [
        event.data["tool_type"] for event in events if isinstance(event, RuntimeEvent)
        and event.category == "tool" and event.kind == "interrupted"
    ] == [ToolType.ACTIVE]


def test_invoke_provider_request_error_prompts_user_and_resumes(
    bind_user_io, tmp_path: Path
) -> None:
    io = bind_user_io([Str(value="retry")])
    sink = PersistenceSink.for_path(tmp_path)
    agent = Agent(
        name="provider_request_retry_run",
        tools=[stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [
                MockProviderError("Invalid API key", status_code=401),
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        ),
        initial_messages=None,
        event_sinks=(sink,),
    )

    output, messages = agent.invoke()

    assert output.value == "ok"
    assert io.prompts == [""]
    assert any("retry" in message.content for message in messages)
    path = sink.conversations_location
    assert path is not None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "completed"
    failure, notice = [
        event
        for event in data["runtime_events"]
        if event["category"] == "llm" and event["kind"] == "failed"
    ]
    assert failure["level"] == "warning"
    assert failure["data"]["error_kind"] == "auth"
    failed_id = failure["data"]["tool_call_id"]
    assert [
        event["data"]["tool_type"] for event in data["runtime_events"]
        if event["category"] == "tool" and event["kind"] == "failed"
    ] == ["default"]
    assert notice["data"]["tool_call_id"] == failed_id
    prompt = next(message for message in messages if message.caller == "prompt_user")
    assert prompt.tool_call_id and prompt.tool_call_id != failed_id
    assert [
        (event["kind"], event["data"]["tool_type"]) for event in data["runtime_events"]
        if event["data"].get("tool_call_id") == prompt.tool_call_id
    ] == [("started", "active"), ("succeeded", "active")]
    assert notice["level"] == "error"
    assert notice["message"] == (
        "The request to mock/mock failed: the provider rejected the API key. "
        "Check the key or choose a model from another provider, "
        "then send a message to continue."
    )


def test_content_filter_refusal_names_the_reason_without_format_repairs(bind_user_io):
    io = bind_user_io([Str(value="retry")])
    events: list = []
    agent = Agent(
        name="content_filter_retry_run",
        tools=[stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [
                LLMContentFilteredError("stopped by the provider's content filter"),
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        ),
        initial_messages=None,
        event_sinks=(events.append,),
    )

    output, messages = agent.invoke()

    assert output.value == "ok"
    assert io.prompts == [""]
    assert [
        event.message
        for event in events
        if isinstance(event, RuntimeEvent) and event.level == "error"
    ] == [
        "The request to mock/mock failed: the provider's content filter stopped it. "
        "Rephrase the request or choose another model, "
        "then send a message to continue."
    ]
    assert not any(message.role == Role.ERROR for message in messages)


def test_format_repair_message_stays_in_the_conversation():
    events = []
    agent = Agent(
        event_sinks=(events.append,),
        name="format_repair_run",
        tools=[stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            ["", {"action": "stop", "rationale": "done", "value": "ok"}]
        ),
        initial_messages=None,
    )

    output, messages = agent.invoke()

    assert output.value == "ok"
    repair_contents = [
        message.content for message in messages if message.role == Role.ERROR
    ]
    assert repair_contents == [EMPTY_FIX_PROMPT]
    _, repair, action, result = messages
    assert repair.tool_call_id == action.tool_call_id != result.tool_call_id
    llm = [
        event.data for event in events
        if isinstance(event, RuntimeEvent) and event.category == "llm"
    ]
    assert {data["tool_call_id"] for data in llm} == {action.tool_call_id}
    assert len({data["call_id"] for data in llm}) == 2
    assert all(data["call_id"] != action.tool_call_id for data in llm)
    assert "tool_call_id" not in Message.model_json_schema()["properties"]
    assert action.tool_call_id not in json.dumps(messages_scrubber(messages))


@pytest.mark.parametrize("mode", [AgentMode.STEERABLE, AgentMode.AUTONOMOUS])
def test_malformed_image_input_follows_existing_request_recovery(bind_user_io, mode):
    io = bind_user_io([Str(value="retry")])
    agent = Agent(
        name="image_request_recovery", mode=mode,
        system_prompt="Complete the task.", tools=[stop],
        agent_endpoint=MockLLMEndpoint([
            LLMImageInputError("Image inputs require a user message"),
            {"action": "stop", "rationale": "done", "value": "ok"},
        ]),
    )

    if mode is AgentMode.AUTONOMOUS:
        with pytest.raises(LLMImageInputError):
            agent.invoke()
        assert io.prompts == []
    else:
        output, _ = agent.invoke()
        assert output.value == "ok"
        assert io.prompts == [""]


def test_terminal_prompt_names_the_cause_of_a_failed_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin.readline", lambda: "retry\n")
    agent = Agent(
        name="terminal_refusal_run",
        tools=[stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [
                MockProviderError("Payment required", status_code=402),
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        ),
        initial_messages=None,
        event_sinks=(),
    )

    output, _ = agent.invoke()

    assert output.value == "ok"
    assert (
        "The request to mock/mock failed: the provider account does not have "
        "enough credit for it. Add credit or choose a model from another "
        "provider, then send a message to continue."
    ) in " ".join(capsys.readouterr().out.split())


NOTICE_WITHOUT_A_KNOWN_CAUSE = (
    "failed: the provider could not complete it. "
    "Choose another model, then send a message to continue."
)


def test_invoke_provider_5xx_prompts_user_and_resumes(bind_user_io) -> None:
    io = bind_user_io([Str(value="retry")])
    events: list = []
    agent = Agent(
        name="provider_5xx_retry_run",
        tools=[stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [
                MockProviderError("Provider unavailable", status_code=500),
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        ),
        initial_messages=None,
        event_sinks=(events.append,),
    )

    output, _ = agent.invoke()

    assert output.value == "ok"
    assert io.prompts == [""]
    assert f"The request to mock/mock {NOTICE_WITHOUT_A_KNOWN_CAUSE}" in [
        event.message for event in events if isinstance(event, RuntimeEvent)
    ]


def test_invoke_exhausted_format_repairs_prompt_user_and_resume(bind_user_io) -> None:
    io = bind_user_io([Str(value="retry")])
    events: list = []
    agent = Agent(
        name="format_failure_retry_run",
        tools=[stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [""] * 5 + [{"action": "stop", "rationale": "done", "value": "ok"}]
        ),
        initial_messages=None,
        event_sinks=(events.append,),
    )

    output, _ = agent.invoke()

    assert output.value == "ok"
    assert io.prompts == [""]
    assert f"The request {NOTICE_WITHOUT_A_KNOWN_CAUSE}" in [
        event.message for event in events if isinstance(event, RuntimeEvent)
    ]


def test_autonomous_agent_completes_without_user_input() -> None:
    autonomous = Agent(
        name="autonomous_run",
        mode=AgentMode.AUTONOMOUS,
        tools=[stop],
        system_prompt="Complete the task without user input.",
        agent_endpoint=MockLLMEndpoint(
            [{"action": "stop", "rationale": "done", "value": "ok"}]
        ),
    )

    output, _ = autonomous.invoke()

    assert output.value == "ok"
    assert autonomous.prompt_user_tool is None
    assert "prompt_user" not in autonomous.full_system_prompt


def test_autonomous_provider_request_failure_propagates() -> None:
    autonomous = Agent(
        name="autonomous_provider_failure",
        mode=AgentMode.AUTONOMOUS,
        tools=[stop],
        system_prompt="Complete the task without user input.",
        agent_endpoint=MockLLMEndpoint(
            [MockProviderError("Invalid API key", status_code=401)]
        ),
    )

    with pytest.raises(LLMAuthError):
        autonomous.invoke()


def test_autonomous_interruption_propagates() -> None:
    @tool
    def interrupt(input: Empty, messages: list[Message]) -> Empty:
        raise ExternalCallInterruptedError("interrupted")

    autonomous = Agent(
        name="autonomous_interruption",
        mode=AgentMode.AUTONOMOUS,
        tools=[interrupt],
        system_prompt="Complete the task without user input.",
        agent_endpoint=MockLLMEndpoint(
            [{"action": "interrupt", "rationale": "run"}]
        ),
    )

    with pytest.raises(ExternalCallInterruptedError, match="interrupted"):
        autonomous.invoke()


def test_agent_without_persistence_sink_does_not_persist(tmp_path: Path) -> None:
    script = [dict(action="stop", rationale="", value="done")]

    agent_1 = Agent(
        name="warn_agent_1",
        tools=[stop],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(script),
        initial_messages=None,
    )
    agent_2 = Agent(
        name="warn_agent_2",
        tools=[stop],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(script),
        initial_messages=None,
    )
    agent_1.invoke()
    agent_2.invoke()

    assert not any(tmp_path.rglob("*.json"))


def test_agent_emits_tool_events_to_configured_sinks() -> None:
    events: list[object] = []
    agent = Agent(
        name="injected_pipe_agent",
        tools=[stop],
        system_prompt="system",
        agent_endpoint=MockLLMEndpoint(
            [{"action": "stop", "rationale": "done", "value": "ok"}]
        ),
        initial_messages=None,
        event_sinks=(events.append,),
    )

    output, _ = agent.invoke()

    assert output.value == "ok"
    tool_events = [
        event
        for event in events
        if isinstance(event, RuntimeEvent) and event.category == "tool"
    ]
    assert [event.kind for event in tool_events] == [
        "started",
        "succeeded",
        "started",
        "succeeded",
    ]
    assert all(event.agent_name == "injected_pipe_agent" for event in tool_events)
    assert all(
        event.data is None
        or not {"output_preview", "error_preview"}.intersection(event.data)
        for event in tool_events
    )
    sequences = [event.sequence for event in events if hasattr(event, "sequence")]
    assert sequences == sorted(sequences)


def test_stop_after_single_cleanup_runs_before_stop():
    calls: list[str] = []

    @tool
    def cleanup(input: Str, messages: list[Message]) -> Str:
        calls.append("cleanup")
        return Str(value="cleanup-overrode-value")

    agent = Agent(
        name="stop_after_single_cleanup",
        tools=[stop_after(cleanup)],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="done")]
        ),
        initial_messages=None,
    )

    out, messages = agent.invoke()
    assert out.value == "done"
    assert calls == ["cleanup"]

    cleanup_events = []
    for m in messages:
        if m.role != Role.USER:
            continue
        try:
            payload = json.loads(render_content(m))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("caller") == "cleanup":
            cleanup_events.append(payload)
    assert len(cleanup_events) == 1


def test_stop_after_cleanup_list_runs_in_order():
    calls: list[str] = []

    @tool
    def cleanup_one(input: Str, messages: list[Message]) -> Str:
        calls.append("cleanup_one")
        return Str(value=input.value)

    @tool
    def cleanup_two(input: Str, messages: list[Message]) -> Str:
        calls.append("cleanup_two")
        return Str(value=input.value)

    agent = Agent(
        name="stop_after_cleanup_list",
        tools=[stop_after([cleanup_one, cleanup_two])],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="done")]
        ),
        initial_messages=None,
    )

    out, _ = agent.invoke()
    assert out.value == "done"
    assert calls == ["cleanup_one", "cleanup_two"]


def test_stop_after_custom_final_stop_tool_handles_empty_cleanup_output():
    @tool
    def cleanup_empty(input: Str, messages: list[Message]) -> Empty:
        return Empty()

    @tool
    def final_stop_from_empty(input: Empty, messages: list[Message]) -> Stop:
        return Stop(value="custom-final-stop")

    agent = Agent(
        name="stop_after_empty_cleanup",
        tools=[stop_after(cleanup_empty, final_stop_tool=final_stop_from_empty)],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="preserved")]
        ),
        initial_messages=None,
    )

    out, _ = agent.invoke()
    assert out.value == "custom-final-stop"


def test_stop_after_cleanup_not_run_on_abrupt_cancellation():
    calls: list[str] = []

    @tool
    def abort(input: Empty, messages: list[Message]) -> Str:
        raise StopAgent

    @tool
    def cleanup(input: Str, messages: list[Message]) -> Str:
        calls.append("cleanup")
        return Str(value=input.value)

    agent = Agent(
        name="stop_after_cancelled",
        tools=[abort, stop_after(cleanup)],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint([dict(action="abort", rationale="cancel")]),
        initial_messages=None,
    )

    out, _ = agent.invoke()
    assert out.value is None
    assert calls == []


def test_fork_match_single(agent):
    output = Int(value=2)
    next_tool = agent.get_next_tool(tool_d, output)

    assert next_tool.name == "tool_e"
    output = Int(value=-10)
    next_tool = agent.get_next_tool(tool_d, output)
    assert next_tool.name == "tool_f"


def test_fork_match_multiple_error(agent):
    output = Int(value=15)
    with pytest.raises(RuntimeError):
        agent.get_next_tool(tool_d, output)


def test_calling(agent):
    [count.clear() for count in call_counts.values()]
    output, messages = agent.invoke()
    assert sum(call_counts["a"]) == 1
    assert sum(call_counts["b"]) == 1
    assert sum(call_counts["c"]) == 2
    assert sum(call_counts["default_tool"]) == 5

    assert "skill_tool" in [t.name for t in agent.active_tools.values()]
    assert messages[-2].role == Role.ASSISTANT
    assert messages[-1].role == Role.USER
    assert json.loads(messages[-1].content)["value"] == "Run finished!"


@pytest.mark.parametrize("empty_prompt", ["", "   ", "\n\t"])
def test_agentic_agent_requires_non_empty_system_prompt(empty_prompt):
    with pytest.raises(ValueError, match="empty system prompt"):
        Agent(
            name="empty_prompt_llm",
            tools=[stop],
            system_prompt=empty_prompt,
            agent_endpoint=MockLLMEndpoint(
                [dict(action="stop", rationale="", value="unused")]
            ),
            initial_messages=None,
        )


def test_disabled_automatic_tool_prompt_uses_only_configured_system_prompt():
    system_prompt = "Use only these configured instructions."
    agent = Agent(
        name="manual_tool_prompt_llm",
        tools=[stop],
        system_prompt=system_prompt,
        automatic_tool_prompt=False,
        agent_endpoint=MockLLMEndpoint(
            [{"action": "stop", "rationale": "done", "value": "ok"}]
        ),
        initial_messages=None,
    )

    _, messages = agent.invoke()

    system_messages = [message for message in messages if message.role == Role.SYSTEM]
    assert [message.content for message in system_messages] == [system_prompt]
    assert agent.full_system_prompt == system_prompt


def test_deterministic_agent_allows_empty_system_prompt():
    @tool(default=True)
    def default_stop(input: Empty, messages: list[Message]) -> Stop:
        return Stop(value="done")

    agent = Agent(
        name="deterministic_empty_prompt",
        mode=AgentMode.DETERMINISTIC,
        tools=[stop, default_stop],
        system_prompt="",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="unused")]
        ),
        initial_messages=None,
    )
    out, _ = agent.invoke()
    assert out.value == "done"
    assert agent._prompt_llm_tool is None


def test_duplicate_tool_name_validation():
    @tool
    def duplicate_name_tool(input: Empty, messages: list[Message]) -> Str:
        return Str(value="tool")

    @tool
    def skill_tool(input: Str, messages: list[Message]) -> Str:
        return Str(value="skill")

    skill = Skill(
        name="duplicate_name_tool",
        description="A skill with duplicate name",
        instructions="Do something!",
        tools=[skill_tool],
    )

    with pytest.raises(ValueError, match="Duplicate tool name"):
        Agent(
            name="dup_test",
            tools=[duplicate_name_tool],
            skills=[skill],
            system_prompt="prompt",
            agent_endpoint=MockLLMEndpoint(
                [dict(action="stop", rationale="", value="unused")]
            ),
            initial_messages=None,
        )


def test_duplicate_tool_name_validation_two_tools():
    @tool
    def duplicate_name_tool(input: Empty, messages: list[Message]) -> Str:
        return Str(value="tool")

    @tool
    def duplicate_name_tool_2(input: Empty, messages: list[Message]) -> Str:
        return Str(value="tool2")

    duplicate_name_tool_2.name = "duplicate_name_tool"

    with pytest.raises(ValueError, match="Duplicate tool name"):
        Agent(
            name="dup_test_two",
            tools=[duplicate_name_tool, duplicate_name_tool_2],
            system_prompt="prompt",
            agent_endpoint=MockLLMEndpoint(
                [dict(action="stop", rationale="", value="unused")]
            ),
            initial_messages=None,
        )


def test_skill_rejects_activating_tool_with_same_name():
    @tool
    def duplicate_skill_name(input: Empty, messages: list[Message]) -> Str:
        return Str(value="tool")

    skill = Skill(
        name="duplicate_skill_name",
        description="A skill with a same-named tool",
        instructions="Do something!",
        tools=[duplicate_skill_name],
    )
    responses: list[dict[str, Any] | Exception] = [
        dict(action="duplicate_skill_name", rationale="load skill")
    ]
    agent = Agent(
        name="duplicate_skill_tool_test",
        tools=[stop],
        skills=[skill],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(responses),
        initial_messages=None,
    )

    with pytest.raises(ValueError, match="Duplicate tool name"):
        agent.invoke()


def test_duplicate_name_ok_if_passive():
    @tool
    def active_tool(input: Empty, messages: list[Message]) -> Str:
        return Str(value="active")

    @tool(chained_to=active_tool, chain_condition=lambda x: True)
    def passive_tool(input: Str, messages: list[Message]) -> Str:
        return Str(value="passive")

    passive_tool.name = "active_tool"

    Agent(
        name="passive_dup_ok",
        tools=[active_tool, passive_tool],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="unused")]
        ),
        initial_messages=None,
    )


def test_copy_agent(agent):
    agent_copy = agent.copy()

    assert isinstance(agent_copy, Agent)
    assert agent_copy is not agent
    assert len(agent_copy.active_tools) == len(agent.active_tools)
    assert len(agent_copy.passive_tools) == len(agent.passive_tools)
    assert len(agent_copy._skills) == len(agent.skills)
    assert "test_skill" in agent_copy._skills
    assert agent_copy.system_prompt == agent.system_prompt
    assert agent_copy.description == agent.description
    orig_tool_names = {t.name for t in agent.active_tools.values()}
    copy_tool_names = {t.name for t in agent_copy.active_tools.values()}
    assert orig_tool_names == copy_tool_names
    auto_loaded_names = {s.name for s in agent.skills if s.auto_load}
    for name in orig_tool_names:
        if name not in auto_loaded_names:
            assert name in agent_copy.full_system_prompt
    assert agent_copy._prompt_llm_tool is not None
    assert agent._prompt_llm_tool is not None
    assert agent_copy._prompt_llm_tool.name == agent._prompt_llm_tool.name
    assert agent_copy.pipe is agent.pipe


def test_copy_agent_uses_supplied_event_pipe(agent):
    pipe = EventPipe()

    agent_copy = agent.copy(event_pipe=pipe)

    assert agent_copy.pipe is pipe


def test_copy_agent_overrides_system_prompt(agent):
    agent_copy = agent.copy(system_prompt="replaced")
    assert agent_copy.system_prompt == "replaced"
    assert agent.system_prompt != "replaced"
    assert "replaced" in agent_copy.full_system_prompt


def test_copy_agent_overrides_name(agent):
    agent_copy = agent.copy(name="renamed_agent")
    assert agent_copy.name == "renamed_agent"
    assert agent.name == "fixture_agent"


def test_copy_agent_overrides_description(agent):
    agent_copy = agent.copy(description="Updated copy description.")
    assert agent_copy.description == "Updated copy description."
    assert agent.description == "Fixture agent description."


def test_copy_agent_overrides_custom_prompt_user_tool_and_mode(agent):
    copied_g = tool_g.copy(name="tool_g_copy")
    agent_copy = agent.copy(
        custom_prompt_user_tool=copied_g, mode=AgentMode.DETERMINISTIC
    )
    assert agent_copy.prompt_user_tool.name == "tool_g_copy"
    assert agent_copy.mode is AgentMode.DETERMINISTIC
    assert agent.mode is AgentMode.STEERABLE
    assert agent.prompt_user_tool.name == "tool_g"


def test_copy_into_autonomous_mode_discards_prompt_user_tool(agent):
    agent_copy = agent.copy(mode=AgentMode.AUTONOMOUS)

    assert agent_copy.mode is AgentMode.AUTONOMOUS
    assert agent_copy.prompt_user_tool is None
    assert "prompt_user" not in agent_copy.active_tools


def test_autonomous_mode_rejects_custom_prompt_user_tool():
    with pytest.raises(ValueError, match="custom_prompt_user_tool"):
        Agent(
            name="invalid_autonomous",
            mode=AgentMode.AUTONOMOUS,
            tools=[stop],
            system_prompt="Complete the task.",
            custom_prompt_user_tool=tool_g,
            agent_endpoint=MockLLMEndpoint([]),
        )


def test_default_tools_run_in_order():
    calls: list[str] = []

    @tool
    def entry(input: Str, messages: list[Message]) -> Str:
        calls.append("entry")
        return Str(value="x")

    @tool(default=True)
    def d1(input: Empty, messages: list[Message]) -> Str:
        calls.append("d1")
        return Str(value="1")

    @tool(default=True)
    def d2(input: Str, messages: list[Message]) -> Str:
        calls.append("d2")
        return Str(value=input.value + "2")

    scripted = [
        dict(action="entry", rationale="", value="entry"),
        dict(action="stop", rationale="", value="ok"),
    ]
    a = Agent(
        name="default_tools_order",
        tools=[entry, stop, d1, d2],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(scripted),
        initial_messages=None,
    )

    out, _ = a.invoke()
    assert out.value == "ok"
    assert calls == ["d1", "d2", "entry", "d1", "d2"]


def test_consecutive_defaults_pass_their_outputs_in_order():
    calls: list[str] = []

    @tool(default=True)
    def first(input: Empty, messages: list[Message]) -> Str:
        calls.append("first")
        return Str(value="first output")

    @tool(default=True)
    def after_first(input: Str, messages: list[Message]) -> Empty:
        calls.append("after_first")
        return Empty()

    @tool(default=True)
    def second(input: Empty, messages: list[Message]) -> Int:
        calls.append("second")
        return Int(value=2)

    @tool(default=True)
    def after_second(input: Int, messages: list[Message]) -> Stop:
        calls.append("after_second")
        return Stop(value="done")

    agent = Agent(
        name="consecutive_defaults",
        mode=AgentMode.DETERMINISTIC,
        tools=[first, after_first, second, after_second],
        agent_endpoint=None,
    )

    assert first.id not in agent.active_tools | agent.passive_tools
    assert second.id not in agent.active_tools | agent.passive_tools
    assert not agent.passive_tools

    result, _ = agent.invoke()

    assert result.value == "done"
    assert calls == ["first", "after_first", "second", "after_second"]


def test_chain_checks_each_parent_using_the_bound_factory_default():
    @tool(chained_to=[noop_entry, default_emit_integration])
    def bypass(input: Str, messages: list[Message]) -> Invoke:
        return Invoke(action="stop", rationale="skip the model")

    def build(parent):
        return Agent(
            name="multiple_parents", tools=[noop_entry, parent, bypass, stop],
            system_prompt="Test defaults.", agent_endpoint=MockLLMEndpoint([]),
        )

    with pytest.raises(ValueError, match="bypass.*default tool 'default_emit_integration'"):
        build(default_emit_integration([0]))
    agent = build(default_emit_integration([0], default=False))
    assert bypass.id in agent.passive_tools


def test_default_tool_cannot_be_chained_downstream():
    @tool
    def root(input: Empty, messages: list[Message]) -> Empty:
        return Empty()

    @tool(chained_to=root)
    def downstream_default(input: Empty, messages: list[Message]) -> Stop:
        return Stop(value="done")

    downstream_default.default = True

    with pytest.raises(
        ValueError,
        match="Default tool 'downstream_default' cannot declare chained_to",
    ):
        Agent(
            name="downstream_default",
            mode=AgentMode.DETERMINISTIC,
            tools=[root, downstream_default],
            agent_endpoint=None,
        )


def test_deterministic_default_cycles_do_not_duplicate_the_first_tool():
    calls: list[str] = []
    cycles = 0

    @tool(default=True)
    def first(input: Empty, messages: list[Message]) -> Str:
        del input, messages
        calls.append("first")
        return Str(value="first")

    @tool(default=True)
    def second(input: Str, messages: list[Message]) -> Str | Stop:
        nonlocal cycles
        del input, messages
        calls.append("second")
        cycles += 1
        if cycles == 2:
            return Stop(value="done")
        return Str(value="again")

    agent = Agent(
        name="deterministic_default_cycles",
        mode=AgentMode.DETERMINISTIC,
        automatic_tool_prompt=False,
        system_prompt="",
        tools=[first, second],
        agent_endpoint=None,
        initial_messages=None,
    )

    result, _ = agent.invoke()

    assert result.value == "done"
    assert calls == ["first", "second", "first", "second"]


def test_default_tool_integration_mixed_truncation():
    """Default tool runs several times in the real Agent loop and may emit mixed severities."""
    scripted = [
        dict(action="noop_entry", rationale=""),
        dict(action="noop_entry", rationale=""),
        dict(action="stop", rationale="", value="done"),
    ]
    endpoint = MockLLMEndpoint(scripted)
    emitter = default_emit_integration([0])
    agent = Agent(
        name="mixed_truncation",
        tools=[noop_entry, stop, emitter],
        system_prompt="test",
        agent_endpoint=endpoint,
        initial_messages=None,
    )
    _, messages = agent.invoke()

    def _severity(m: Message):
        if isinstance(m.truncation, list):
            return m.truncation[0].severity
        return m.truncation.severity

    emitter_msgs: list[Message] = []
    for m in messages:
        if m.role != Role.USER:
            continue
        try:
            data = json.loads(render_content(m))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("caller") == "default_emit_integration":
            emitter_msgs.append(m)

    assert len(emitter_msgs) >= 2
    severities = [_severity(m) for m in emitter_msgs]
    assert Severity.REMOVE in severities
    assert any(s != Severity.REMOVE for s in severities)


def test_auto_loaded_skills_excluded_from_system_prompt(agent):
    """Auto-loaded skills must not appear as available tools in the system prompt,
    since they are loaded automatically—reduces redundant context."""
    assert "test_auto_skill" not in agent.full_system_prompt
    assert "test_skill" in agent.full_system_prompt


def test_auto_load_skills_emit_structured_kinds(agent):
    events = []
    agent.pipe.add_sink(events.append)
    _, messages = agent.invoke()
    starts = [
        event.data for event in events if isinstance(event, RuntimeEvent)
        and event.category == "tool" and event.kind == "started"
    ]
    ids = [data["tool_call_id"] for data in starts]
    assert len(set(ids)) == len(ids)
    assert starts[0]["tool"] == "test_auto_skill"
    assert starts[0]["tool_type"] == ToolType.ACTIVE
    assert {data["tool_type"] for data in starts if data["tool"] == "default_tool"} == {
        ToolType.DEFAULT
    }
    assert "tool_type" not in json.dumps(messages_scrubber(messages))
    assert [m.tool_call_id for m in messages] == [None, None, *ids]
    user_payloads: list[tuple[Message, dict]] = []
    for message in messages:
        if message.role != Role.USER:
            continue
        try:
            payload = json.loads(message.content)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            user_payloads.append((message, payload))

    banners = [
        payload
        for message, payload in user_payloads
        if message.message_kind == MessageKind.AUTO_LOAD_BANNER
    ]
    assert len(banners) == 1
    assert BaseNames.CALLER_FIELD not in banners[0]

    auto_skill_messages = [
        payload
        for message, payload in user_payloads
        if message.message_kind == MessageKind.AUTO_LOADED_SKILL
    ]
    assert len(auto_skill_messages) == 1
    assert BaseNames.KIND_FIELD not in banners[0]
    assert BaseNames.KIND_FIELD not in auto_skill_messages[0]
    auto_skill_value = auto_skill_messages[0][BaseNames.VALUE_FIELD]
    assert "## Available Tools" in auto_skill_value
    assert "skill_tool" in auto_skill_value
    assert "input Pydantic model" in auto_skill_value
    assert "action" in auto_skill_value
    assert "rationale" in auto_skill_value


def test_get_stored_message_wraps_markdown_as_startup_context(tmp_path: Path):
    markdown = "# Snapshot\n\nRemember this context."
    md_file = tmp_path / "snapshot.md"
    md_file.write_text(markdown)

    message = Agent._get_stored_message(md_file)
    assert message is not None
    assert message.role == Role.USER
    assert message.message_kind == MessageKind.STARTUP_CONTEXT
    assert message.caller == "startup_context"
    payload = json.loads(message.content)
    assert payload[BaseNames.VALUE_FIELD] == markdown


def test_get_stored_message_uses_latest_markdown_in_folder(tmp_path: Path):
    (tmp_path / "20260101.md").write_text("# Old")
    latest_content = "# New\n\nNewest context."
    (tmp_path / "20260102.md").write_text(latest_content)

    message = Agent._get_stored_message(tmp_path)
    assert message is not None
    assert message.message_kind == MessageKind.STARTUP_CONTEXT
    assert message.caller == "startup_context"
    payload = json.loads(message.content)
    assert payload[BaseNames.VALUE_FIELD] == latest_content


def test_initial_messages_are_startup_context_tool_results(tmp_path: Path):
    stored = "# Memory\n\nRemember this."
    md_file = tmp_path / "memory.md"
    md_file.write_text(stored)
    given = "## Project context\nProject: one"
    agent = Agent(
        name="startup_context_agent",
        tools=[stop],
        system_prompt="test",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="done")]
        ),
        initial_messages=[md_file, given],
    )

    _, messages = agent.invoke()

    startup = [m for m in messages if m.message_kind == MessageKind.STARTUP_CONTEXT]
    assert [json.loads(m.content) for m in startup] == [
        {BaseNames.VALUE_FIELD: stored},
        {BaseNames.VALUE_FIELD: given},
    ]
    assert [json.loads(render_content(m)) for m in startup] == [
        {BaseNames.CALLER_FIELD: "startup_context", BaseNames.VALUE_FIELD: stored},
        {BaseNames.CALLER_FIELD: "startup_context", BaseNames.VALUE_FIELD: given},
    ]
    assert "startup_context" not in {t.name for t in agent.active_tools.values()}


def test_skill_depends_on_allows_load_after_prerequisite():
    """Loading a skill with depends_on succeeds when the dependency was loaded first."""
    base = Skill(
        name="dep_base_skill",
        description="base",
        instructions="base instructions",
        tools=[tool_a],
    )
    child = Skill(
        name="dep_child_skill",
        description="child",
        instructions="child instructions",
        tools=[tool_b],
        depends_on=base,
    )
    script = [
        dict(action="dep_base_skill", rationale="load base first"),
        dict(action="dep_child_skill", rationale="then child"),
        dict(action="stop", rationale="", value="done"),
    ]
    agent = Agent(
        name="skill_dep_ok",
        tools=[tool_a, tool_b, stop],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(script),
        skills=[base, child],
        initial_messages=None,
    )
    out, _ = agent.invoke()
    assert out.value == "done"


def test_skill_depends_on_rejects_missing_prerequisite():
    """Loading a skill with depends_on raises if the dependency has not been loaded yet."""
    base = Skill(
        name="dep_base_skill",
        description="base",
        instructions="base instructions",
        tools=[tool_a],
    )
    child = Skill(
        name="dep_child_skill",
        description="child",
        instructions="child instructions",
        tools=[tool_b],
        depends_on=base,
    )
    script = [dict(action="dep_child_skill", rationale="skip base")]
    agent = Agent(
        name="skill_dep_bad",
        tools=[tool_a, tool_b, stop],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(script),
        skills=[base, child],
        initial_messages=None,
    )
    with pytest.raises(RuntimeError, match="has not been loaded"):
        agent.invoke()


def test_auto_loaded_skill_dependency_order():
    """Auto-loaded skills must respect dependency order."""
    base = Skill(
        name="dep_auto_base_skill",
        description="base",
        instructions="base instructions",
        tools=[tool_a],
        auto_load=True,
    )
    child = Skill(
        name="dep_auto_child_skill",
        description="child",
        instructions="child instructions",
        tools=[tool_b],
        depends_on=base,
        auto_load=True,
    )

    ok_agent = Agent(
        name="auto_dep_ok",
        tools=[tool_a, tool_b, stop],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="done")]
        ),
        skills=[base, child],
        initial_messages=None,
    )
    out, _ = ok_agent.invoke()
    assert out.value == "done"

    bad_agent = Agent(
        name="auto_dep_bad",
        tools=[tool_a, tool_b, stop],
        system_prompt="prompt",
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="done")]
        ),
        skills=[child, base],
        initial_messages=None,
    )
    with pytest.raises(RuntimeError, match="has not been loaded"):
        bad_agent.invoke()


def test_agent_info(tmp_path):
    default_tool2 = default_tool.copy(name="other_default")
    tools = [tool_a, tool_b, tool_c, stop, default_tool, default_tool2]
    skills = [skill]
    agent = Agent(
        name="test_agent_info",
        tools=tools,
        system_prompt="system_prompt for a testing agent",
        skills=[*skills, auto_skill],
        agent_endpoint=MockLLMEndpoint(
            [dict(action="stop", rationale="", value="unused")]
        ),
        initial_messages=None,
    )
    agent.initial_messages = ["This is a test initial User message!"]
    agent.show_agent_info()
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_nested_agent_has_independent_tool_invocations():
    events = []
    child = Agent(
        event_sinks=[events.append],
        name="child",
        tools=[stop],
        system_prompt="child prompt",
        agent_endpoint=MockLLMEndpoint([dict(action="stop", rationale="", value="ok")]),
    )
    child_messages = []

    @tool(default=True)
    def delegate(input: Empty, messages: list[Message]) -> Stop:
        output, history = child.invoke()
        child_messages.extend(history)
        return output

    parent = Agent(
        name="parent", agent_endpoint=None, mode=AgentMode.DETERMINISTIC,
        tools=[delegate],
    )
    _, [result] = parent.invoke()
    assert events[0].agent_type == events[-1].agent_type == "nested"
    assert events[0].agent_family == "child"
    system, action, reply = child_messages
    assert system.tool_call_id is None
    ids = {action.tool_call_id, reply.tool_call_id, result.tool_call_id}
    assert None not in ids and len(ids) == 3


def test_prompt_outcome_is_observable_but_excluded_from_model_context(tmp_path, bind_user_io):
    same = "The user did not respond"
    image = Image(url="data:image/png;base64,QQ==")
    bind_user_io([None, Str(value=same), StrImage(value="photo", images=[image])])
    ask = dict(action="prompt_user", rationale="ask", value="hello", timeout_seconds=1)
    agent = Agent(
        name="root", tools=[stop], system_prompt="Ask three times",
        agent_endpoint=MockLLMEndpoint([ask, ask, ask, dict(action="stop", rationale="end", value="ok")]),
        event_sinks=[PersistenceSink(tmp_path)],
    )
    agent.invoke()
    log, = tmp_path.rglob("*.json")
    run = json.loads(log.read_bytes())
    outcomes = {
        e["data"]["tool_call_id"]: e["data"]["input_outcome"]
        for e in run["runtime_events"] if "input_outcome" in e["data"]
    }
    prompts = [m for m in run["messages"] if m["caller"] == "prompt_user"]
    assert [outcomes[m["tool_call_id"]] for m in prompts] == ["timed_out", "replied", "replied"]
    assert prompts[0]["content"] == prompts[1]["content"]
    assert prompts[2]["image_names"]
    assert "input_outcome" not in json.dumps(run["messages"])
    assert "input_outcome" not in agent.full_system_prompt
    assert "tool_telemetry" not in agent.full_system_prompt
    assert "tool_telemetry" not in Str.model_json_schema()["properties"]
