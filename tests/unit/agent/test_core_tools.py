import json
import logging

import pytest
from pydantic import ValidationError

from roboz.models import render_content
from roboz.agent._identifiers import (
    PROMPT_LLM_TOOL_NAME,
    READ_SHARED_NOTES_TOOL_NAME,
    RUN_BACKGROUND_AGENT_TOOL_NAME,
    RUN_NESTED_AGENT_TOOL_NAME,
    SHARE_NOTE_TOOL_NAME,
)
from roboz.agent.background_agent import run_background_agent
from roboz.agent.core import Agent
from roboz.agent.prompt_llm_tool import prompt_llm
from roboz.agent.nested_agent import run_nested_agent
from roboz.agent.subagents import read_shared_notes, share_note
from roboz.llm.endpoints import MockLLMEndpoint
from roboz.models import Empty, Message, Role, Stop, Str
from roboz.models.truncation import NO_MESSAGE
from roboz.runtime import io as utils
from roboz.tooling.decorators import tool
from roboz.tools import (
    PromptUser,
    message_user,
    prompt_user,
    prompt_user_at_start,
    stop,
)
from roboz.tools._identifiers import (
    MESSAGE_USER_TOOL_NAME,
    PROMPT_USER_AT_START_TOOL_NAME,
    PROMPT_USER_TOOL_NAME,
    STOP_TOOL_NAME,
)


def test_prompt_user_at_start_skips_if_assistant_present():
    tool = prompt_user_at_start("m")
    result = tool(
        input=Str(value="prompt text"),
        messages=[Message(role=Role.ASSISTANT, content="{}")],
    )
    assert result.value == ""
    assert result.truncation == NO_MESSAGE
    assert result.tool_telemetry.input_outcome is None


def test_prompt_user_at_start_returns_interaction_reply(bind_user_io):
    tool = prompt_user_at_start("m")
    io = bind_user_io([Str(value="from user")])
    out = tool(input=Str(value="question"), messages=[])
    assert out.value == "from user"
    assert out.tool_telemetry.input_outcome == "replied"
    assert io.prompts == ["m"]


@pytest.mark.parametrize(
    "tool_obj, identifier",
    [
        (prompt_llm, PROMPT_LLM_TOOL_NAME),
        (prompt_user, PROMPT_USER_TOOL_NAME),
        (message_user, MESSAGE_USER_TOOL_NAME),
        (prompt_user_at_start, PROMPT_USER_AT_START_TOOL_NAME),
        (stop, STOP_TOOL_NAME),
        (run_background_agent, RUN_BACKGROUND_AGENT_TOOL_NAME),
        (run_nested_agent, RUN_NESTED_AGENT_TOOL_NAME),
        (share_note, SHARE_NOTE_TOOL_NAME),
        (read_shared_notes, READ_SHARED_NOTES_TOOL_NAME),
    ],
)
def test_tool_name_matches_identifier(tool_obj, identifier):
    """Each centralized identifier must match the real tool/factory name."""
    assert tool_obj.name == identifier


def test_prompt_llm_does_not_emit_redundant_calling_llm_log(caplog):
    caplog.set_level(logging.INFO, logger="roboz.agent.prompt_llm_tool")
    agent = Agent(
        name="logger_agent",
        tools=[stop],
        system_prompt="Stop immediately.",
        agent_endpoint=MockLLMEndpoint(
            [{"action": "stop", "rationale": "done", "value": "ok"}]
        ),
    )

    agent.invoke()

    assert not any(
        record.name == "roboz.agent.prompt_llm_tool" for record in caplog.records
    )


def test_prompt_user_returns_reply(bind_user_io):
    tool = prompt_user("continuing")
    io = bind_user_io([Str(value="hi")])
    out = tool(input=PromptUser(value="q?"), messages=[])
    assert out.value == "hi"
    assert io.prompts == ["q?"]
    assert io.timeouts == [None]


