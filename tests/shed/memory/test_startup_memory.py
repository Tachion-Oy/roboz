"""A new conversation starts with project memory and relevant pending snapshots."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from roboz import Agent
from roboz.llm import MockLLMEndpoint
from roboz.models import Message, MessageKind, Role, render_content
from roboz.runtime import EventPipe, PersistenceSink
from roboz.runtime.persistence import RunStatus, clear_active_markers
from roboz.shed.agents import startup_memory
from roboz.shed.sandbox import Sandbox
from roboz.shed.tools._snapshot_metadata import format_snapshot_document
from roboz.shed.tools.cli_commands import get_run_file_command
from roboz.shed.tools.memory_files import TIMESTAMP_STEM_FORMAT
from roboz.tools import stop

_AGENT = "orchestrator"


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, scope="project")


def _write(folder: Path, *, minute: int, text: str = "text", covered: int = 1) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime(2026, 1, 1, 12, minute, tzinfo=timezone.utc)
    path = folder / f"{stamp.strftime(TIMESTAMP_STEM_FORMAT)}.md"
    path.write_text(format_snapshot_document(text, covered_through_sequence=covered))
    return path


def _conversation(
    sandbox: Sandbox, *messages: Message, status: RunStatus | None = None
) -> Path:
    sink = PersistenceSink(sandbox.project_logs_dir() / _AGENT)
    pipe = EventPipe(event_sinks=[sink])
    pipe.initialize(agent_name=_AGENT)
    for message in messages:
        pipe(message)
    if status is not None:
        pipe.finalize_run(status=status)
    assert sink.conversations_location is not None
    return sink.conversations_location


def _crash(sandbox: Sandbox, *messages: Message) -> Path:
    log = _conversation(sandbox, *messages)
    clear_active_markers(sandbox.project_logs_dir())
    return log


def test_only_snapshots_newer_than_memory_follow_it_oldest_first(
    sandbox: Sandbox,
) -> None:
    memory, snapshots = sandbox.project_memory_dir(), sandbox.project_snapshots_dir()
    _write(snapshots / "a", minute=1)
    _write(memory, minute=2)
    later = _write(snapshots / "a", minute=4)
    earlier = _write(snapshots / "b", minute=3)

    assert startup_memory(sandbox, _AGENT) == (memory, earlier, later)

    _write(memory, minute=5)
    assert startup_memory(sandbox, _AGENT) == (memory,)


def test_every_snapshot_is_returned_before_the_first_memory(sandbox: Sandbox) -> None:
    snapshot = _write(sandbox.project_snapshots_dir() / "a", minute=1)

    assert startup_memory(sandbox, _AGENT) == (sandbox.project_memory_dir(), snapshot)


def test_startup_skips_only_snapshots_of_the_cancelled_conversation(
    sandbox: Sandbox,
) -> None:
    log = _conversation(sandbox, status=RunStatus.CANCELLED)
    snapshots = sandbox.project_snapshots_dir()
    _write(snapshots / log.stem, minute=1, text="Finish the draft.")
    unrelated = _write(snapshots / "other", minute=2)
    _write(snapshots / log.stem, minute=3, text="The draft is still unfinished.")

    *paths, note = startup_memory(sandbox, _AGENT)

    assert paths == [sandbox.project_memory_dir(), unrelated]
    assert isinstance(note, str)
    assert "cancelled" in note
    assert "Do not resume" in note


def test_crash_note_names_the_log_and_what_is_covered(sandbox: Sandbox) -> None:
    log = _crash(sandbox, Message(role=Role.USER, content="hello"))

    note = startup_memory(sandbox, _AGENT)[-1]
    assert isinstance(note, str)
    assert log.relative_to(sandbox.resolved_root).as_posix() in note
    assert "None of it is in memory or the snapshots, only in its log" in note

    snapshot = _write(sandbox.project_snapshots_dir() / log.stem, minute=1, covered=41)
    *paths, note = startup_memory(sandbox, _AGENT)
    assert snapshot in paths
    assert isinstance(note, str)
    assert "cover it up to sequence number 41;" in note


def test_no_note_while_the_newest_conversation_is_live(sandbox: Sandbox) -> None:
    _crash(sandbox)
    _conversation(sandbox)

    assert startup_memory(sandbox, _AGENT) == (sandbox.project_memory_dir(),)


def _searches(sandbox: Sandbox) -> list[str]:
    note = startup_memory(sandbox, _AGENT)[-1]
    assert isinstance(note, str)
    return [line for line in note.splitlines() if line.startswith('{"value"')]


def _run_search(sandbox: Sandbox, tool_input: str) -> str:
    agent = Agent(
        name="searcher",
        system_prompt="Search.",
        tools=[*get_run_file_command(**sandbox.permissions().tool_options(None)), stop],
        agent_endpoint=MockLLMEndpoint(
            [
                {
                    "action": "run_file_command",
                    "rationale": "Search",
                    **json.loads(tool_input),
                },
                {"action": "stop", "rationale": "Done", "value": "ok"},
            ]
        ),
    )
    _, messages = agent.invoke()
    replies = [json.loads(render_content(m)) for m in messages if m.role is Role.USER]
    output = next(
        reply["value"]
        for reply in reversed(replies)
        if reply.get("caller") == "execute_file_command"
    )
    return "\n".join(
        line for line in output.splitlines() if line.startswith('"sequence"')
    )


def test_searches_in_the_crash_note_find_the_lost_messages(sandbox: Sandbox) -> None:
    question = 'Which "quiet" cafes are open?\nC:\\notes'
    log = _crash(
        sandbox,
        Message(role=Role.USER, content="memory", message_kind=MessageKind.STARTUP_CONTEXT),
        Message(role=Role.USER, content=json.dumps({"value": "tool"}), caller="read_file"),
        Message(
            role=Role.USER, content=json.dumps({"value": question}), caller="prompt_user"
        ),
        Message(
            role=Role.ASSISTANT,
            content=json.dumps({"action": "prompt_user", "rationale": "Listing them"}),
        ),
    )
    said, steps, full = _searches(sandbox)

    found = _run_search(sandbox, said)
    assert "cafes" in found and "read_file" not in found and "memory" not in found
    assert "Listing them" in _run_search(sandbox, steps)
    sequence = re.search(r'"sequence": (\d+)', found)
    assert sequence is not None
    one_message = full.replace('": 123,', f'": {sequence.group(1)},')
    assert "cafes" in _run_search(sandbox, one_message)

    covered = int(sequence.group(1))
    _write(sandbox.project_snapshots_dir() / log.stem, minute=1, covered=covered)
    said, steps, _ = _searches(sandbox)
    assert _run_search(sandbox, said) == ""
    assert "Listing them" in _run_search(sandbox, steps)


@pytest.mark.parametrize("covered", [0, 8, 9, 10, 99, 409, 18985, 19999])
def test_searches_print_exactly_the_messages_after_the_covered_one(
    sandbox: Sandbox, covered: int
) -> None:
    log = _crash(sandbox)
    _write(sandbox.project_snapshots_dir() / log.stem, minute=1, covered=covered)
    pattern = re.search(r"(\(\S*\)),", _searches(sandbox)[0])
    assert pattern is not None

    matches = [n for n in range(30_000) if re.fullmatch(pattern.group(1), str(n))]
    assert matches == list(range(covered + 1, 30_000))


@pytest.mark.parametrize("status", sorted(set(RunStatus) - {RunStatus.RUNNING}))
def test_searches_after_an_ended_conversation_cover_its_whole_log(
    sandbox: Sandbox, status: RunStatus
) -> None:
    log = _conversation(
        sandbox,
        Message(
            role=Role.USER,
            content=json.dumps({"value": "Which cafes are open?"}),
            caller="prompt_user",
        ),
        status=status,
    )
    snapshot = _write(sandbox.project_snapshots_dir() / log.stem, minute=1, covered=99)

    *paths, note = startup_memory(sandbox, _AGENT)
    if status != RunStatus.CANCELLED:
        assert snapshot in paths
    assert isinstance(note, str)
    assert log.relative_to(sandbox.resolved_root).as_posix() in note
    assert "crashed" not in note and "unexpectedly" not in note
    said, _, full = _searches(sandbox)
    found = _run_search(sandbox, said)
    assert "cafes" in found
    sequence = re.search(r'"sequence": (\d+)', found)
    assert sequence is not None
    one_message = full.replace('": 123,', f'": {sequence.group(1)},')
    assert "cafes" in _run_search(sandbox, one_message)
