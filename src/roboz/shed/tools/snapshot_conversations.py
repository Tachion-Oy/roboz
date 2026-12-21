"""Create markdown summary snapshots for eligible persisted conversations."""

import logging
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Final

from roboz.shed.identifiers import SNAPSHOT_CONVERSATIONS_TOOL_NAME
from roboz.shed.tools._snapshot_metadata import (
    SnapshotDocument,
    format_snapshot_document,
    parse_snapshot_document,
)
from roboz.shed.tools.compactification import (
    summarize_conversation_segment,
)
from roboz.shed.tools.compactification.summarize import conversation_text
from roboz.shed.tools.librarian_errors import LibrarianProviderRequestFailure
from roboz.shed.tools.memory_files import (
    JSON_SUFFIX,
    MARKDOWN_SUFFIX,
    UTF8_ENCODING,
    latest_timestamped_file,
    load_conversation_run,
    write_timestamped_file,
)
from roboz.shed.tools.snapshot_conversation_prompts import (
    SNAPSHOT_CONVERSATION_INSTRUCTIONS,
    SNAPSHOT_CONVERSATION_SYSTEM_PROMPT,
    SnapshotSection,
)
from roboz.shed.tools.snapshot_normalize import normalize_messages_for_snapshot
from roboz.exceptions import ExternalCallCancelledError, LLMProviderRequestError
from roboz.llm import estimate_conversation_tokens, get_truncated_messages_for_context
from roboz.llm._truncation import context_distances, select_truncation
from roboz.models import NO_MESSAGE, NO_TRUNCATION, All, Message, Role, Str, render_content
from roboz.models.truncation import Severity
from roboz.runtime import log_with_data
from roboz.runtime.persistence import (
    ConversationRun,
    LoggedMessageRow,
    RunStatus,
    logged_row_to_message,
)
from roboz.shed.tools.contexts import SnapshotConversationsContext
from roboz.tooling.decorators import factory

logger = logging.getLogger(__name__)

TERMINAL_SYNCABLE_STATUSES: Final[frozenset[RunStatus]] = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED}
)

_NOT_ENDED: Final[str] = "not ended"
_UNKNOWN_TIME: Final[str] = "unknown"
_SOURCE_AGENT_KEY: Final[str] = "source_agent"
_CONVERSATION_ID_KEY: Final[str] = "conversation_id"
_ARTIFACT_FILE_KEY: Final[str] = "artifact_file"
_NEW_TOKENS_KEY: Final[str] = "new_tokens"
_TOOL_KEY: Final[str] = "tool"
_MIN_TOKEN_THRESHOLD: Final[int] = 0


class SnapshotMode(StrEnum):
    """Prompt-visible mode describing how thoroughly prior state is reconciled."""

    INCREMENTAL = "incremental"
    TERMINAL_COMPLETED = "terminal-completed"
    TERMINAL_FAILED = "terminal-failed"


def _uncovered_rows(
    rows: list[LoggedMessageRow],
    snapshot_document: SnapshotDocument | None,
) -> list[LoggedMessageRow]:
    """Return rows beyond valid stored coverage, reprocessing legacy artifacts."""
    if snapshot_document is not None and snapshot_document.coverage_marker_present:
        covered_sequence = snapshot_document.covered_through_sequence
        if covered_sequence is None:
            return rows
        return [row for row in rows if row.sequence > covered_sequence]
    return rows


def _persisted_snapshot_covers(path: Path, *, sequence: int) -> bool:
    """Return whether a competing snapshot has valid sufficient coverage."""
    try:
        document = parse_snapshot_document(path.read_text(encoding=UTF8_ENCODING))
    except OSError:
        return False
    return (
        document.coverage_marker_present
        and document.covered_through_sequence is not None
        and document.covered_through_sequence >= sequence
    )


