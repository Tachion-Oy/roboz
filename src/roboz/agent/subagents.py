"""Start and stop parallel subagents that share notes while pursuing a common task."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from threading import Lock
from typing import Literal, Self

from pydantic import ConfigDict, Field, model_validator

from roboz.agent._execution_context import (
    get_active_agent_endpoint,
    get_active_agent_stack,
)
from roboz.agent._prompts import get_subagent_system_prompt
from roboz.agent.background_agent import BackgroundAgentContext, run_background_agent
from roboz.agent.core import Agent
from roboz.dependencies import ExternalDependency, dedupe_external_dependencies
from roboz.models import AgentMode, Empty, Message, Str, Strs
from roboz.runtime.events import PipeEvent, RunLifecycleEvent
from roboz.runtime.pipe import EventPipe
from roboz.runtime.sinks import PersistenceSink
from roboz.skill import Skill
from roboz.tooling.context import HasExternalDependencies
from roboz.tooling.core import Tool
from roboz.tooling.decorators import factory
from roboz.tools.control import stop_after


class SharedNotes:
    """Append-only notes that cooperating agents post and read under one lock."""

    def __init__(self) -> None:
        """Start with no notes and no readers."""
        self._lock = Lock()
        self._notes: list[tuple[str, str]] = []
        self._seen: dict[str, int] = {}

    def post(self, author: str, text: str) -> None:
        """Append one note under its author's name."""
        with self._lock:
            self._notes.append((author, text))

    def unread(self, reader: str) -> list[str]:
        """Return the notes others posted since this reader last asked."""
        with self._lock:
            new = self._notes[self._seen.get(reader, 0) :]
            self._seen[reader] = len(self._notes)
        return [f"{author}: {text}" for author, text in new if author != reader]


@dataclass(kw_only=True)
class SubagentsContext(HasExternalDependencies):
    """One team of identical subagents, owned by the agent whose pipe this is.

    Members are called ``<name>_1``, ``<name>_2`` and so on. Each holds the
    given tools and skills, saves its conversation in a folder of that name
    next to its owner's, and is cancelled when the owner's run stops. A skill
    whose ``auto_load`` is set loads when the member starts.
    """

    name: str
    pipe: EventPipe
    tools: Sequence[Tool | Sequence[Tool]] = ()
    skills: Sequence[Skill] = ()
    team: list[BackgroundAgentContext] = field(default_factory=list)
    notes: SharedNotes = field(default_factory=SharedNotes)

    def __post_init__(self) -> None:
        """Watch the owner's run so that its end stops the team."""
        self.pipe.add_sink(self._cancel_when_owner_stops)

    def _cancel_when_owner_stops(self, event: PipeEvent) -> None:
        if isinstance(event, RunLifecycleEvent) and event.kind == "stopped":
            self.cancel()

    def cancel(self) -> None:
        """Ask every member of the current team to stop."""
        for member in self.team:
            member.agent.pipe.cancel()

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Report the dependencies of the members' tools and skills without starting one."""
        tools = [*Tool.to_tool_list(self.tools)]
        tools += [tool for skill in self.skills for tool in skill.tools]
        return dedupe_external_dependencies(
            dependency for tool in tools for dependency in tool.external_dependencies()
        )


class SubagentGoals(Empty):
    """What to do with the team: the task and sub-goals to start it with, or stop."""

    operation: Literal["start", "stop"] = Field(
        description="start starts a team; stop stops the subagents still running."
    )
    task: str = Field(
        default="", description="start: the common task every subagent works toward."
    )
    subgoals: list[str] = Field(
        default_factory=list,
        description="start: one distinct sub-goal per subagent; one subagent starts for each.",
    )
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def require_start_fields(self) -> Self:
        """Refuse a start that names no task or no sub-goal, or leaves one blank."""
        if self.operation == "stop":
            return self
        if not self.task or not self.subgoals:
            raise ValueError("start requires task and subgoals")
        if not all(goal.strip() for goal in self.subgoals):
            raise ValueError("every sub-goal needs text")
        return self


