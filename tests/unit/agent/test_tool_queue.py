import pytest

from roboz.agent import Agent, OwnAgentContext, inspect_self
from roboz.llm.endpoints import MockLLMEndpoint
from roboz.models import Empty, Message, Str, ToolType
from roboz.runtime import RuntimeEvent
from roboz.runtime.io import bind_api_user_io, reset_api_user_io
from roboz.skill.core import Skill
from roboz.tooling.decorators import factory, tool
from roboz.tools import prompt_user_at_start, stop

WAIT_FOR_USER = dict(action="prompt_user", rationale="", value="waiting")
STOP = dict(action="stop", rationale="", value="done")


class HostAndUser:
    """Each time the agent waits for a reply, the host queues one round of entries; then the user replies."""

    def __init__(self, rounds: list[list[tuple]]) -> None:
        self.rounds = rounds
        self.agent: Agent

    def request_input(self, message, timeout=None, *, accepts_images=False):
        if self.rounds:
            for entry in self.rounds.pop(0):
                self.agent.tool_queue.put(entry)
        return Str(value="I changed your tools")

    def notify(self, message: str) -> None:
        pass


@pytest.fixture
def waiting_agent():
    """Factory: an agent whose host queues one of `rounds` at each wait for the user."""
    tokens = []

    def build(
        script: list[dict],
        *,
        rounds: list[list[tuple]],
        tools: tuple = (),
        skills: tuple = (),
        wait_by_default: bool = False,
    ):
        host = HostAndUser(rounds)
        tokens.append(bind_api_user_io(host))
        host.agent = Agent(
            name="queue_agent",
            tools=[*tools, stop]
            + ([prompt_user_at_start("hello")] if wait_by_default else []),
            skills=skills,
            system_prompt="prompt",
            agent_endpoint=MockLLMEndpoint(script),
        )
        return host.agent

    yield build

    for token in reversed(tokens):
        reset_api_user_io(token)


def _recording_tool(name: str, log: list[str], default: bool = False):
    @tool(default=default)
    def recording_tool(input: Empty, messages: list[Message]) -> Str:
        log.append(name)
        return Str(value=name)

    recording_tool.name = name
    return recording_tool


def _chain(log: list[str], root_name: str = "root"):
    root = _recording_tool(root_name, log)

    @tool(chained_to=root)
    def follow(input: Str, messages: list[Message]) -> Str:
        log.append("follow")
        return input

    return root, follow


def _skill(log: list[str]) -> Skill:
    return Skill(
        name="load_beta",
        description="makes beta available",
        instructions="use beta",
        tools=[_recording_tool("beta", log)],
    )


def test_tool_queued_while_waiting_is_callable_after_the_reply(waiting_agent):
    log: list[str] = []
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="beta", rationale=""), STOP],
        rounds=[[(_recording_tool("beta", log), True)]],
    )

    out, _ = agent.invoke()

    assert out.value == "done"
    assert log == ["beta"]


def test_tool_queued_during_a_default_user_prompt_reaches_the_same_cycle(
    waiting_agent,
):
    log: list[str] = []
    agent = waiting_agent(
        [dict(action="beta", rationale=""), STOP],
        rounds=[[(_recording_tool("beta", log), True)]],
        wait_by_default=True,
    )

    out, _ = agent.invoke()

    assert out.value == "done"
    assert log == ["beta"]


@pytest.mark.parametrize("as_sequence", [False, True])
def test_chained_tools_queued_without_their_chain_start_are_refused(
    waiting_agent, as_sequence
):
    _, follow = _chain([])
    agent = waiting_agent([], rounds=[])

    with pytest.raises(ValueError, match="starts their chain"):
        agent.tool_queue.put(([follow] if as_sequence else follow, True))

    assert agent.tool_queue.empty()


