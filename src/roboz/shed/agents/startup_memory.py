"""What a new conversation starts with from the Librarian's files."""

import json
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

_NOT_COVERED: Final[str] = "None of it is in memory or the snapshots, only in its log"
_NOTE: Final[str] = """## {heading}

{opening}:
{log}

Do not read the log now. Search it when the user refers to something you do not know, or \
says you are not up to date. The file is one very long line, so never read it whole, and a \
search for a word can print too much to return. Its messages come first, and the runtime \
events after them hold no message text, so the end of the file shows no messages. The \
searches below are complete `run_file_command` inputs: copy them exactly. Start with 1 and \
2, which print {printed}, each message with its sequence number and UTC time. Then read \
the messages you need with 3. For an older conversation change only the path: the logs \
are in folders by agent, year, month and day in UTC.

1. What the user said:
{said}

2. What you did, each step with its tool and reason:
{steps}

3. One message in full, by its sequence number, here 123:
{message}"""


def startup_memory(sandbox: Sandbox, agent_name: str) -> tuple[Path | str, ...]:
    """Return initial messages that bring a new conversation up to date.

    Include the memory folder, pending snapshots, and a note on searching the
    log of ``agent_name``'s previous conversation. If it was cancelled, omit
    its snapshots.
    """
    memory_root = sandbox.project_memory_dir()
    snapshot_root = sandbox.project_snapshots_dir()
    watermark, _ = latest_timestamped_file(memory_root, suffix=MARKDOWN_SUFFIX)
    waiting = [path for _, path in pending_snapshots(snapshot_root, watermark)]
    previous = _previous_conversation(sandbox.project_logs_dir(), agent_name)
    if previous is None:
        return (memory_root, *waiting)
    run, log = previous
    heading = "The previous conversation"
    opening = f"It started at {run.started_at}. Its log"
    printed = "the whole conversation"
    missing = "[0-9]+"
    if run.status is RunStatus.CANCELLED:
        waiting = [path for path in waiting if path.parent.name != run.conversation_id]
        heading = "The previous conversation was cancelled"
        opening = (
            f"It started at {run.started_at}. Do not resume its unfinished work "
            "unless the user asks you to. Its log"
        )
    elif run.status is RunStatus.RUNNING:
        heading = "The previous conversation crashed"
        printed = "only what memory and the snapshots lack"
        coverage = _NOT_COVERED
        covered = _covered_sequence(snapshot_root / run.conversation_id)
        if covered is not None:
            coverage = (
                f"Memory and snapshots cover it up to sequence number {covered}; "
                "the rest is only in its log"
            )
            missing = _pattern_above(covered)
        opening = f"It started at {run.started_at} and ended unexpectedly. {coverage}"
    log_name = relative_or_absolute(log, base=sandbox.resolved_root)
    note = _NOTE.format(
        heading=heading,
        opening=opening,
        log=log_name,
        printed=printed,
        said=_search(
            f'"sequence": {missing}, "created_at": "[^"]*", "role": "user", '
            '"content": "[^}]*}", "caller": "prompt_user"',
            log_name,
        ),
        steps=_search(
            f'"sequence": {missing}, "created_at": "[^"]*", "role": "assistant", '
            '"content": .{0,260}',
            log_name,
        ),
        message=_search('"sequence": 123, "created_at": .{0,6000}', log_name),
    )
    return (memory_root, *waiting, note)


def _previous_conversation(
    logs: Path, agent_name: str
) -> tuple[ConversationRun, Path] | None:
    files = list((logs / agent_name).rglob(f"*{JSON_SUFFIX}"))
    if not files:
        return None
    newest = max(files, key=lambda path: path.stat().st_mtime_ns)
    run = load_conversation_run(newest)
    if run is None:
        return None
    active = {marker.stem for marker in active_marker_paths(logs, {agent_name})}
    if run.conversation_id in active:
        return None
    return run, newest


def _covered_sequence(snapshot_folder: Path) -> int | None:
    _, snapshot = latest_timestamped_file(snapshot_folder, suffix=MARKDOWN_SUFFIX)
    if snapshot is None:
        return None
    document = parse_snapshot_document(snapshot.read_text(encoding=UTF8_ENCODING))
    return document.covered_through_sequence


def _search(pattern: str, log: str) -> str:
    """Return the ``run_file_command`` input that prints each match in ``log``."""
    command = [["rg", "CMD"], ["-o", "FLG"], [pattern, "ARG"], [log, "PTH"]]
    return json.dumps({"value": command})


def _pattern_above(number: int) -> str:
    """Return a regular expression for the whole numbers above ``number``."""
    digits = str(number)
    alternatives = [f"[0-9]{{{len(digits) + 1},}}"]
    for index, digit in enumerate(digits):
        if digit != "9":
            remaining = len(digits) - index - 1
            alternatives.append(
                f"{digits[:index]}[{int(digit) + 1}-9][0-9]{{{remaining}}}"
            )
    return f"({'|'.join(alternatives)})"


__all__ = ["startup_memory"]
