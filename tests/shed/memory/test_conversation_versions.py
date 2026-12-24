"""Memory tools accept only explicitly versioned, current conversation logs."""

import json
from pathlib import Path

import pytest

from roboz.shed.tools.memory_files import load_conversation_run


@pytest.mark.parametrize(
    ("version", "invalid_message"),
    [(None, False), (5, False), (6, False), (7, False), (6, True)],
)
def test_memory_reader_requires_a_valid_current_schema(
    tmp_path: Path, version: int | None, invalid_message: bool
) -> None:
    document: dict[str, object] = {
        "conversation_id": "run",
        "agent_name": "writer",
        "started_at": "2026-01-01T00:00:00Z",
    }
    if version is not None:
        document["schema_version"] = version
    if invalid_message:
        document["messages"] = [None]
    path = tmp_path / "run.json"
    original = json.dumps(document).encode()
    path.write_bytes(original)
    run = load_conversation_run(path)
    assert (run is not None) == (version == 6 and not invalid_message)
    assert path.read_bytes() == original
