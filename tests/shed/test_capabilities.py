import pytest
from roboz.models import render_content
from roboz.shed.capabilities import Compactification
from roboz.shed.tools.compactification import DEFAULT_THRESHOLD_PERCENT

from roboz.agent import AgentMode
from roboz.models import All, Str
from roboz.deployment import (
    DeployableAgent,
    SkillLoading,
)
from roboz.llm import MockLLMEndpoint


@pytest.mark.parametrize("threshold", [None, 60.0])
def test_compaction_capability_preserves_tool_default_and_explicit_policy(threshold):
    capability = Compactification()
    if threshold is not None:
        capability = Compactification(threshold_percent=threshold)
    endpoint = MockLLMEndpoint([], max_context_tokens=1000)
    agent = DeployableAgent(
        system_prompt="Compact the conversation.",
        name="test",
        capabilities=(capability,),
    )
    agent.set_agent_endpoint(endpoint)
    agent, _ = agent.build()
    (tool,) = agent.default_tools
    result = tool(input=All(), messages=[])
    expected = DEFAULT_THRESHOLD_PERCENT if threshold is None else threshold
    assert result.to_compaction == str(int(1000 * expected / 100))
    assert result.compactions == 0


def test_compaction_override_uses_its_model_context_budget():
    default = MockLLMEndpoint([], max_context_tokens=1000)
    override = MockLLMEndpoint([], max_context_tokens=2000)
    agent = DeployableAgent(
        system_prompt="Compact the conversation.",
        name="test",
        capabilities=(Compactification(endpoint=override),),
    )
    agent.set_agent_endpoint(default)
    agent, _ = agent.build()
    (tool,) = agent.default_tools
    assert tool(input=All(), messages=[]).to_compaction == "1.6k"


def test_compaction_without_any_endpoint_fails_before_starting_work():
    definition = DeployableAgent(
        system_prompt="Compact the conversation.",
        name="test",
        mode=AgentMode.DETERMINISTIC,
        capabilities=(Compactification(),),
    )
    with pytest.raises(ValueError, match="agent_endpoint.*None"):
        definition.build()


def test_compaction_follows_selection_without_initializing_idle_models():
    from types import SimpleNamespace
    from roboz.llm import LLMEndpoint, LLMEndpointRoute

    def forbidden():
        pytest.fail("Idle compaction must not initialize a client")

    client = SimpleNamespace(
        chat=object(), models=object(), close=forbidden, materialize=forbidden
    )
    default = LLMEndpoint(client=client, api_name="test", model_name="default")
    first = LLMEndpoint(
        client=client, api_name="test", model_name="first", max_context_tokens=2000
    )
    second = LLMEndpoint(
        client=client, api_name="test", model_name="second", max_context_tokens=3000
    )
    selected = first
    definition = DeployableAgent(
        name="test",
        system_prompt="Compact the conversation.",
        capabilities=(Compactification(endpoint=LLMEndpointRoute(lambda: selected)),),
    )
    definition.set_agent_endpoint(default)
    agent, _ = definition.build()
    (tool,) = agent.default_tools
    assert agent.external_dependencies() == (default, first)
    assert tool(input=All(), messages=[]).to_compaction == "1.6k"
    selected = second
    assert agent.external_dependencies() == (default, second)
    assert tool(input=All(), messages=[]).to_compaction == "2.4k"


@pytest.mark.parametrize(
    ("loading", "field"),
    [(None, "auto_loaded_skills"), (SkillLoading.ON_DEMAND, "skills")],
)
def test_context_maintenance_is_a_skill_with_the_configured_threshold(loading, field):
    from roboz.shed.capabilities import ContextMaintenance

    capability = (
        ContextMaintenance(threshold_percent=60.0)
        if loading is None
        else ContextMaintenance(threshold_percent=60.0, loading=loading)
    )
    definition = DeployableAgent(
        system_prompt="Maintain the context.",
        name="test",
        capabilities=(capability,),
    )
    definition.set_agent_endpoint(MockLLMEndpoint([], max_context_tokens=1000))
    agent, _ = definition.build()
    (skill,) = getattr(agent, field)
    assert skill.name == "context_maintenance"
    assert agent.default_tools == []


