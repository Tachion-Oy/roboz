"""What a new conversation starts with from the Librarian's files."""

from pathlib import Path
from typing import Final

from roboz.runtime.persistence import ConversationRun, RunStatus, active_marker_paths
from roboz.shed.sandbox import Sandbox
from roboz.shed.tools._snapshot_metadata import parse_snapshot_document
from roboz.shed.tools.consolidate_memory import pending_snapshots
from roboz.shed.tools.memory_files import (
    JSON_SUFFIX,
    MARKDOWN_SUFFIX,
    UTF8_ENCODING,
    latest_timestamped_file,
    load_conversation_run,
    relative_or_absolute,
)

_CRASH_NOTE: Final[str] = """## The previous conversation crashed

It started at {started_at} and ended unexpectedly. {coverage}:
{log}

Do not read the log now. Search it when the user refers to something you do not know, or \
says you are not up to date. The file is one very long line, so never read it whole. These \
searches print only the matching parts, each starting with its sequence number and UTC time.

1. The last things the user said:
rg -o '"sequence": [0-9]+, "created_at": "[^"]*", "role": "user", "content": "[^}}]*}}", "caller": "prompt_user"' {log} | tail -n 10

2. Your last steps, each with its tool and reason:
rg -o '"sequence": [0-9]+, "created_at": "[^"]*", "role": "assistant", "content": .{{0,260}}' {log} | tail -n 30

3. One message in full, by its sequence number, here 123:
rg -o '"sequence": 123, "created_at": .{{0,6000}}' {log}"""


def startup_memory(sandbox: Sandbox, agent_name: str) -> tuple[Path | str, ...]:
    """Return initial messages that bring a new conversation up to date.

    They are the memory folder, the snapshots not yet in memory, and a note when
    ``agent_name``'s previous conversation crashed.
    """
    memory_root = sandbox.project_memory_dir()
    snapshot_root = sandbox.project_snapshots_dir()
    watermark, _ = latest_timestamped_file(memory_root, suffix=MARKDOWN_SUFFIX)
    waiting = [path for _, path in pending_snapshots(snapshot_root, watermark)]
    crashed = _crashed_conversation(sandbox.project_logs_dir(), agent_name)
    if crashed is None:
        return (memory_root, *waiting)
    run, log = crashed
    note = _CRASH_NOTE.format(
        started_at=run.started_at,
        coverage=_coverage(snapshot_root / run.conversation_id),
        log=relative_or_absolute(log, base=sandbox.resolved_root),
    )
    return (memory_root, *waiting, note)


def _crashed_conversation(
    logs: Path, agent_name: str
) -> tuple[ConversationRun, Path] | None:
    files = list((logs / agent_name).rglob(f"*{JSON_SUFFIX}"))
    if not files:
        return None
    newest = max(files, key=lambda path: path.stat().st_mtime_ns)
    run = load_conversation_run(newest)
    if run is None or run.status is not RunStatus.RUNNING:
        return None
    active = {marker.stem for marker in active_marker_paths(logs, {agent_name})}
    if run.conversation_id in active:
        return None
    return run, newest


def _coverage(snapshot_folder: Path) -> str:
    _, snapshot = latest_timestamped_file(snapshot_folder, suffix=MARKDOWN_SUFFIX)
    if snapshot is None:
        return "None of it is in memory or the snapshots, only in its log"
    document = parse_snapshot_document(snapshot.read_text(encoding=UTF8_ENCODING))
    return (
        "Memory and snapshots cover it up to sequence number "
        f"{document.covered_through_sequence}; the rest is only in its log"
    )


__all__ = ["startup_memory"]
