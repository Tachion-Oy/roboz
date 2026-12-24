from roboz.deployment import (
    Capability,
    DeployableAgent,
    RequiredAttributes,
    SkillLoading,
)
import pickle
from copy import copy, deepcopy
from collections.abc import Mapping

import pytest

from roboz.agent import AgentMode
from roboz.models import Empty, Message, Str
from roboz import Skill, tool
from roboz.tools import stop
from roboz.llm import MockLLMEndpoint
from roboz.runtime import RuntimeEvent
from roboz.runtime.io import bind_api_user_io, reset_api_user_io

default_stop = stop.copy()
default_stop.default = True


class _Returns(Capability):
    """Test capability whose build() returns the one value it was given."""

    def __init__(self, *, value, **settings):
        super().__init__(**settings)
        self.value = value

    def build(self, agent, pipe):
        return (self.value,)


class _ConfiguredCapability(Capability):
    def __init__(self):
        super().__init__(name="configured_capability")

    @property
    def required_attributes(self) -> RequiredAttributes:
        return {"setting": str}

    def build(self, agent, pipe):
        return (stop,)


def _definition(
    name: str,
    *,
    capabilities=(),
    nested_agents=(),
    background_agents=(),
) -> DeployableAgent:
    definition = DeployableAgent(
        name=name,
        mode=AgentMode.DETERMINISTIC,
        capabilities=(
            capabilities
            if capabilities
            else (_Returns(name="stop", value=default_stop),)
        ),
        nested_agents=nested_agents,
        background_agents=background_agents,
    )
    return definition


def test_build_and_default_order_across_capabilities_before_model_prompt():
    builds = []
    events = []

    @tool(default=True)
    def step(input: Empty, messages: list[Message]) -> Empty:
        return Empty()

    class Pair(Capability):
        def build(self, agent, pipe):
            builds.append(self.name)
            return (step.copy(name=f"{self.name}_z"), step.copy(name=f"{self.name}_a"))

    definition = DeployableAgent(
        name="ordered",
        system_prompt="Run the defaults and stop.",
        capabilities=(
            Pair(name="second"),
            _Returns(name="stop", value=stop),
            Pair(name="first"),
        ),
    )
    definition.set_agent_endpoint(
        MockLLMEndpoint([{"action": "stop", "rationale": "done", "value": "ok"}])
    )
    agent, _ = definition.build(event_sinks=[events.append])
    agent.invoke()

    assert builds == ["second", "first"]
    assert [
        event.data["tool"]
        for event in events
        if isinstance(event, RuntimeEvent)
        and event.category == "tool"
        and event.kind == "started"
    ] == ["second_z", "second_a", "first_z", "first_a", "prompt_llm", "stop"]


