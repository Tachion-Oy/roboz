from dataclasses import dataclass
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from roboz.agent.background_agent import BackgroundAgentContext, run_background_agent
from roboz.agent.core import Agent
from roboz.agent.nested_agent import run_nested_agent
from roboz.llm.endpoints import LLMEndpoint, MockLLMEndpoint
from roboz.models import Empty, Message
from roboz.skill.core import Skill
from roboz.tooling.decorators import factory
from roboz.dependencies import ExecutableDependency, ExternalDependency


@factory
def uses_executable(
    input: Empty, messages: list[Message], ctx: ExecutableDependency
) -> Empty:
    return input


def _bound(name: str):
    return uses_executable(ExecutableDependency(name)).copy(name=f"use_{name}")


def _agent(*, endpoint=None) -> Agent:
    active = _bound("active")
    passive = _bound("passive").copy(chained_to=active)
    default = _bound("default")
    default.default = True
    skill = Skill(
        name="lazy_skill",
        description="lazy",
        instructions="lazy",
        tools=[_bound("skill")],
    )
    return Agent(
        name="dependency_agent",
        system_prompt="Use dependencies.",
        tools=[active, passive, default],
        skills=[skill],
        agent_endpoint=endpoint
        or LLMEndpoint(
            client=SimpleNamespace(models=object(), chat=object(), close=lambda: None),
            api_name="test",
            model_name="agent-model",
        ),
    )


def _ids(agent: Agent, *, include_lazy_skills: bool = True) -> set[str]:
    return {
        dependency.dependency_id
        for dependency in agent.external_dependencies(
            include_lazy_skills=include_lazy_skills
        )
    }


def test_agent_dependency_view_covers_complete_tool_graph() -> None:
    agent = _agent()

    assert _ids(agent) == {
        "model:test:agent-model",
        "executable:active",
        "executable:passive",
        "executable:default",
        "executable:skill",
    }
    assert _ids(agent, include_lazy_skills=False) == {
        "model:test:agent-model",
        "executable:active",
        "executable:passive",
        "executable:default",
    }
    assert agent._prompt_llm_tool is not None
    assert agent._prompt_llm_tool.external_dependencies()[0].dependency_id == (
        "model:test:agent-model"
    )


def test_agent_info_lists_external_dependency_ids_and_kinds() -> None:
    agent = _agent()
    agent.default_tools.append(_bound("default"))
    output = StringIO()

    agent._show_tools(Console(file=output, width=240, color_system=None))

    rows = output.getvalue().splitlines()

    def row_containing(value: str) -> str:
        return next(row for row in rows if value in row)

    assert "External Dependencies" in output.getvalue()
    assert "model:test:agent-model (model_endpoint)" in row_containing("prompt_llm")
    assert "executable:active (executable)" in row_containing("use_active")
    assert "executable:passive (executable)" in row_containing("use_passive")
    default_row = row_containing("use_default, use_default")
    assert default_row.count("executable:default (executable)") == 1


def test_agent_info_uses_placeholder_for_tools_without_dependencies() -> None:
    agent = _agent(endpoint=MockLLMEndpoint(responses=[]))
    output = StringIO()

    agent._show_tools(Console(file=output, width=240, color_system=None))

    prompt_row = next(
        row for row in output.getvalue().splitlines() if "prompt_llm" in row
    )
    assert prompt_row.split("│")[-2].strip() == "-"


def test_dynamic_tools_update_agent_dependency_view() -> None:
    agent = _agent()

    agent.add(tools=[_bound("dynamic")])

    assert "executable:dynamic" in _ids(agent)


def test_mock_endpoint_does_not_add_an_external_dependency() -> None:
    agent = _agent(endpoint=MockLLMEndpoint(responses=[]))

    assert not any(dependency_id.startswith("model:") for dependency_id in _ids(agent))


def test_callable_endpoint_is_rejected() -> None:
    with pytest.raises(TypeError, match="agent_endpoint"):
        _agent(endpoint=lambda: MockLLMEndpoint(responses=[]))


def test_agent_wrappers_derive_live_child_tool_graph() -> None:
    child = _agent()
    expected = _ids(child)

    ctx = child
    nested = ChildContext(child=child)
    assert {d.dependency_id for d in ctx.external_dependencies()} == expected
    nested_agent_tool = run_nested_agent(ctx)
    background_tool = run_background_agent(BackgroundAgentContext(agent=child))
    copied_nested_agent_tool = nested_agent_tool.copy()
    nested_tool = uses_child(nested)
    parent = Agent(
        name="parent",
        system_prompt="Use the child.",
        tools=[nested_agent_tool],
        agent_endpoint=MockLLMEndpoint(responses=[]),
    )

    assert {
        dependency.dependency_id for dependency in nested_agent_tool.external_dependencies()
    } == expected
    assert {
        dependency.dependency_id
        for dependency in background_tool.external_dependencies()
    } == expected

    child.add(tools=[_bound("added_after_wrapping")])
    updated = expected | {"executable:added_after_wrapping"}

    assert {d.dependency_id for d in ctx.external_dependencies()} == updated
    assert {d.dependency_id for d in nested.external_dependencies()} == updated
    assert _ids(parent) == updated
    for wrapper in (nested_agent_tool, background_tool, copied_nested_agent_tool, nested_tool):
        assert {
            dependency.dependency_id for dependency in wrapper.external_dependencies()
        } == updated


@dataclass(frozen=True, kw_only=True)
class ChildContext:
    child: Agent

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        return self.child.external_dependencies()


@factory
def uses_child(input: Empty, messages: list[Message], ctx: ChildContext) -> Empty:
    return input


@pytest.mark.parametrize("invalid", [ExecutableDependency("python"), object()])
def test_agent_rejects_resources_that_are_not_chat_endpoints(invalid):
    with pytest.raises(TypeError, match="agent_endpoint"):
        _agent(endpoint=invalid)
