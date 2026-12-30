"""Shed factories retain the concrete context and field types callers supply."""

from pathlib import Path
from typing import assert_type

from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.models import ApplyPatch, GuardFilesResult, ParseError, CommandReady
from roboz.shed.tools import (
    CompactionContext,
    ConsolidateMemoryContext,
    FileCommandExecutionContext,
    FilesystemContext,
    PurgeFilesContext,
    SleepContext,
    SnapshotConversationsContext,
    StopWhenWatchedAgentsInactiveContext,
    get_apply_patch,
    get_run_file_command,
    consolidate_memory,
    purge_files,
    sleep,
    snapshot_conversations,
    stop_when_watched_agents_inactive,
)
from roboz.shed.tools.apply_patch import apply_patch, execute_apply_patch_replace
from roboz.shed.tools.compactification import (
    CompactifyStatus,
    compactify_messages_when_needed,
)
from roboz.shed.tools.guard import operation_guard
from roboz.shed.tools.sleep import SleepFor
from roboz.shed.tools.cli_commands.contracts import CommandExecution
from roboz.shed.tools.cli_commands.execute import execute_file_command
from roboz.shed.tools.types import ResolvedFileCommand
from roboz.models import All, Stop, Str
from roboz import Factory, Tool
from roboz.dependencies import ExternalDependency
from roboz.models.truncation import TruncationSpec

assert_type(apply_patch, Factory[ApplyPatch, ResolvedFileCommand | ParseError, Path])
assert_type(execute_apply_patch_replace, Factory[GuardFilesResult, Str, TruncationSpec])
assert_type(
    operation_guard, Factory[ResolvedFileCommand, GuardFilesResult, FilesystemContext]
)
assert_type(
    execute_file_command,
    Factory[GuardFilesResult[CommandExecution, CommandReady], Str | CommandExecution, FileCommandExecutionContext],
)
assert_type(
    compactify_messages_when_needed, Factory[All, CompactifyStatus, CompactionContext]
)
assert_type(snapshot_conversations, Factory[All, Str, SnapshotConversationsContext])
assert_type(consolidate_memory, Factory[All, Str, ConsolidateMemoryContext])
assert_type(purge_files, Factory[All, Str, PurgeFilesContext])
assert_type(sleep, Factory[SleepFor, Str, SleepContext])
assert_type(
    stop_when_watched_agents_inactive,
    Factory[All, Str | Stop, StopWhenWatchedAgentsInactiveContext],
)


def bind_file_tools(ctx: FilesystemContext) -> None:
    assert_type(get_run_file_command(ctx, cli_skill_name="cli"), list[Tool])
    assert_type(get_apply_patch(ctx, file_editing_skill_name="edits"), list[Tool])


def bind(context: FileCommandExecutionContext) -> None:
    assert_type(context.permissions, PermissionPolicy)
    assert_type(
        context.commands.external_dependencies(), tuple[ExternalDependency, ...]
    )
    assert_type(
        execute_file_command(context), Tool[GuardFilesResult[CommandExecution, CommandReady], Str | CommandExecution]
    )
