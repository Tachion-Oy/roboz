"""Unit tests for truncation: select_truncation, get_messages_for_context, EventPipe.

Structure:
1. select_truncation - unit tests for the selection helper (single vs list)
2. get_messages_for_context - integration via tool output -> message flow
3. EventPipe - truncation on save when threshold is 0
"""

import json
from pathlib import Path

import pytest

from dataclasses import dataclass
from roboz.models import render_content
from roboz.llm._truncation import (
    TRUNCATED_PLACEHOLDER,
    estimate_conversation_tokens,
    get_truncated_messages_for_context,
    select_truncation,
)
from roboz.models import (
    LIGHT_MAX_CHARS,
    Empty,
    Invoke,
    LocationStr,
    Message,
    Role,
    Stop,
)
from roboz.models._serialization import get_finalized_message
from roboz.models.truncation import (
    DEFAULT,
    ERROR_RETRY,
    GRADED,
    GRADED_REMOVE_DISTANCE,
    GRADED_STUB_DISTANCE,
    NO_MESSAGE,
    NO_TRUNCATION,
    Severity,
    Truncation,
    TruncationSpec,
)
from roboz.runtime.pipe import EventPipe
from roboz.runtime.sinks import PersistenceSink
from roboz.tooling.decorators import factory


@dataclass(frozen=True)
class OutputContext:
    threshold: int
    severity: Severity
    output_class: type[Empty]


@pytest.mark.parametrize(
    "distance,rules,expected",
    [
        (5, Truncation(threshold=-1, severity=Severity.LIGHT), None),
        (
            5,
            Truncation(threshold=4, severity=Severity.STUB),
            Truncation(threshold=4, severity=Severity.STUB),
        ),
        (
            3,
            Truncation(threshold=4, severity=Severity.STUB),
            None,
        ),
        (
            7,
            [
                Truncation(threshold=0, severity=Severity.LIGHT),
                Truncation(threshold=4, severity=Severity.STUB),
                Truncation(threshold=10, severity=Severity.REMOVE),
            ],
            Truncation(threshold=4, severity=Severity.STUB),
        ),
        (
            10,
            [
                Truncation(threshold=0, severity=Severity.LIGHT),
                Truncation(threshold=4, severity=Severity.STUB),
                Truncation(threshold=10, severity=Severity.REMOVE),
            ],
            Truncation(threshold=10, severity=Severity.REMOVE),
        ),
        (
            1,
            [
                Truncation(threshold=1, severity=Severity.STUB),
                Truncation(threshold=1, severity=Severity.LIGHT),
                Truncation(threshold=1, severity=Severity.REMOVE),
            ],
            Truncation(threshold=1, severity=Severity.REMOVE),
        ),
    ],
)
def test_select_truncation(
    distance: int,
    rules: Truncation | list,
    expected: Truncation | None,
) -> None:
    assert select_truncation(distance, rules) == expected


@factory
def truncation_test(
    input: Empty, messages: list[Message], ctx: OutputContext
) -> Invoke | LocationStr | Stop:
    """Factory: returns output with configurable truncation from context."""
    threshold = ctx.threshold
    severity = ctx.severity
    output_class = ctx.output_class
    truncation = Truncation(threshold=threshold, severity=severity)
    if output_class is Invoke:
        return Invoke(
            action="truncation_test",
            rationale="x" * LIGHT_MAX_CHARS * 2,
            truncation=truncation,
        )
    if output_class is LocationStr:
        return LocationStr(
            location=Path("."),
            value="y" * LIGHT_MAX_CHARS * 2,
            truncation=truncation,
        )
    return Stop(value="z" * LIGHT_MAX_CHARS * 2, truncation=truncation)


@pytest.fixture
def pipe() -> EventPipe:
    """Fresh EventPipe for each test; output is not CLI so __call__ skips Rich."""
    return EventPipe()


def _long_marker(output_class: type) -> str:
    """Return the 100-char substring used for 'full content' assertions."""
    if output_class is Invoke:
        return "x" * 100
    if output_class is LocationStr:
        return "y" * 100
    return "z" * 100