def test_build_preserves_loading_scheduling_and_chain_identity():
    calls = []
    built_pipes = []
    received_agents = []

    class ScheduledChain(Capability):
        def __init__(self):
            super().__init__(name="chain")

        @property
        def required_attributes(self) -> Mapping:
            return {}

        def build(self, agent, pipe):
            built_pipes.append(pipe)
            received_agents.append(agent)

            @tool(default=True)
            def begin(input: Empty, messages: list[Message]) -> Str:
                calls.append("default")
                return Str(value="handoff")

            @tool(chained_to=begin)
            def finish(input: Str, messages: list[Message]) -> Empty:
                calls.append(input.value)
                return Empty()

            return ([begin, finish],)

    definition = DeployableAgent(
        name="test",
        system_prompt="Exercise the capabilities.",
        capabilities=(
            _Returns(name="stop", value=stop),
            ScheduledChain(),
            _Returns(
                name="research",
                loading=SkillLoading.ON_DEMAND,
                value=Skill(
                    name="research",
                    description="Research instructions.",
                    instructions="ON_DEMAND_MARKER",
                ),
            ),
            _Returns(
                name="orientation",
                loading=SkillLoading.AUTOMATIC,
                value=Skill(
                    name="orientation",
                    description="Orientation.",
                    instructions="AUTO_LOADED_MARKER",
                ),
            ),
        ),
    )
    definition.set_agent_endpoint(
        MockLLMEndpoint(
            [
                {"action": "research", "rationale": "load instructions"},
                {"action": "stop", "rationale": "done", "value": "ok"},
                {"action": "research", "rationale": "load instructions"},
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        )
    )

    agent, backgrounds = definition.build()
    second, second_backgrounds = definition.build()

    assert backgrounds == second_backgrounds == ()
    assert built_pipes == [agent.pipe, second.pipe]
    assert received_agents == [definition, definition]
    assert agent.pipe is not second.pipe
    assert agent.default_tools[0] is not second.default_tools[0]
    assert agent.tools[2].chained_to[0] is agent.default_tools[0]
    result, messages = agent.invoke()
    assert result.value == "ok"
    assert calls == ["default", "handoff", "default", "handoff"]
    text = "\n".join(message.content for message in messages)
    assert "AUTO_LOADED_MARKER" in text and "ON_DEMAND_MARKER" in text


def test_duplicate_names_fail_before_building_capabilities_or_sinks():
    def unexpected(_name):
        raise AssertionError("Must validate names before allocating sinks")

    root = _definition("duplicate", nested_agents=(_definition("duplicate"),))
    with pytest.raises(ValueError, match="unique"):
        root.build(event_sink_factory=unexpected)


def test_background_cycle_fails_before_build_and_in_foreground_name_queries():
    root = _definition("root")
    background = _definition("background", nested_agents=(root,))
    root.add_background_agents(background)

    with pytest.raises(ValueError, match="cycles"):
        root.agent_names(include_background=False)
    with pytest.raises(ValueError, match="cycles"):
        root.build(event_sink_factory=lambda name: pytest.fail("allocated sinks"))


def test_reusing_a_child_across_branches_is_a_duplicate_name():
    child = _definition("child")
    root = _definition("root", nested_agents=(child,), background_agents=(child,))

    with pytest.raises(ValueError, match="agent names must be unique"):
        root.validate()


@pytest.mark.parametrize("children", ["nested_agents", "background_agents"])
def test_invalid_child_additions_leave_existing_children_unchanged(children):
    existing = _definition("existing")
    root = _definition("root", **{children: (existing,)})

    with pytest.raises(TypeError, match="child definitions"):
        getattr(root, f"add_{children}")(_definition("valid"), object())

    assert getattr(root, children) == (existing,)


def test_default_tool_beside_a_skill_runs_every_cycle_and_follows_the_selection():
    calls = []

    @tool(default=True)
    def watch(input: Empty, messages: list[Message]) -> Empty:
        calls.append("watch")
        return Empty()

    class Guided(Capability):
        def build(self, agent, pipe):
            guide = Skill(name="guide", description="Guide.", instructions="Help.")
            return (guide, watch)

    definition = DeployableAgent(
        name="guided",
        system_prompt="Exercise the capabilities.",
        capabilities=(
            _Returns(name="stop", value=stop),
            Guided(name="guide", selectable=True, loading=SkillLoading.ON_DEMAND),
        ),
    )
    definition.set_agent_endpoint(
        MockLLMEndpoint(
            [
                {"action": "guide", "rationale": "load instructions"},
                {"action": "stop", "rationale": "done", "value": "ok"},
            ]
        )
    )

    agent, _ = definition.build()
    assert agent.default_tools == [watch]
    assert watch.name not in {active.name for active in agent.active_tools.values()}
    agent.invoke()
    assert calls == ["watch", "watch"]

    definition.set_capability_selection({"stop": True})
    without, _ = definition.build()
    assert without.default_tools == []


def test_one_capability_mixes_skills_callable_and_default_tools():
    callable_tool, scheduled = stop.copy(name="called"), stop.copy(name="scheduled")
    scheduled.default = True

    guide = Skill(name="guide", description="Guide.", instructions="Help.")

    class Mixed(Capability):
        def build(self, agent, pipe):
            return (guide, callable_tool, scheduled)

    agent, _ = _definition("mixed", capabilities=(Mixed(name="mixed"),)).build()

    assert agent.default_tools == [scheduled]
    assert agent.tools == [callable_tool, scheduled]


def test_a_capability_without_build_cannot_be_constructed():
    class Unfinished(Capability):
        pass

    for incomplete in (Capability, Unfinished):
        with pytest.raises(TypeError, match="abstract method 'build'"):
            incomplete(name="incomplete")


@pytest.mark.parametrize(
    "settings, error, message",
    [
        ({"name": " "}, ValueError, "capability name must be nonempty"),
        (
            {"name": "bad", "loading": "automatic"},
            TypeError,
            "loading must be a SkillLoading value",
        ),
    ],
)
def test_invalid_settings_are_rejected_at_construction(settings, error, message):
    with pytest.raises(error, match=message):
        _Returns(value=stop, **settings)


def test_a_subclass_cannot_overwrite_a_setting():
    class Clashing(Capability):
        def __init__(self):
            super().__init__(name="clashing")
            self.name = "other"

        def build(self, agent, pipe):
            return ()

    with pytest.raises(AttributeError, match="name"):
        Clashing()


def test_builder_returning_no_values_still_configures_the_runtime_pipe():
    events = []

    class ConfigurePipe(Capability):
        def build(self, agent, pipe):
            pipe.add_sink(events.append)
            return ()

    definition = _definition(
        "configured",
        capabilities=(
            ConfigurePipe(name="configure_pipe"),
            _Returns(name="stop", value=default_stop),
        ),
    )
    runtime, _ = definition.build()

    assert events.append in runtime.pipe.event_sinks
    assert runtime.default_tools == [default_stop]


def test_build_returns_fresh_nested_background_handles():
    nested = _definition("nested")
    background = _definition("background", background_agents=(nested,))
    child = _definition("child", background_agents=(background,))
    root = _definition(
        "root",
        capabilities=(_Returns(name="stop", value=default_stop),),
        nested_agents=(child,),
        background_agents=(_definition("other"),),
    )

    agent, backgrounds = root.build()
    second, fresh_backgrounds = root.build()

    assert agent.name == "root"
    assert [item.name for item in backgrounds] == ["background", "nested", "other"]
    assert agent.pipe is not second.pipe
    for first, fresh in zip(backgrounds, fresh_backgrounds, strict=True):
        assert first.pipe is not fresh.pipe


def test_each_capability_receives_its_owning_agent():
    received = []

    class Feature(Capability):
        def __init__(self):
            super().__init__(name="feature")

        @property
        def required_attributes(self):
            return {}

        def build(self, agent, pipe):
            received.append((agent, pipe))
            return (stop,)

    child = DeployableAgent(
        name="child",
        system_prompt="Complete the task.",
        capabilities=(Feature(),),
    )
    child.set_agent_endpoint(MockLLMEndpoint([]))
    parent = DeployableAgent(
        name="parent",
        system_prompt="Delegate the task.",
        capabilities=(Feature(),),
        nested_agents=(child,),
    )
    parent.set_agent_endpoint(MockLLMEndpoint([]))

    runtime, _ = parent.build()

    assert received[0] == (parent, runtime.pipe)
    assert received[1][0] is child
    assert received[1][1] is not runtime.pipe


def test_incomplete_configuration_can_be_completed_later():
    definition = _definition("configurable", capabilities=(_ConfiguredCapability(),))

    with pytest.raises(ValueError, match="setting.*missing"):
        definition.validate()

    definition.set_attributes(setting="configured")
    definition.validate()


def test_configuration_can_be_copied_and_unpickled():
    definition = DeployableAgent(name="copyable", mode=AgentMode.DETERMINISTIC)
    definition.set_attributes(setting="configured")
    definition.set_capability_selection({})

    restored_definitions = (
        copy(definition),
        deepcopy(definition),
        pickle.loads(pickle.dumps(definition)),
    )

    for restored in restored_definitions:
        assert restored is not definition
        assert restored.setting == "configured"
        assert restored.mode is AgentMode.DETERMINISTIC
        assert restored.capability_selection == {}
        restored.set_capability_selection(None)
        assert definition.capability_selection == {}


def test_build_uses_updated_configuration():
    definition = _definition("original")
    endpoint = MockLLMEndpoint([])

    definition.name = "updated"
    definition.description = "Updated description."
    definition.system_prompt = "Use the updated configuration."
    definition.mode = AgentMode.AUTONOMOUS
    definition.automatic_tool_prompt = False
    definition.agent_endpoint = endpoint
    definition.initial_messages = ("Updated context.",)

    agent, _ = definition.build()

    assert agent.name == "updated"
    assert agent.description == "Updated description."
    assert agent.system_prompt == "Use the updated configuration."
    assert agent.mode is AgentMode.AUTONOMOUS
    assert agent.automatic_tool_prompt is False
    assert agent.agent_endpoint is endpoint
    assert agent.initial_messages == ("Updated context.",)


def test_agent_modes_are_string_valued_enums():
    assert [(mode.name, mode.value) for mode in AgentMode] == [
        ("DETERMINISTIC", "deterministic"),
        ("STEERABLE", "steerable"),
        ("AUTONOMOUS", "autonomous"),
    ]
    assert all(isinstance(mode, str) for mode in AgentMode)
    assert AgentMode.DETERMINISTIC.allows_user_interaction
    assert AgentMode.STEERABLE.allows_user_interaction
    assert not AgentMode.AUTONOMOUS.allows_user_interaction


@pytest.mark.parametrize("mode", list(AgentMode))
def test_build_preserves_agent_mode(mode: AgentMode):
    capability = (
        _Returns(name="stop", value=default_stop)
        if mode is AgentMode.DETERMINISTIC
        else _Returns(name="stop", value=stop)
    )
    definition = DeployableAgent(
        name=f"{mode}_agent",
        mode=mode,
        system_prompt=(
            "Complete the task." if mode is not AgentMode.DETERMINISTIC else ""
        ),
        capabilities=(capability,),
    )
    if mode is not AgentMode.DETERMINISTIC:
        definition.set_agent_endpoint(MockLLMEndpoint([]))

    agent, _ = definition.build()

    assert agent.mode is mode
    assert (agent.prompt_user_tool is None) is (mode is AgentMode.AUTONOMOUS)


def test_nested_agent_binds_its_own_mode_inside_autonomous_parent(monkeypatch, capsys):
    child = DeployableAgent(
        name="steerable_child",
        mode=AgentMode.STEERABLE,
        system_prompt="Ask once, then stop.",
        capabilities=(_Returns(name="stop", value=stop),),
    )
    child.set_agent_endpoint(
        MockLLMEndpoint(
            [
                {
                    "action": "prompt_user",
                    "rationale": "ask",
                    "value": "question",
                },
                {"action": "stop", "rationale": "done", "value": "child done"},
            ]
        )
    )
    parent = DeployableAgent(
        name="autonomous_parent",
        mode=AgentMode.AUTONOMOUS,
        system_prompt="Delegate, then stop.",
        capabilities=(_Returns(name="stop", value=stop),),
        nested_agents=(child,),
    )
    parent.set_agent_endpoint(
        MockLLMEndpoint(
            [
                {"action": "steerable_child", "rationale": "delegate"},
                {"action": "stop", "rationale": "done", "value": "parent done"},
            ]
        )
    )
    from roboz.runtime import io

    monkeypatch.setattr(io.sys.stdin, "readline", lambda: "answer\n")

    agent, _ = parent.build()
    result, _ = agent.invoke()

    assert result.value == "parent done"
    assert "question" in capsys.readouterr().out


def test_validation_aggregates_missing_none_and_wrong_types_across_graph():
    missing = _definition("missing", capabilities=(_ConfiguredCapability(),))
    none = _definition("none", capabilities=(_ConfiguredCapability(),))
    none.set_attributes(setting=None)
    wrong = _definition("wrong", capabilities=(_ConfiguredCapability(),))
    wrong.set_attributes(setting=42)
    root = _definition(
        "root", nested_agents=(missing, none), background_agents=(wrong,)
    )

    with pytest.raises(ValueError) as raised:
        root.validate()

    message = str(raised.value)
    assert "agent 'missing', capability _ConfiguredCapability" in message
    assert "setting' must be str; it is missing" in message
    assert "agent 'none', capability _ConfiguredCapability" in message
    assert "setting' must be str; it is None" in message
    assert "agent 'wrong', capability _ConfiguredCapability" in message
    assert "setting' must be str; got int" in message


def test_capabilities_and_child_views_cannot_be_replaced_or_cleared():
    built_in = _Returns(name="empty", value=())
    extension = _Returns(name="stop", value=stop)
    child = _definition("child")
    background = _definition("background")
    definition = _definition("root", capabilities=(built_in,))

    definition.add_capabilities(extension)
    definition.add_nested_agents(child)
    definition.add_background_agents(background)

    assert definition.capabilities == (built_in, extension)
    assert definition.nested_agents == (child,)
    assert definition.background_agents == (background,)
    for attribute in (
        "capabilities",
        "nested_agents",
        "background_agents",
    ):
        with pytest.raises(AttributeError):
            setattr(definition, attribute, ())


@pytest.mark.parametrize(
    "name",
    ["name", "agent_endpoint", "capabilities", "build", "_attributes"],
)
def test_capability_attributes_cannot_overwrite_agent_structure(name):
    definition = _definition("protected")
    with pytest.raises(ValueError, match="cannot overwrite"):
        definition.set_attributes(**{name: object()})


def test_valid_falsey_capability_attributes_are_accepted():
    class FalseyCapability(Capability):
        def __init__(self):
            super().__init__(name="falsey_capability")

        @property
        def required_attributes(self):
            return {"items": list, "enabled": bool, "count": int}

        def build(self, agent, pipe):
            return ((),)

    definition = _definition("falsey", capabilities=(FalseyCapability(),))
    definition.set_attributes(items=[], enabled=False, count=0)
    definition.validate()


WAIT_FOR_USER = dict(action="prompt_user", rationale="", value="waiting")
STOP = dict(action="stop", rationale="", value="done")


class _Rebuilds(Capability):
    """Test capability whose build() makes fresh values each time, as real ones do."""

    def __init__(self, *, make, **settings):
        super().__init__(**settings)
        self.make = make

    def build(self, agent, pipe):
        return self.make()


def _recording(name: str, log: list[str], default: bool = False):
    @tool(default=default)
    def recording(input: Empty, messages: list[Message]) -> Str:
        log.append(name)
        return Str(value=name)

    recording.name = name
    return recording


@pytest.fixture
def changing_run():
    """Factory: a built agent whose user applies one round of selections at each wait."""
    tokens = []

    def build(script: list[dict], capability: Capability, rounds: list[list[dict]]):
        definition = DeployableAgent(
            name="changing",
            system_prompt="Exercise the capabilities.",
            capabilities=(_Returns(name="stop", value=stop), capability),
        )
        definition.set_agent_endpoint(MockLLMEndpoint(script))
        definition.set_capability_selection({"stop": True})
        agent, _ = definition.build()

        class User:
            def request_input(self, message, timeout=None, *, accepts_images=False):
                if rounds:
                    for selection in rounds.pop(0):
                        definition.queue_capability_selection(agent, selection)
                return Str(value="changed")

            def notify(self, message: str) -> None:
                pass

        tokens.append(bind_api_user_io(User()))
        return definition, agent

    yield build

    for token in reversed(tokens):
        reset_api_user_io(token)


ON = {"stop": True, "extra": True}
OFF = {"stop": True}


def test_queued_tool_capability_is_callable_and_switches_off(changing_run):
    log: list[str] = []
    call = dict(action="extra", rationale="")
    _, agent = changing_run(
        [WAIT_FOR_USER, call, WAIT_FOR_USER, call, STOP],
        _Rebuilds(name="extra", selectable=True, make=lambda: (_recording("extra", log),)),
        [[ON], [OFF]],
    )

    _, messages = agent.invoke()

    assert log == ["extra"]
    assert any("`extra` is no longer available" in m.content for m in messages)


def test_queued_chain_capability_changed_three_times_in_one_wait_fires_once(
    changing_run,
):
    log: list[str] = []

    def chain():
        root = _recording("extra", log)

        @tool(chained_to=root)
        def follow(input: Str, messages: list[Message]) -> Str:
            log.append("follow")
            return input

        return ([root, follow],)

    _, agent = changing_run(
        [WAIT_FOR_USER, dict(action="extra", rationale=""), STOP],
        _Rebuilds(name="extra", selectable=True, make=chain),
        [[ON, OFF, ON]],
    )

    agent.invoke()

    assert log == ["extra", "follow"]
    assert len(agent.passive_tools) == 1


def test_queued_default_tool_capability_runs_uncalled_and_switches_off(changing_run):
    log: list[str] = []
    _, agent = changing_run(
        [WAIT_FOR_USER, WAIT_FOR_USER, STOP],
        _Rebuilds(
            name="extra",
            selectable=True,
            make=lambda: (_recording("extra", log, default=True),),
        ),
        [[ON], [OFF]],
    )

    agent.invoke()

    assert log == ["extra"]
    assert "extra" not in {t.name for t in agent.active_tools.values()}


def test_queued_default_chain_switches_on_off_and_on_again(changing_run):
    log: list[str] = []

    def chain():
        root = _recording("extra", log, default=True)

        @tool(chained_to=root)
        def follow(input: Str, messages: list[Message]) -> Str:
            log.append("follow")
            return input

        return ((follow, root),)

    _, agent = changing_run(
        [WAIT_FOR_USER, WAIT_FOR_USER, WAIT_FOR_USER, STOP],
        _Rebuilds(name="extra", selectable=True, make=chain),
        [[ON], [OFF], [ON]],
    )

    agent.invoke()

    assert log == ["extra", "follow", "extra", "follow"]
    assert [t.name for t in agent.default_tools] == ["extra"]


def _skill_with_a_default_tool(log: list[str]) -> Capability:
    def guided():
        guide = Skill(name="extra", description="Guide.", instructions="Help.")
        return (guide, _recording("notes", log, default=True))

    return _Rebuilds(
        name="extra", selectable=True, loading=SkillLoading.ON_DEMAND, make=guided
    )


def test_queued_skill_brings_its_default_tool_changed_three_times_in_one_wait(
    changing_run,
):
    log: list[str] = []
    _, agent = changing_run(
        [WAIT_FOR_USER, dict(action="extra", rationale=""), STOP],
        _skill_with_a_default_tool(log),
        [[ON, OFF, ON]],
    )

    out, _ = agent.invoke()

    assert out.value == "done"
    assert log == ["notes", "notes"]
    assert [t.name for t in agent.default_tools] == ["notes"]
    assert agent.loaded_from_queue == ["extra"]


def test_switched_off_skill_stops_its_default_tool(changing_run):
    log: list[str] = []
    _, agent = changing_run(
        [WAIT_FOR_USER, WAIT_FOR_USER, STOP],
        _skill_with_a_default_tool(log),
        [[ON], [OFF]],
    )

    agent.invoke()

    assert log == ["notes"]


def _chain_returned_tool_by_tool():
    root = _recording("extra", [])

    @tool(chained_to=root)
    def follow(input: Str, messages: list[Message]) -> Str:
        return input

    return (root, follow)


def test_build_refuses_a_chained_tool_returned_apart_from_its_chain():
    definition = DeployableAgent(
        name="refusing",
        system_prompt="Exercise the capabilities.",
        capabilities=(_Rebuilds(name="extra", make=_chain_returned_tool_by_tool),),
    )
    definition.set_agent_endpoint(MockLLMEndpoint([]))

    with pytest.raises(ValueError, match="capability 'extra'"):
        definition.build()


@pytest.mark.parametrize(
    "capability, selection, error",
    [
        (
            _Rebuilds(name="extra", selectable=True, make=lambda: (stop.copy(),)),
            {"stop": True, "missing": True},
            "unknown capability",
        ),
        (
            _Rebuilds(name="extra", selectable=True, make=lambda: 1 / 0),
            ON,
            "division by zero",
        ),
        (
            _Rebuilds(
                name="extra", selectable=True, make=_chain_returned_tool_by_tool
            ),
            ON,
            "capability 'extra'",
        ),
    ],
)
def test_refused_selection_queues_nothing_and_keeps_the_previous_one(
    changing_run, capability, selection, error
):
    definition, agent = changing_run([], capability, [])

    with pytest.raises((ValueError, ZeroDivisionError), match=error):
        definition.queue_capability_selection(agent, selection)

    assert agent.tool_queue.empty()
    assert definition.resolve_capabilities()["extra"] is False


def test_build_binds_inspect_self_to_every_agent():
    definition = DeployableAgent(
        name="inspecting",
        system_prompt="Exercise the capabilities.",
        capabilities=(_Returns(name="stop", value=stop),),
        background_agents=(_definition("watcher"),),
    )
    definition.set_agent_endpoint(MockLLMEndpoint([]))

    agent, (watcher,) = definition.build()

    for built in (agent, watcher):
        assert "inspect_self" in {active.name for active in built.active_tools.values()}
    assert agent.external_dependencies() == ()