@factory
def share_note(input: Str, messages: list[Message], ctx: SubagentsContext) -> Str:
    """Share a finding with the other agents working on the common task.

    Share a useful source, a dead end, or something that belongs to another
    agent's sub-goal. Keep it short.
    """
    ctx.notes.post(get_active_agent_stack()[-1], input.value)
    return Str(value="Shared.")


@factory
def read_shared_notes(
    input: Empty, messages: list[Message], ctx: SubagentsContext
) -> Strs:
    """Read what the other agents shared since you last read."""
    new = ctx.notes.unread(get_active_agent_stack()[-1])
    return Strs(items=new or ["No new notes."])


@factory
def control_subagents(
    input: SubagentGoals, messages: list[Message], ctx: SubagentsContext
) -> Strs:
    """Start one subagent per sub-goal to work in parallel toward a common task, or stop them.

    A start returns at once and they work in the background, sharing findings
    with each other. Read their notes, results and final status with
    `read_shared_notes`. Starting again cancels subagents that are still
    running, names them in its result and discards their notes, so read those
    first.

    A stop ends the subagents still running: each finishes the step it is in,
    starts no new one and posts a `stopped (cancelled)` note. What they shared
    before stays readable.
    """
    if input.operation == "stop":
        return _stop(ctx)
    replaced = [member.agent.name for member in _running(ctx)]
    ctx.cancel()
    notes = ctx.notes = SharedNotes()
    names = [f"{ctx.name}_{number}" for number in range(1, len(input.subgoals) + 1)]
    roster = [f"{name}: {goal}" for name, goal in zip(names, input.subgoals)]
    owner_logs = ctx.pipe.data_path
    owner_sink = next(
        (sink for sink in ctx.pipe.event_sinks if isinstance(sink, PersistenceSink)), None
    )

    def member_sinks(name: str) -> list[PersistenceSink]:
        if owner_logs is None:
            return []
        sink = PersistenceSink(owner_logs.parent / name)
        if owner_sink is not None:
            sink.custom_metadata = dict(owner_sink.custom_metadata)
        return [sink]

    def announce(name: str, event: PipeEvent) -> None:
        if isinstance(event, RunLifecycleEvent) and event.kind == "stopped":
            notes.post(name, f"stopped ({event.status})")

    share = share_note(ctx)
    ctx.team = [
        BackgroundAgentContext(
            team_name=ctx.name,
            agent=Agent(
                name=name,
                mode=AgentMode.AUTONOMOUS,
                system_prompt=get_subagent_system_prompt(
                    name=name, task=input.task, subgoal=goal, team=roster
                ),
                agent_endpoint=get_active_agent_endpoint(),
                tools=[*ctx.tools, share, read_shared_notes(ctx), *stop_after(share)],
                skills=ctx.skills,
                event_sinks=[
                    partial(announce, name),
                    *member_sinks(name),
                ],
            )
        )
        for name, goal in zip(names, input.subgoals)
    ]
    report = []
    if replaced:
        report.append(
            f"Cancelled by this start: {', '.join(replaced)} of the previous team. "
            "Notes of that team you had not read are discarded."
        )
    for member, line in zip(ctx.team, roster):
        try:
            run_background_agent(member)(Empty(), messages)
        except RuntimeError:
            line = f"{member.agent.name}: did not start"
        report.append(line)
    return Strs(items=report)


def _running(ctx: SubagentsContext) -> list[BackgroundAgentContext]:
    """Return the members of the current team whose run has not ended."""
    running = []
    for member in ctx.team:
        thread = member.state.thread
        if thread is not None and thread.is_alive():
            running.append(member)
    return running


def _stop(ctx: SubagentsContext) -> Strs:
    """Cancel the members still running and name them."""
    running = _running(ctx)
    if not running:
        return Strs(items=["No subagent is running."])
    ctx.cancel()
    return Strs(items=[f"{member.agent.name}: stopping" for member in running])


__all__ = [
    "SharedNotes",
    "SubagentGoals",
    "SubagentsContext",
    "control_subagents",
    "read_shared_notes",
    "share_note",
]