@pytest.mark.parametrize(
    "ctx,num_messages,expected",
    [
        (
            OutputContext(threshold=-1, severity=Severity.LIGHT, output_class=Invoke),
            3,
            "all_full",
        ),
        (
            OutputContext(threshold=0, severity=Severity.STUB, output_class=Invoke),
            2,
            "all_truncated",
        ),
        (
            OutputContext(threshold=1, severity=Severity.STUB, output_class=Invoke),
            3,
            "last_full",
        ),
        (
            OutputContext(threshold=2, severity=Severity.LIGHT, output_class=Invoke),
            4,
            "last_two_full",
        ),
        (
            OutputContext(
                threshold=0, severity=Severity.STUB, output_class=LocationStr
            ),
            1,
            "caller_stub",
        ),
        (
            OutputContext(
                threshold=1, severity=Severity.STUB, output_class=LocationStr
            ),
            2,
            "last_full",
        ),
        (
            OutputContext(threshold=0, severity=Severity.STUB, output_class=Stop),
            1,
            "caller_stub",
        ),
        (
            OutputContext(threshold=1, severity=Severity.STUB, output_class=Stop),
            2,
            "last_full",
        ),
    ],
)
def test_get_messages_for_context_parametrized(
    ctx: OutputContext, num_messages: int, expected: str
) -> None:
    tool = truncation_test(ctx)
    messages: list[Message] = [
        get_finalized_message(tool(input=Empty(), messages=[]), tool)
        for _ in range(num_messages)
    ]
    result = get_truncated_messages_for_context(messages)
    output_class = ctx.output_class
    marker = _long_marker(output_class)

    if expected == "all_full":
        assert len(result) == num_messages
        for m in result:
            assert marker in m.content
            assert TRUNCATED_PLACEHOLDER not in m.content
    elif expected == "all_truncated":
        assert len(result) == num_messages
        for m in result:
            assert TRUNCATED_PLACEHOLDER in m.content
            assert marker not in m.content
    elif expected == "last_full":
        assert len(result) == num_messages
        assert marker in result[-1].content
        assert TRUNCATED_PLACEHOLDER not in result[-1].content
        for m in result[:-1]:
            assert TRUNCATED_PLACEHOLDER in m.content
    elif expected == "last_two_full":
        assert len(result) == num_messages
        assert marker in result[-2].content
        assert marker in result[-1].content
        for m in result[:-2]:
            assert "..." in m.content
    elif expected == "caller_stub":
        assert len(result) == 1
        m = result[0]
        assert TRUNCATED_PLACEHOLDER in m.content
        assert '"caller"' in render_content(m)
        assert marker not in m.content
    else:
        pytest.fail(f"Unknown expected: {expected}")


def test_get_messages_for_context_remove() -> None:
    """Mixed ctx: (1, remove) + (-1, light) x2; assert 2 msgs, m1 omitted."""
    ctx_remove = OutputContext(
        threshold=1, severity=Severity.REMOVE, output_class=Invoke
    )
    ctx_keep = OutputContext(threshold=-1, severity=Severity.LIGHT, output_class=Invoke)
    tool_del = truncation_test(ctx_remove)
    tool_keep = truncation_test(ctx_keep)
    m1 = get_finalized_message(tool_del(input=Empty(), messages=[]), tool_del)
    m2 = get_finalized_message(tool_keep(input=Empty(), messages=[]), tool_keep)
    m3 = get_finalized_message(tool_keep(input=Empty(), messages=[]), tool_keep)
    messages = [m1, m2, m3]
    result = get_truncated_messages_for_context(messages)
    assert len(result) == 2
    assert result[0].content == m2.content
    assert result[1].content == m3.content


def test_pathstr_light() -> None:
    """(0, light, PathStr); assert value truncated to ~200 chars."""
    ctx = OutputContext(threshold=0, severity=Severity.LIGHT, output_class=LocationStr)
    tool = truncation_test(ctx)
    messages = [get_finalized_message(tool(input=Empty(), messages=[]), tool)]
    result = get_truncated_messages_for_context(messages)
    assert len(result) == 1
    data = json.loads(result[0].content)
    assert "..." in data.get("value", "")
    assert len(data.get("value", "")) <= LIGHT_MAX_CHARS + 20


def test_only_context_eligible_messages_age_errors() -> None:
    error = Message(role=Role.ERROR, content="validation failed", truncation=ERROR_RETRY)
    hidden = Message(role=Role.USER, content="internal", truncation=NO_MESSAGE)
    reply = Message(role=Role.ASSISTANT, content="retry")
    messages = [error] + [hidden] * 94 + [reply] * 6

    assert get_truncated_messages_for_context(messages) == [error] + [reply] * 6
    assert estimate_conversation_tokens(messages) == estimate_conversation_tokens(
        [error] + [reply] * 6
    )

    messages.extend([reply] * 93)
    assert get_truncated_messages_for_context(messages)[0] == error
    messages.append(reply)
    assert get_truncated_messages_for_context(messages) == [reply] * 100
    assert messages[:95] == [error] + [hidden] * 94


