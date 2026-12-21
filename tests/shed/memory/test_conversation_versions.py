"""Both memory consumers read historical logs through the same boundary."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from roboz.llm import MockLLMEndpoint
from roboz.models import Empty
from roboz.runtime.persistence import ConversationRun
from roboz.shed.agents import startup_memory
from roboz.shed.sandbox import Sandbox
from roboz.shed.tools import SnapshotConversationsContext, snapshot_conversations
from roboz.shed.tools.memory_files import load_conversation_run
from roboz.shed.tools.snapshot_conversation_prompts import SnapshotSection


@pytest.fixture
def historical_log(tmp_path: Path) -> Path:
    path = Sandbox(tmp_path, scope="project").project_logs_dir() / "writer" / "old.json"
    path.parent.mkdir(parents=True)
    stamp = "2026-01-01T00:00:00Z"
    path.write_text(
        json.dumps(
            {
                "schema_version": 5,
                "conversation_id": "old",
                "agent_name": "writer",
                "started_at": stamp,
                "status": "completed",
                "ended_at": stamp,
                "messages": [
                    {
                        "message_id": "m",
                        "sequence": 3,
                        "created_at": stamp,
                        "role": "user",
                        "caller": "prompt_user",
                        "content": json.dumps({"value": "Remember the draft."}),
                        "truncation": {"threshold": 0, "severity": 1},
                    }
                ],
                "runtime_events": [
                    {
                        "event_id": "e",
                        "agent_name": "writer",
                        "sequence": 2,
                        "created_at": stamp,
                        "category": "llm",
                        "kind": "succeeded",
                        "level": "info",
                        "message": "done",
                        "data": {
                            "call_id": "original",
                            "model": "draft",
                            "token_output": 8,
                        },
                    }
                ],
            }
        )
    )
    return path


def test_v5_is_adapted_only_on_read(historical_log: Path) -> None:
    original = historical_log.read_bytes()
    with pytest.raises(ValidationError):
        ConversationRun.model_validate_json(original)
    run = load_conversation_run(historical_log)
    assert run is not None and run.schema_version == 6
    assert run.messages[0].tool_call_id is None
    assert run.runtime_events[0].data == {
        "call_id": "original",
        "model": "draft",
        "token_output": 8,
        "tool_call_id": None,
    }
    assert historical_log.read_bytes() == original


def test_memory_and_snapshot_can_use_v5(tmp_path: Path, historical_log: Path) -> None:
    original = historical_log.read_bytes()
    sandbox = Sandbox(tmp_path, scope="project")
    note = startup_memory(sandbox, "writer")[-1]
    assert isinstance(note, str) and historical_log.name in note
    ctx = SnapshotConversationsContext(
        endpoint=MockLLMEndpoint([{"value": "\n".join([*SnapshotSection, "Draft."])}]),
        conversation_root=sandbox.project_logs_dir(),
        snapshot_root=sandbox.project_snapshots_dir(),
        memory_root=sandbox.project_memory_dir(),
        agent_names={"writer"},
        token_growth_threshold=1,
        max_chars=10_000,
    )
    assert "created=1" in snapshot_conversations(ctx)(Empty(), []).value
    assert historical_log.read_bytes() == original


@pytest.mark.parametrize("changes", [{"schema_version": 7}, {"messages": [None]}])
def test_unreadable_logs_are_skipped(historical_log: Path, changes: dict) -> None:
    historical_log.write_text(
        json.dumps(json.loads(historical_log.read_text()) | changes)
    )
    assert load_conversation_run(historical_log) is None