@pytest.mark.parametrize("code", [n for n in range(32) if n not in (9, 10, 13)])
def test_prompt_user_rejects_unexpected_controls(code):
    with pytest.raises(ValidationError, match="control character"):
        PromptUser(value=f"before{chr(code)}after")


def test_prompt_user_repairs_controls_before_delivery(bind_user_io):
    io = bind_user_io([Str(value="ok")])
    corrected = "Häme — 東京 🙂\r\n\tExample: \\u0014"
    prompt = {"action": "prompt_user", "rationale": "ask"}
    agent = Agent(
        name="repair",
        system_prompt="Ask the user, then stop.",
        tools=[stop],
        agent_endpoint=MockLLMEndpoint([
            {**prompt, "value": "Häme \x14 東京"},
            {**prompt, "value": corrected},
            {"action": "stop", "rationale": "done", "value": "ok"},
        ]),
    )

    agent.invoke()

    assert io.prompts == [corrected]
    assert any(
        message.role == Role.ERROR and "control character" in message.content
        for message in agent.messages
    )


def test_prompt_user_forwards_timeout(bind_user_io):
    tool = prompt_user("continuing")
    io = bind_user_io([Str(value="hi")])
    out = tool(input=PromptUser(value="q?", timeout_seconds=0.5), messages=[])
    assert out.value == "hi"
    assert io.timeouts == [0.5]


def test_prompt_user_uses_timeout_reply_when_no_response(bind_user_io):
    tool = prompt_user("continuing")
    bind_user_io([None])
    out = tool(input=PromptUser(value="q?", timeout_seconds=0.01), messages=[])
    assert out.value == "continuing"


def test_prompt_user_timeout_seconds_must_be_positive():
    with pytest.raises(ValidationError):
        PromptUser(value="q?", timeout_seconds=0)


def test_prompt_user_timeout_seconds_defaults_to_none():
    assert PromptUser(value="q?").timeout_seconds is None


def test_prompt_user_at_start_as_default_tool_runs_before_first_assistant_message(
    monkeypatch,
):

    @tool
    def entry(input: Empty, messages: list[Message]) -> Str:
        return Str(value="question")

    endpoint = MockLLMEndpoint(
        responses=[
            {
                "action": "entry",
                "rationale": "produce question for default tool",
            },
            {"action": "stop", "rationale": "done", "value": "ok"},
        ]
    )
    start_only = prompt_user_at_start("m")
    agent = Agent(
        name="ask_default_tool",
        tools=[entry, stop, start_only],
        system_prompt="Test default tool flow.",
        custom_prompt_user_tool=None,
        agent_endpoint=endpoint,
        initial_messages=None,
    )
    reads: list[str] = []

    def _readline() -> str:
        reads.append("from user\n")
        return "from user\n"

    monkeypatch.setattr(utils.sys.stdin, "readline", _readline)
    output, messages = agent.invoke()
    assert len(reads) == 1

    assert isinstance(output, Stop)
    assert output.value == "ok"

    user_payloads: list[dict] = []
    for message in messages:
        if message.role != Role.USER:
            continue
        try:
            user_payloads.append(json.loads(render_content(message)))
        except json.JSONDecodeError:
            continue

    ask_results = [
        payload
        for payload in user_payloads
        if payload.get("caller") == "prompt_user_at_start"
    ]
    assert len(ask_results) == 2

    non_empty_ask_results = [p for p in ask_results if p.get("value")]
    assert len(non_empty_ask_results) == 1
    assert non_empty_ask_results[0].get("value") == "from user\n"


def test_fixed_message_context_has_no_dependencies_and_preserves_text(bind_user_io):
    io = bind_user_io([])
    bound = message_user("Configured text")
    assert bound.external_dependencies() == ()
    assert bound.copy()(Str(value="input"), []).value == "Configured text"
    assert io.prompts == ["[notify]Configured text"]