@pytest.mark.parametrize("method", ["put", "put_nowait"])
def test_queued_chain_cannot_follow_a_bound_default(waiting_agent, method):
    @factory
    def parent(input: Empty, messages: list[Message], ctx: None) -> Str:
        return Str(value="hello")

    @tool(chained_to=parent)
    def follow(input: Str, messages: list[Message]) -> Str:
        return input

    agent = waiting_agent([], rounds=[])
    with pytest.raises(ValueError, match="follow.*default tool 'parent'"):
        getattr(agent.tool_queue, method)(((parent(None, default=True), follow), True))
    assert agent.tool_queue.empty()


def test_skill_cannot_follow_an_already_scheduled_default(waiting_agent):
    root, follow = _chain([])
    root.default = True
    skill = _skill([]).copy(tools=[follow])
    with pytest.raises(ValueError, match="follow.*default tool 'root'"):
        waiting_agent([], rounds=[], tools=(root,), skills=(skill,))

    agent = waiting_agent([], rounds=[], tools=(root,))
    with pytest.raises(ValueError, match="follow.*default tool 'root'"):
        agent.tool_queue.put((skill, True))
    assert agent.tool_queue.empty()


def test_chain_between_two_lazy_skills_cannot_start_from_a_default(waiting_agent):
    root, follow = _chain([])
    root.default = True
    first = Skill(name="first", description="First", instructions="Start", tools=[root])
    second = _skill([]).copy(tools=[follow])
    second.depends_on = first
    with pytest.raises(ValueError, match="follow.*default tool 'root'"):
        waiting_agent([], rounds=[], skills=(first, second))


@pytest.mark.parametrize("default_first", [True, False])
def test_queue_checks_pending_defaults_and_skills_together(waiting_agent, default_first):
    root, follow = _chain([])
    root.default = True
    skill = _skill([]).copy(tools=[follow])
    first, second = (root, skill) if default_first else (skill, root)
    queue = waiting_agent([], rounds=[]).tool_queue
    queue.put((first, True))
    with pytest.raises(ValueError, match="follow.*default tool 'root'"):
        queue.put((second, True))
    assert queue.qsize() == 1


def test_queued_skill_loads_on_demand(waiting_agent):
    log: list[str] = []
    skill = _skill(log)
    agent = waiting_agent(
        [
            WAIT_FOR_USER,
            dict(action="load_beta", rationale=""),
            dict(action="beta", rationale=""),
            STOP,
        ],
        rounds=[[(skill, True)]],
    )

    agent.invoke()

    assert log == ["beta"]
    assert skill in agent._loaded_skills


def test_tool_switched_off_answers_with_a_notice_and_does_not_run(waiting_agent):
    log: list[str] = []
    beta = _recording_tool("beta", log)
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="beta", rationale=""), STOP],
        rounds=[[(beta, False)]],
        tools=(beta,),
    )

    _, messages = agent.invoke()

    assert log == []
    assert any("`beta` is no longer available" in m.content for m in messages)


def test_tool_switched_back_on_runs_again(waiting_agent):
    log: list[str] = []
    beta = _recording_tool("beta", log)
    call_beta = dict(action="beta", rationale="")
    agent = waiting_agent(
        [WAIT_FOR_USER, call_beta, WAIT_FOR_USER, call_beta, STOP],
        rounds=[[(beta, False)], [(beta, True)]],
        tools=(beta,),
    )

    agent.invoke()

    assert log == ["beta"]


def test_switched_off_skill_does_not_load(waiting_agent):
    skill = _skill([])
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="load_beta", rationale=""), STOP],
        rounds=[[(skill, False)]],
        skills=(skill,),
    )

    agent.invoke()

    assert skill not in agent._loaded_skills


def test_switching_off_a_loaded_skill_stops_its_tools(waiting_agent):
    log: list[str] = []
    skill = _skill(log)
    agent = waiting_agent(
        [
            dict(action="load_beta", rationale=""),
            WAIT_FOR_USER,
            dict(action="beta", rationale=""),
            STOP,
        ],
        rounds=[[(skill, False)]],
        skills=(skill,),
    )

    agent.invoke()

    assert log == []