def _normalize_temporal_messages(
    rows: list[LoggedMessageRow], *, agent_name: str, agent_description: str | None
) -> list[Message]:
    """Normalize and truncate bodies before adding identity and image references."""
    pending: list[tuple[LoggedMessageRow, Message]] = []
    for row in rows:
        messages = normalize_messages_for_snapshot(
            [logged_row_to_message(row)],
            agent_name=agent_name,
            agent_description=agent_description,
        )
        for message in messages:
            pending.append((row, message))
    normalized: list[Message] = []
    distances = context_distances(message for _, message in pending)
    for (row, message), distance in zip(pending, distances, strict=True):
        selected = select_truncation(distance, message.truncation)
        image_names = row.image_names
        if message.role != Role.SYSTEM and selected is not None and selected.severity == Severity.STUB:
            image_names = []
        for visible in get_truncated_messages_for_context(
            [message], select_rule=lambda _distance, _rules: selected
        ):
            normalized.append(
                visible.model_copy(
                    update={
                        "content": (
                            f"[sequence={row.sequence} created_at={row.created_at}]\n"
                            f"{render_content(visible)}"
                            + "".join(
                                f"\n[image {index}: {name}]"
                                for index, name in enumerate(image_names, start=1)
                            )
                        ),
                        "caller": None,
                        "truncation": NO_TRUNCATION,
                    }
                )
            )
    return normalized


def _snapshot_mode(status: RunStatus) -> SnapshotMode:
    if status is RunStatus.COMPLETED:
        return SnapshotMode.TERMINAL_COMPLETED
    if status is RunStatus.FAILED:
        return SnapshotMode.TERMINAL_FAILED
    return SnapshotMode.INCREMENTAL


def _summary_input(
    *,
    run: ConversationRun,
    previous_snapshot: str | None,
    previous_snapshot_time: datetime | None,
    uncovered: list[Message],
) -> str:
    ended_at = run.ended_at or _NOT_ENDED
    source = (
        "## Source conversation\n\n"
        f"- Agent: {run.agent_name}\n"
        f"- Conversation: {run.conversation_id}\n"
        f"- Run status: {run.status.value}\n"
        f"- Snapshot mode: {_snapshot_mode(run.status).value}\n"
        f"- Run started at: {run.started_at}\n"
        f"- Run ended at: {ended_at}\n"
        "- Message ordering: ascending sequence; created_at is local time.\n\n"
    )
    if previous_snapshot is None:
        return (
            source + "## New conversation segment\n\n" + conversation_text(uncovered)
        )
    recorded_at = (
        previous_snapshot_time.isoformat()
        if previous_snapshot_time is not None
        else _UNKNOWN_TIME
    )
    return (
        source + f"## Previous snapshot (recorded_at={recorded_at})\n\n"
        f"{previous_snapshot.strip()}\n\n"
        "## New conversation segment\n\n"
        f"{conversation_text(uncovered)}"
    )


def _should_snapshot(*, run: ConversationRun, threshold: int, new_tokens: int) -> bool:
    if run.status is RunStatus.CANCELLED:
        return False
    return new_tokens >= threshold or (
        run.status in TERMINAL_SYNCABLE_STATUSES and new_tokens > _MIN_TOKEN_THRESHOLD
    )