def test_filesystem_requires_a_configured_sandbox(tmp_path):
    from roboz.shed.capabilities import Filesystem
    from roboz.shed.sandbox import Sandbox

    definition = DeployableAgent(
        name="files", system_prompt="Work on files.", capabilities=(Filesystem(),)
    )
    definition.set_agent_endpoint(MockLLMEndpoint([]))
    with pytest.raises(ValueError, match="sandbox"):
        definition.build()
    definition.set_attributes(sandbox=Sandbox(tmp_path))
    with pytest.raises(ValueError, match="scope is not configured"):
        definition.build()


def test_rebuilding_filesystem_preserves_each_project(tmp_path):
    import json

    from roboz.shed.agents import orchestrator
    from roboz.shed.sandbox import Sandbox

    def endpoint(own, other):
        return MockLLMEndpoint(
            [
                {
                    "action": "apply_patch",
                    "rationale": "Write own project",
                    "path": f"projects/{own}/note.txt",
                    "old_string": "",
                    "new_string": own,
                },
                {
                    "action": "apply_patch",
                    "rationale": "Attempt other project",
                    "path": f"projects/{other}/note.txt",
                    "old_string": "",
                    "new_string": "wrong",
                },
                {"action": "stop", "rationale": "Done", "value": "done"},
            ]
        )

    sandbox = Sandbox(tmp_path, scope="one")
    definition = orchestrator(sandbox, agent_endpoint=endpoint("one", "two"))
    first, _ = definition.build()
    sandbox.configure_scope("two")
    definition.set_agent_endpoint(endpoint("two", "one"))
    second, _ = definition.build()
    for agent, own in ((first, "one"), (second, "two")):
        _, messages = agent.invoke()
        outputs = [json.loads(render_content(m)) for m in messages if m.role.value == "user"]
        assert [
            output["status"]
            for output in outputs
            if output.get("caller") == "operation_guard"
        ] == ["allowed", "denied"]
        assert (sandbox.projects_dir / own / "note.txt").read_text() == own
    assert (sandbox.projects_dir / "one/note.txt").read_text() == "one"


@pytest.mark.parametrize("reply,allowed", [("yes", True), ("no", False)])
def test_filesystem_keeps_shared_write_confirmation(tmp_path, reply, allowed):
    from roboz.shed.capabilities import Filesystem, Stop
    from roboz.shed.sandbox import Sandbox
    from roboz.runtime import bind_api_user_io, reset_api_user_io

    class Replies:
        def __init__(self):
            self.prompts = []

        def request_input(self, message, timeout=None, *, accepts_images=False):
            self.prompts.append(message)
            return Str(value=reply)

        def notify(self, message):
            pytest.fail("Expected a confirmation request")

    sandbox = Sandbox(tmp_path, scope="project")
    definition = DeployableAgent(
        name="files",
        system_prompt="Edit files.",
        capabilities=(Stop(), Filesystem()),
    )
    definition.set_attributes(sandbox=sandbox)
    definition.set_agent_endpoint(
        MockLLMEndpoint(
            [
                {
                    "action": "apply_patch",
                    "rationale": "Shared write",
                    "path": "shared/note.txt",
                    "old_string": "",
                    "new_string": "shared",
                },
                {"action": "stop", "rationale": "Done", "value": "done"},
            ]
        )
    )
    agent, _ = definition.build()
    replies = Replies()
    token = bind_api_user_io(replies)
    try:
        agent.invoke()
    finally:
        reset_api_user_io(token)
    assert len(replies.prompts) == 1
    if allowed:
        assert (sandbox.shared_dir / "note.txt").read_text() == "shared"
    else:
        assert not (sandbox.shared_dir / "note.txt").exists()