def test_switched_off_chain_root_does_not_fire_its_chain(waiting_agent):
    log: list[str] = []
    root, follow = _chain(log)
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="root", rationale=""), STOP],
        rounds=[[(root, False)]],
        tools=(root, follow),
    )

    agent.invoke()

    assert log == []


def test_copy_of_a_registered_tool_switches_it_off_and_on(waiting_agent):
    log: list[str] = []
    beta = _recording_tool("beta", log)
    call_beta = dict(action="beta", rationale="")
    agent = waiting_agent(
        [WAIT_FOR_USER, call_beta, WAIT_FOR_USER, call_beta, STOP],
        rounds=[[(beta.copy(), False)], [(beta.copy(), True)]],
        tools=(beta,),
    )
    before = dict(agent.active_tools)

    agent.invoke()

    assert log == ["beta"]
    assert agent.active_tools == before


def test_tool_queued_on_off_and_on_within_one_step_is_added_once(waiting_agent):
    log: list[str] = []
    beta = _recording_tool("beta", log)
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="beta", rationale=""), STOP],
        rounds=[[(beta.copy(), True), (beta.copy(), False), (beta.copy(), True)]],
    )

    agent.invoke()

    assert log == ["beta"]
    assert agent.loaded_from_queue == ["beta"]


def test_queued_chain_entry_fires(waiting_agent):
    log: list[str] = []
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="root", rationale=""), STOP],
        rounds=[[(_chain(log), True)]],
    )
    events = []
    agent.pipe.add_sink(events.append)

    agent.invoke()

    assert log == ["root", "follow"]
    for kind in ("started", "succeeded"):
        assert {
            event.data["tool"]: event.data["tool_type"]
            for event in events if isinstance(event, RuntimeEvent)
            and event.category == "tool" and event.kind == kind
        } == {
            "prompt_llm": ToolType.DEFAULT,
            "prompt_user": ToolType.ACTIVE,
            "root": ToolType.ACTIVE,
            "follow": ToolType.PASSIVE,
            "stop": ToolType.ACTIVE,
        }


def test_rebuilt_chain_entry_switches_the_registered_chain_off_and_on(waiting_agent):
    log: list[str] = []
    rebuilt_log: list[str] = []
    root, follow = _chain(log)
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="root", rationale=""), STOP],
        rounds=[[(_chain(rebuilt_log), False), (_chain(rebuilt_log), True)]],
        tools=(root, follow),
    )

    agent.invoke()

    assert log == ["root", "follow"]
    assert rebuilt_log == []
    assert list(agent.passive_tools.values()) == [follow]


def test_chain_entries_whose_followers_share_a_name_are_both_added(waiting_agent):
    log: list[str] = []
    agent = waiting_agent(
        [
            WAIT_FOR_USER,
            dict(action="root", rationale=""),
            dict(action="other", rationale=""),
            STOP,
        ],
        rounds=[[(_chain(log), True), (_chain(log, "other"), True)]],
    )

    agent.invoke()

    assert log == ["root", "follow", "other", "follow"]


@pytest.mark.parametrize("available", [False, True])
def test_availability_change_uses_the_registered_tool_definition(waiting_agent, available):
    @factory
    def root(input: Empty, messages: list[Message], ctx: None) -> Str:
        return Str(value="hello")

    @tool(chained_to=root)
    def follow(input: Str, messages: list[Message]) -> Str:
        return input

    ordinary = root(None)
    skill = _skill([]).copy(tools=[follow])
    agent = waiting_agent([STOP], rounds=[], tools=(ordinary,), skills=(skill,))
    agent.tool_queue.put((root(None, default=True), available))

    agent.invoke()

    assert agent.active_tools[ordinary.id] is ordinary
    assert not agent.default_tools
    assert ("root" not in agent.unavailable) is available