def test_graded_age_counts_expired_messages_but_skips_hidden_rules() -> None:
    first = _huge_value_message(GRADED, value_len=8)
    hidden = Message(role=Role.USER, content="hidden", truncation=[NO_MESSAGE])
    temporary = Message(
        role=Role.USER, content="temporary",
        truncation=Truncation(threshold=1, severity=Severity.REMOVE),
    )
    reply = Message(role=Role.USER, content="reply")
    messages = [first, hidden, temporary] + [reply] * (GRADED_STUB_DISTANCE - 2)

    assert get_truncated_messages_for_context(messages)[0] == first
    messages.append(reply)
    assert TRUNCATED_PLACEHOLDER in get_truncated_messages_for_context(messages)[0].content


@pytest.mark.parametrize("severity", [Severity.LIGHT, Severity.STUB])
def test_truncated_json_preserves_unicode(severity: Severity) -> None:
    text = "Häme — 東京 🙂"
    message = Message(
        role=Role.ASSISTANT,
        content=json.dumps({"action": "résumé", "args": [text]}),
        truncation=Truncation(threshold=0, severity=severity),
    )
    [visible] = get_truncated_messages_for_context([message])
    assert "résumé" in visible.content
    assert (text in visible.content) == (severity == Severity.LIGHT)


def test_empty_messages() -> None:
    """get_messages_for_context([]) returns []."""
    assert get_truncated_messages_for_context([]) == []


def test_get_messages_for_context_injected_callables() -> None:
    """Inject custom select_rule and truncate_content for testing/strategies."""
    messages = [
        Message(
            role=Role.USER,
            content="older",
            truncation=Truncation(threshold=0, severity=Severity.LIGHT),
        ),
        Message(
            role=Role.USER,
            content="newer",
            truncation=Truncation(threshold=0, severity=Severity.LIGHT),
        ),
    ]

    calls: list[tuple[int, TruncationSpec]] = []

    def fake_select(
        distance: int,
        truncation: TruncationSpec,
    ) -> Truncation | None:
        calls.append((distance, truncation))
        return Truncation(threshold=0, severity=Severity.LIGHT)

    def fake_truncate(content: str, severity: Severity) -> str:
        return f"<{severity.value}:{content}>"

    result = get_truncated_messages_for_context(
        messages,
        select_rule=fake_select,
        truncate_content=fake_truncate,
    )

    assert [distance for distance, _ in calls] == [1, 0]
    assert [m.content for m in result] == ["<1:older>", "<1:newer>"]


def test_get_messages_for_context_defaults_remove_message() -> None:
    """REMOVE severity omits message from result; (-1, LIGHT) keeps as-is."""
    messages = [
        Message(
            role=Role.USER,
            content="remove-me",
            truncation=Truncation(threshold=0, severity=Severity.REMOVE),
        ),
        Message(
            role=Role.USER,
            content="keep-me",
            truncation=Truncation(threshold=-1, severity=Severity.LIGHT),
        ),
    ]

    result = get_truncated_messages_for_context(messages)

    assert len(result) == 1
    assert result[0].content == "keep-me"


@pytest.mark.parametrize(
    "ctx",
    [
        OutputContext(threshold=0, severity=Severity.STUB, output_class=Invoke),
        OutputContext(threshold=0, severity=Severity.STUB, output_class=LocationStr),
        OutputContext(threshold=0, severity=Severity.STUB, output_class=Stop),
        OutputContext(threshold=1, severity=Severity.STUB, output_class=Invoke),
        OutputContext(threshold=-1, severity=Severity.LIGHT, output_class=Invoke),
    ],
)
def test_pipe_persists_full_content_regardless_of_truncation(
    pipe: EventPipe, tmp_path: Path, ctx: OutputContext
) -> None:
    """The pipe records the message verbatim. ``truncation`` governs only the LLM
    context (``get_truncated_messages_for_context``), never the persisted record —
    so a message is saved in full even when its rule would truncate it at
    distance 0."""
    data_path = tmp_path / "data_dir"
    data_path.mkdir()
    sink = PersistenceSink.for_path(data_path)
    pipe.add_sink(sink)
    pipe.initialize(dry_run=False, agent_name="test")
    tool = truncation_test(ctx)
    message = get_finalized_message(tool(input=Empty(), messages=[]), tool)
    pipe(message)
    assert sink.conversations_location is not None
    saved_content = json.loads(sink.conversations_location.read_text(encoding="utf-8"))[
        "messages"
    ][0]["content"]
    marker = _long_marker(ctx.output_class)
    assert marker in saved_content
    assert TRUNCATED_PLACEHOLDER not in saved_content


