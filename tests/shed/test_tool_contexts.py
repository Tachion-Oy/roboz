"""Concrete tool contexts retain resource identities without external work."""

from types import SimpleNamespace

import pytest

from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import (
    CompactionContext,
    ConsolidateMemoryContext,
    ExecutableCommandCatalog,
    FileCommandExecutionContext,
    PurgeFilesContext,
    SleepContext,
    SnapshotConversationsContext,
    StopWhenWatchedAgentsInactiveContext,
    consolidate_memory,
    purge_files,
    sleep,
    snapshot_conversations,
    stop_when_watched_agents_inactive,
)
from roboz.shed.tools.apply_patch import apply_patch, execute_apply_patch_replace
from roboz.shed.tools.compactification import compactify_messages_when_needed
from roboz.shed.tools.cli_commands.execute import execute_file_command
from roboz.shed.tools.truncation import default_cli_truncation
from roboz.models import All, Stop, Str
from roboz.models._serialization import get_finalized_message
from roboz.dependencies import ExecutableDependency
from roboz.llm import LLMEndpoint
from roboz.runtime import EventPipe


def _endpoint():
    def forbidden(*args, **kwargs):
        pytest.fail("inspection or idle maintenance accessed the endpoint client")

    return LLMEndpoint(
        api_name="test",
        model_name="summary",
        client=SimpleNamespace(
            models=SimpleNamespace(list=forbidden),
            chat=SimpleNamespace(completions=SimpleNamespace(create=forbidden)),
            close=forbidden,
            materialize=forbidden,
        ),
    )


def test_command_context_reports_exact_resources_without_resolving_them(tmp_path):
    class Unresolved(ExecutableDependency):
        def resolve(self):
            pytest.fail("inspection resolved an executable")

    resource = Unresolved("unavailable-program")
    catalog = ExecutableCommandCatalog({resource.executable: resource})
    context = FileCommandExecutionContext(
        permissions=PermissionPolicy(base=tmp_path),
        commands=catalog,
        truncation=default_cli_truncation(),
    )
    bound = execute_file_command(context)
    assert bound.external_dependencies() == (resource,)
    assert bound.external_dependencies()[0] is resource
    assert bound.copy().external_dependencies()[0] is resource


def test_summary_contexts_report_the_endpoint_and_idle_calls_leave_it_unused(tmp_path):
    endpoint = _endpoint()
    absent = tmp_path / "absent"
    shared = dict(
        endpoint=endpoint,
        conversation_root=absent / "logs",
        snapshot_root=absent / "snapshots",
        memory_root=absent / "memory",
        agent_names={"worker"},
        max_chars=1000,
    )
    contexts = (
        (
            snapshot_conversations,
            SnapshotConversationsContext(**shared, token_growth_threshold=10),
        ),
        (
            consolidate_memory,
            ConsolidateMemoryContext(
                **shared, min_pending_snapshots=3, max_pending_age_seconds=100
            ),
        ),
        (
            compactify_messages_when_needed,
            CompactionContext(
                endpoint=endpoint,
                threshold_percent=80,
                system_prompt="Summarize.",
                skill_message="Continue.",
            ),
        ),
    )
    for factory, context in contexts:
        bound = factory(context)
        assert bound.external_dependencies() == (endpoint,)
        assert bound.copy().external_dependencies()[0] is endpoint
        bound(All(), [])
    assert not absent.exists()


def test_configuration_only_contexts_report_no_external_dependencies(tmp_path):
    assert apply_patch(tmp_path).external_dependencies() == ()
    assert (
        execute_apply_patch_replace(default_cli_truncation()).external_dependencies()
        == ()
    )
    assert (
        purge_files(
            PurgeFilesContext(folders=[], pattern="*.md", max_files=3)
        ).external_dependencies()
        == ()
    )
    context = SleepContext(pipe=EventPipe(), seconds=0)
    bound = sleep(context)
    assert bound.external_dependencies() == ()
    assert bound(All(), []).value == "sleep: slept=0.0s"
    other = SleepContext(pipe=EventPipe(), seconds=0, conversation_root=tmp_path)
    context.agent_names.add("worker")
    assert other.agent_names == set()
    assert isinstance(sleep(other)(All(), []), Str)
    idle = stop_when_watched_agents_inactive(
        StopWhenWatchedAgentsInactiveContext(
            conversation_root=tmp_path,
            agent_names={"worker"},
        )
    )
    first = idle(All(), [])
    assert isinstance(first, Str)
    assert isinstance(idle(All(), [get_finalized_message(first, idle)]), Stop)
