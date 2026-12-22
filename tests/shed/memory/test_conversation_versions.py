"""Memory tools accept only explicitly versioned, current conversation logs."""

import json
from pathlib import Path

import pytest

from roboz.shed.tools.memory_files import load_conversation_run


@pytest.mark.parametrize("version", [None, 5, 6, 7])
def test_memory_reader_requires_current_schema(tmp_path: Path, version: int | None) -> None:
    document: dict[str, object] = {
        "conversation_id": "run",
        "agent_name": "writer",
        "started_at": "2026-01-01T00:00:00Z",
    }
    if version is not None:
        document["schema_version"] = version
    path = tmp_path / "run.json"
    original = json.dumps(document).encode()
    path.write_bytes(original)
    run = load_conversation_run(path)
    assert (run is not None) == (version == 6)
    assert path.read_bytes() == original
