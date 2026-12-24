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


def test_dependency_inspection_can_use_an_independent_sandbox(tmp_path: Path):
    original = Sandbox(tmp_path / "live", projects="jobs", scope="one")
    probe = original.copy(root=tmp_path / "inspection")
    probe.configure_scope("two")
    definition = orchestrator(probe, agent_endpoint=MockLLMEndpoint([]))

    definition.external_dependencies()

    assert original.project_dir() == tmp_path / "live/jobs/one"
    assert probe.project_dir() == tmp_path / "inspection/jobs/two"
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