def _snapshot_one_run(
    *,
    run: ConversationRun,
    ctx: SnapshotConversationsContext,
    threshold: int,
) -> bool:
    snapshot_folder = ctx.snapshot_root / run.conversation_id
    snapshot_time, snapshot_location = latest_timestamped_file(
        snapshot_folder, suffix=MARKDOWN_SUFFIX
    )
    snapshot_document = (
        parse_snapshot_document(snapshot_location.read_text(encoding=UTF8_ENCODING))
        if snapshot_location is not None
        else None
    )
    uncovered_rows = _uncovered_rows(list(run.messages), snapshot_document)
    if not uncovered_rows:
        return False
    covered_through_sequence = max(row.sequence for row in uncovered_rows)
    visible_messages = _normalize_temporal_messages(
        uncovered_rows,
        agent_name=run.agent_name,
        agent_description=run.metadata.agent_description,
    )
    new_tokens = estimate_conversation_tokens(visible_messages)
    if not _should_snapshot(run=run, threshold=threshold, new_tokens=new_tokens):
        return False

    try:
        summary = summarize_conversation_segment(
            endpoint=ctx.endpoint,
            system_prompt=SNAPSHOT_CONVERSATION_SYSTEM_PROMPT,
            instructions=SNAPSHOT_CONVERSATION_INSTRUCTIONS,
            sections=SnapshotSection,
            max_chars=ctx.max_chars,
            max_chars_tolerance_percent=ctx.max_chars_tolerance_percent,
            conversation=_summary_input(
                run=run,
                previous_snapshot=(
                    snapshot_document.content if snapshot_document is not None else None
                ),
                previous_snapshot_time=snapshot_time,
                uncovered=visible_messages,
            ),
            timeout_s=ctx.timeout_s,
            pipe=ctx.pipe,
        )
    except ExternalCallCancelledError:
        raise
    except LLMProviderRequestError as error:
        raise LibrarianProviderRequestFailure(
            "Librarian conversation snapshot request failed"
        ) from error

    if ctx.pipe is not None:
        ctx.pipe.raise_if_cancelled()

    current_time, current_location = latest_timestamped_file(
        snapshot_folder, suffix=MARKDOWN_SUFFIX
    )
    if current_time is not None and (
        snapshot_time is None or current_time > snapshot_time
    ) and current_location is not None and _persisted_snapshot_covers(
        current_location, sequence=covered_through_sequence
    ):
        return False

    snapshot_path = write_timestamped_file(
        snapshot_folder,
        format_snapshot_document(
            f"# Conversation Snapshot: {run.agent_name}\n\n{summary.strip()}",
            covered_through_sequence=covered_through_sequence,
        ),
        suffix=MARKDOWN_SUFFIX,
        replace=None,
        pipe=ctx.pipe,
    )
    event_data = {
        _TOOL_KEY: SNAPSHOT_CONVERSATIONS_TOOL_NAME,
        _SOURCE_AGENT_KEY: run.agent_name,
        _CONVERSATION_ID_KEY: run.conversation_id,
        _ARTIFACT_FILE_KEY: snapshot_path.name,
        _NEW_TOKENS_KEY: new_tokens,
    }
    log_with_data(
        logger,
        logging.INFO,
        (
            "Librarian snapshot created "
            f"(agent={run.agent_name}, new_tokens={new_tokens})"
        ),
        data=event_data,
    )
    return True


@factory(default=True)
def snapshot_conversations(
    input: All, messages: list[Message], ctx: SnapshotConversationsContext
) -> Str:
    """Create append-only snapshots for eligible persisted conversation runs."""
    del input, messages
    if ctx.pipe is not None:
        ctx.pipe.raise_if_cancelled()
    threshold = max(_MIN_TOKEN_THRESHOLD, ctx.token_growth_threshold)
    source_files = list(ctx.conversation_root.rglob(f"*{JSON_SUFFIX}"))

    scanned = len(source_files)
    parsed = 0
    created = 0
    skipped_invalid = 0
    skipped_agent = 0

    for file in source_files:
        if ctx.pipe is not None:
            ctx.pipe.raise_if_cancelled()
        try:
            if file.resolve().is_relative_to(ctx.snapshot_root.resolve()):
                continue
        except OSError:
            continue

        run = load_conversation_run(file)
        if run is None:
            skipped_invalid += 1
            continue
        parsed += 1
        if run.agent_name not in ctx.agent_names:
            skipped_agent += 1
            continue
        if _snapshot_one_run(run=run, ctx=ctx, threshold=threshold):
            created += 1

    return Str(
        value=(
            f"{SNAPSHOT_CONVERSATIONS_TOOL_NAME}: "
            f"scanned={scanned}, parsed={parsed}, created={created}, "
            f"skipped_invalid={skipped_invalid}, skipped_agent={skipped_agent}"
        ),
        truncation=NO_MESSAGE,
    )


__all__ = ["SnapshotConversationsContext", "SnapshotMode", "snapshot_conversations"]
