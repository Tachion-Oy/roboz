from roboz.deployment import (
    Capability,
)
from pathlib import Path

from roboz.shed.agents import librarian, orchestrator
from roboz.shed.capabilities import (
    ArtifactRetention,
    ConversationSnapshots,
    Filesystem,
    MaintenanceCadence,
    MemoryConsolidation,
    Pdf,
    Stop,
)
from roboz.shed.sandbox import Sandbox
from roboz.models import Empty, Message, Str
from roboz import tool
from roboz.llm import MockLLMEndpoint
from roboz.runtime import PersistenceSink, RunLifecycleEvent


def test_role_constructors_own_their_builtin_capabilities(tmp_path: Path):
    sandbox = Sandbox(tmp_path)
    sandbox.configure_scope("project")
    endpoint = MockLLMEndpoint([])
    orchestrator_definition = orchestrator(sandbox, agent_endpoint=endpoint)
    librarian_definition = librarian(sandbox, {"orchestrator"}, agent_endpoint=endpoint)
    assert orchestrator_definition.sandbox is sandbox
    assert not hasattr(orchestrator_definition, "permissions")

    assert [
        type(capability) for capability in orchestrator_definition.capabilities
    ] == [
        Stop,
        Filesystem,
        Pdf,
    ]
    assert [type(capability) for capability in librarian_definition.capabilities] == [
        ConversationSnapshots,
        MemoryConsolidation,
        ArtifactRetention,
        MaintenanceCadence,
    ]
    retention = librarian_definition.capabilities[2]
    assert isinstance(retention, ArtifactRetention)
    assert retention.max_log_files == 500


def test_librarian_runs_added_capabilities_in_order_before_maintenance(tmp_path: Path):
    class Extra(Capability):
        def build(self, agent, pipe):
            @tool(default=True)
            def work(input: Empty, messages: list[Message]) -> Empty:
                return Empty()

            return (work.copy(name=self.name),)

    sandbox = Sandbox(tmp_path, scope="project")
    definition = librarian(
        sandbox,
        {"orchestrator"},
        agent_endpoint=MockLLMEndpoint([]),
        additional_capabilities=(Extra(name="collect"), Extra(name="archive")),
    )
    agent, _ = definition.build()
    assert [step.name for step in agent.default_tools[:3]] == [
        "collect",
        "archive",
        "snapshot_conversations",
    ]


def test_librarian_changes_only_log_retention(tmp_path: Path):
    definition = librarian(
        Sandbox(tmp_path, scope="project"),
        {"orchestrator"},
        agent_endpoint=MockLLMEndpoint([]),
        max_log_files=2_000,
    )
    (retention,) = (
        c for c in definition.capabilities if isinstance(c, ArtifactRetention)
    )
    assert retention.max_log_files == 2_000
    assert retention.max_snapshot_files == 100
    assert retention.max_memory_files == 10


def test_dependency_inspection_can_use_an_independent_sandbox(tmp_path: Path):
    original = Sandbox(tmp_path / "live", projects="jobs", scope="one")
    probe = original.copy(root=tmp_path / "inspection")
    probe.configure_scope("two")
    definition = orchestrator(probe, agent_endpoint=MockLLMEndpoint([]))

    definition.external_dependencies()

    assert original.project == tmp_path / "live/jobs/one"
    assert probe.project == tmp_path / "inspection/jobs/two"
    assert not list(tmp_path.iterdir())


def test_orchestrator_uses_injected_capabilities_and_pipe(tmp_path: Path):
    seen = []
    pipes = []

    @tool
    def custom(input: Empty, messages: list[Message]) -> Str:
        seen.append(True)
        return Str(value="custom result")

    class CustomCapability(Capability):
        def __init__(self):
            super().__init__(name="custom_capability")

        @property
        def required_attributes(self):
            return {}

        def build(self, agent, pipe):
            pipes.append(pipe)
            return (custom,)

    events = []
    sandbox = Sandbox(tmp_path)
    sandbox.configure_scope("project")
    definition = orchestrator(
        sandbox,
        agent_endpoint=MockLLMEndpoint(
            [
                {"action": "custom", "rationale": "test extension"},
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        ),
    )
    definition.add_capabilities(CustomCapability())
    agent, _ = definition.build(
        event_sinks=(
            events.append,
            PersistenceSink.for_path(tmp_path / "logs"),
        )
    )
    result, _ = agent.invoke()
    assert result.value == "ok"
    assert seen == [True]
    assert pipes == [agent.pipe]
    assert any(
        isinstance(event, RunLifecycleEvent) and event.kind == "stopped"
        for event in events
    )