def test_copy_of_a_default_tool_is_not_added(waiting_agent):
    agent = waiting_agent([STOP], rounds=[], wait_by_default=True)
    agent.tool_queue.put((agent.default_tools[0].copy(), True))

    agent.invoke()

    assert agent.loaded_from_queue == []


def test_queued_default_tool_runs_before_the_next_turn_without_being_offered(
    waiting_agent,
):
    log: list[str] = []
    agent = waiting_agent(
        [WAIT_FOR_USER, STOP],
        rounds=[[(_recording_tool("notes", log, default=True), True)]],
    )

    agent.invoke()

    assert log == ["notes"]
    assert "notes" not in {t.name for t in agent.active_tools.values()}
    assert agent.loaded_from_queue == []


def test_queued_default_tools_run_before_the_model_prompt_in_every_cycle(
    waiting_agent,
):
    log: list[str] = []
    agent = waiting_agent(
        [WAIT_FOR_USER, dict(action="beta", rationale=""), STOP],
        rounds=[
            [
                (_recording_tool("notes", log, default=True), True),
                (_recording_tool("watch", log, default=True), True),
            ]
        ],
        tools=(_recording_tool("beta", log),),
    )

    agent.invoke()

    assert sorted(log[:2]) == ["notes", "watch"]
    assert log[2] == "beta"
    assert sorted(log[3:]) == ["notes", "watch"]


def test_default_tool_queued_on_off_and_on_within_one_step_is_added_once(
    waiting_agent,
):
    log: list[str] = []
    agent = waiting_agent(
        [WAIT_FOR_USER, STOP],
        rounds=[
            [
                (_recording_tool("notes", log, default=True), True),
                (_recording_tool("notes", log, default=True), False),
                (_recording_tool("notes", log, default=True), True),
            ]
        ],
    )

    agent.invoke()

    assert log == ["notes"]
    assert [t.name for t in agent.default_tools] == ["notes"]


def test_default_tool_switched_off_stops_and_switched_on_runs_again(waiting_agent):
    log: list[str] = []
    notes = _recording_tool("notes", log, default=True)
    agent = waiting_agent(
        [WAIT_FOR_USER, WAIT_FOR_USER, WAIT_FOR_USER, STOP],
        rounds=[[(notes, True)], [(notes, False)], [(notes, True)]],
    )

    agent.invoke()

    assert log == ["notes", "notes"]


def test_copy_of_a_launch_time_default_tool_switches_it_off(waiting_agent):
    log: list[str] = []
    notes = _recording_tool("notes", log, default=True)
    agent = waiting_agent(
        [WAIT_FOR_USER, STOP],
        rounds=[[(notes.copy(), False)]],
        tools=(notes,),
    )

    agent.invoke()

    assert log == ["notes"]


def test_inspect_self_reports_added_and_switched_off_tools(waiting_agent):
    alpha = _recording_tool("alpha", [])
    agent = waiting_agent(
        [
            WAIT_FOR_USER,
            dict(action="inspect_self", rationale="", operation="tools"),
            STOP,
        ],
        rounds=[[(_recording_tool("beta", []), True), (alpha, False)]],
        tools=(alpha,),
    )
    agent.add(tools=[inspect_self(OwnAgentContext(agent=agent))])

    _, messages = agent.invoke()

    listing = next(m.content for m in messages if "Added during" in m.content)
    assert "## Added during this conversation\\n\\n- `beta`" in listing
    assert "## No longer available\\n\\n- `alpha`" in listing
    assert "### `beta`" in listing
    assert "### `alpha`" not in listing
    assert agent.external_dependencies() == ()


def test_failed_add_registers_nothing(waiting_agent):
    agent = waiting_agent([], rounds=[])
    before = dict(agent.active_tools)

    with pytest.raises(ValueError, match="Duplicate tool name"):
        agent.add(tools=[_recording_tool("fresh", []), _recording_tool("stop", [])])

    assert agent.active_tools == before