def test_graded_truncation_list() -> None:
    """Graded rules [(0, LIGHT), (4, STUB), (10, REMOVE)] at distances 0,3,5,11.

    Distance 0-3: LIGHT (truncate strings to ~200 chars).
    Distance 4-9: STUB (stub with placeholder).
    Distance 10+: REMOVE (omit from result).
    """
    graded_rules: list[Truncation] = [
        Truncation(threshold=0, severity=Severity.LIGHT),
        Truncation(threshold=4, severity=Severity.STUB),
        Truncation(threshold=10, severity=Severity.REMOVE),
    ]
    content = json.dumps({"caller": "graded_test", "value": "z" * LIGHT_MAX_CHARS * 2})
    messages: list[Message] = [
        Message(role=Role.USER, content=content, truncation=graded_rules)
        for _ in range(12)
    ]
    result = get_truncated_messages_for_context(messages)
    assert len(result) == 10
    for m in result[-4:]:
        data = json.loads(m.content)
        assert "..." in data.get("value", "")
    for m in result[-10:-4]:
        assert TRUNCATED_PLACEHOLDER in m.content
        assert "z" * 100 not in m.content


def test_single_truncation() -> None:
    """Single Truncation(threshold=1, STUB) works like before."""
    messages: list[Message] = [
        Message(
            role=Role.USER,
            content=json.dumps({"caller": "test", "value": "z" * LIGHT_MAX_CHARS * 2}),
            truncation=Truncation(threshold=1, severity=Severity.STUB),
        )
        for _ in range(3)
    ]
    result = get_truncated_messages_for_context(messages)
    assert len(result) == 3
    assert TRUNCATED_PLACEHOLDER not in result[-1].content
    assert "z" * 100 in result[-1].content
    for m in result[:-1]:
        assert TRUNCATED_PLACEHOLDER in m.content


def _huge_value_message(
    truncation: TruncationSpec, value_len: int = LIGHT_MAX_CHARS * 50
) -> Message:
    """A message whose JSON ``value`` is (by default) far larger than the LIGHT cap."""
    return Message(
        role=Role.USER,
        content=json.dumps(
            {
                "caller": "c",
                "action": "a",
                "value": "z" * value_len,
            }
        ),
        truncation=truncation,
    )


def test_default_threshold_is_zero() -> None:
    """The message-class default must truncate at every distance (threshold=0)."""
    assert DEFAULT.threshold == 0
    assert DEFAULT.severity == Severity.LIGHT


def test_default_caps_fresh_oversized_message() -> None:
    """Regression: the freshest message (distance 0) is capped under DEFAULT.

    A single oversized command output (e.g. ``rg`` over a big tree) used to reach
    the model whole, because the rules in play matched nothing at distance 0
    (the old default ``threshold=-1`` and the CLI override ``threshold=5``). With
    ``DEFAULT`` now ``threshold=0``, LIGHT fires immediately on the newest message.
    """
    msg = _huge_value_message(DEFAULT)
    assert msg.truncation == DEFAULT
    [out] = get_truncated_messages_for_context([msg])
    assert len(out.content) <= LIGHT_MAX_CHARS + 100


def test_no_truncation_is_explicit_opt_out() -> None:
    """NO_TRUNCATION (threshold=-1) keeps even the freshest message full."""
    assert NO_TRUNCATION.threshold == -1
    msg = _huge_value_message(NO_TRUNCATION)
    [out] = get_truncated_messages_for_context([msg])
    assert out.content == msg.content


def test_graded_caps_fresh_then_ages_out() -> None:
    """GRADED: LIGHT while fresh, STUB from GRADED_STUB_DISTANCE, REMOVE from GRADED_REMOVE_DISTANCE."""
    n = GRADED_REMOVE_DISTANCE + 1
    msgs = [_huge_value_message(GRADED, value_len=8) for _ in range(n - 1)]
    msgs.append(_huge_value_message(GRADED))
    result = get_truncated_messages_for_context(msgs)
    assert len(result) == n - 1
    assert len(result[-1].content) <= LIGHT_MAX_CHARS + 100
    stubbed = [m for m in result if TRUNCATED_PLACEHOLDER in m.content]
    assert len(stubbed) == GRADED_REMOVE_DISTANCE - GRADED_STUB_DISTANCE
