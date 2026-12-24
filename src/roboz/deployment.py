"""Configurable agent definitions and runtime-bound capabilities."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from roboz.agent import (
    Agent,
    AgentMode,
    BackgroundAgentContext,
    OwnAgentContext,
    inspect_self,
    run_background_agent,
    run_nested_agent,
)
from roboz.dependencies import ExternalDependency, dedupe_external_dependencies
from roboz.llm import EndpointLike
from roboz.runtime import EventPipe, EventSink
from roboz.skill import Skill
from roboz.tooling import HasExternalDependencies, Tool
from roboz.tooling.core import _validate_default_chains

type RequiredAttributeType = type[object] | tuple[type[object], ...]
type RequiredAttributes = Mapping[str, RequiredAttributeType]
type CapabilityValue = Tool | Sequence[Tool] | Skill


def _value_tools(value: CapabilityValue) -> list[Tool]:
    return value.tools if isinstance(value, Skill) else Tool.to_tool_list([value])


class SkillLoading(StrEnum):
    """Choose when an intact skill's instructions and tools become available."""

    ON_DEMAND = "on_demand"
    AUTOMATIC = "automatic"


class Capability(ABC):
    """A named feature whose subclass returns its values at build time.

    Subclasses state their name and settings and implement build() to return
    tools, chains, or skills. The owner selects a capability by its name;
    selectable=False makes it fixed. Its loading mode says when the skills it
    returns load; without one they load on demand. Objects remain caller-owned.

    It may also return default tools, which say so themselves. The scheduler
    runs them in every cycle, in declaration order, and the model never sees
    them. They follow the capability's selection, not its loading.
    """

    def __init__(
        self,
        *,
        name: str,
        selectable: bool = False,
        loading: SkillLoading | None = None,
    ) -> None:
        """Keep the name that selects this whole capability, and its settings."""
        if not name.strip():
            raise ValueError("capability name must be nonempty")
        if loading is not None and not isinstance(loading, SkillLoading):
            raise TypeError("loading must be a SkillLoading value")
        self._name = name
        self._selectable = selectable
        self._loading = loading

    @property
    def name(self) -> str:
        """Return the name that selects this capability."""
        return self._name

    @property
    def selectable(self) -> bool:
        """Return whether the owner may switch this capability off."""
        return self._selectable

    @property
    def loading(self) -> SkillLoading | None:
        """Return when the skills this capability returns load; None if not stated."""
        return self._loading

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Declare owner configuration needed by build(); none by default."""
        return {}

    @abstractmethod
    def build(
        self, agent: "DeployableAgent", pipe: EventPipe
    ) -> tuple[CapabilityValue, ...]:
        """Return runtime values in order; each value's type decides its use."""


@dataclass
class _BuiltCapabilities:
    """Capability values sorted by how an agent uses them."""

    tools: list[Tool] = field(default_factory=list)
    skills: list[Skill] = field(default_factory=list)


class DeployableAgent(HasExternalDependencies):
    """Mutable configuration for one agent and its attached child graph.

    Capabilities form one ordered collection; each states whether it is selectable.
    Selection belongs to this definition and can be replaced between builds.
    Runtime-specific values can be supplied
    after declaration with set_attributes(); they belong only to this node.
    Each build validates the complete graph and creates fresh runtime agents,
    pipes, and capability bindings without retaining execution state here.
    """

    def __init__(
        self,
        *,
        name: str,
        description: str = "",
        system_prompt: str = "",
        mode: AgentMode = AgentMode.STEERABLE,
        automatic_tool_prompt: bool = True,
        capabilities: Sequence[Capability] = (),
        nested_agents: Sequence["DeployableAgent"] = (),
        background_agents: Sequence["DeployableAgent"] = (),
    ) -> None:
        """Configure identity, behavior, capabilities, and initial children."""
        self.name = name
        self.description = description
        self.system_prompt = system_prompt
        try:
            self.mode = AgentMode(mode)
        except ValueError as error:
            raise ValueError(f"Unsupported agent mode: {mode!r}") from error
        self.automatic_tool_prompt = automatic_tool_prompt
        self._capabilities: tuple[Capability, ...] = ()
        self._capability_selection: dict[str, bool | SkillLoading] | None = None
        self.add_capabilities(*capabilities)
        self._nested_agents: list[DeployableAgent] = []
        self._background_agents: list[DeployableAgent] = []
        self.agent_endpoint: EndpointLike | None = None
        self.initial_messages: tuple[Path | str, ...] = ()
        self._attributes: dict[str, object] = {}
        self.add_nested_agents(*nested_agents)
        self.add_background_agents(*background_agents)

    @property
    def capabilities(self) -> tuple[Capability, ...]:
        """Return every declared capability in construction order."""
        return self._capabilities

    @property
    def capability_selection(self) -> Mapping[str, bool | SkillLoading] | None:
        """Return the explicit choices, or None for all declared capabilities."""
        if self._capability_selection is None:
            return None
        return MappingProxyType(self._capability_selection)

    def set_capability_selection(
        self, selection: Mapping[str, bool | SkillLoading] | None
    ) -> None:
        """Replace choices for future builds without modifying shared capabilities.

        Fixed capabilities are always included. In an explicit selection,
        omitted optional entries are disabled; True uses declared behavior.
        Only selectable skill capabilities accept a loading override.
        """
        if selection is None:
            self._capability_selection = None
            return
        choices = dict(selection)
        declared = {capability.name: capability for capability in self.capabilities}
        for name, choice in choices.items():
            if name not in declared:
                raise ValueError(f"unknown capability: {name!r}")
            capability = declared[name]
            if not isinstance(choice, (bool, SkillLoading)):
                raise TypeError(f"invalid capability choice for {name!r}")
            if not capability.selectable and choice is not True:
                raise ValueError(f"capability {name!r} is fixed")
            if isinstance(choice, SkillLoading) and capability.loading is None:
                raise ValueError(f"capability {name!r} has no loading mode")
        self._capability_selection = choices

    def queue_capability_selection(
        self, agent: Agent, selection: Mapping[str, bool | SkillLoading] | None
    ) -> None:
        """Switch a running agent this definition built to a new selection.

        An invalid selection or a failed build changes nothing.
        """
        previous = self._capability_selection
        was_on = {name for name, on in self.resolve_capabilities().items() if on}
        self.set_capability_selection(selection)
        is_on = {name for name, on in self.resolve_capabilities().items() if on}
        entries: list[tuple[CapabilityValue, bool]] = []
        try:
            for capability in self.capabilities:
                if (capability.name in is_on) == (capability.name in was_on):
                    continue
                entries.extend(
                    (value, capability.name in is_on)
                    for value in self._capability_values(capability, agent.pipe)
                )
            _validate_default_chains(
                [tool for value, _ in entries for tool in _value_tools(value)],
                agent.default_tools,
            )
        except Exception:
            self._capability_selection = previous
            raise
        for entry in entries:
            agent.tool_queue.put(entry)

    def resolve_capabilities(self) -> dict[str, bool | SkillLoading]:
        """Return effective choices for every declared capability.

        Fixed capabilities resolve to True. Optional skills resolve to their
        loading mode when enabled; omitted optional choices resolve to False.
        With no explicit selection, all capabilities use their declared behavior.
        Resolution neither builds capabilities nor changes the explicit selection.
        """
        selection = self._capability_selection
        resolved: dict[str, bool | SkillLoading] = {}
        for capability in self.capabilities:
            choice = (
                True if selection is None else selection.get(capability.name, False)
            )
            if not capability.selectable:
                choice = True
            elif choice is True and capability.loading is not None:
                choice = capability.loading
            resolved[capability.name] = choice
        return resolved

    @property
    def nested_agents(self) -> tuple["DeployableAgent", ...]:
        """Return attached synchronous child definitions."""
        return tuple(self._nested_agents)

    @property
    def background_agents(self) -> tuple["DeployableAgent", ...]:
        """Return attached background child definitions."""
        return tuple(self._background_agents)

    def __getattr__(self, name: str) -> object:
        """Expose explicitly supplied capability attributes for owner reads."""
        try:
            attributes: dict[str, object] = object.__getattribute__(self, "_attributes")
            return attributes[name]
        except (AttributeError, KeyError):
            raise AttributeError(name) from None

    def set_agent_endpoint(self, endpoint: EndpointLike | None) -> None:
        """Set or defer this node's model endpoint."""
        self.agent_endpoint = endpoint

    def set_initial_messages(self, messages: Sequence[Path | str]) -> None:
        """Replace this node's initial message sources before a build."""
        self.initial_messages = tuple(messages)

    def set_attributes(self, **values: object) -> None:
        """Set capability-specific values without altering agent structure.

        Existing capability attributes may be updated for a later build. Public
        structural attributes, methods, and all private names are protected.
        """
        for name in values:
            if (
                name.startswith("_")
                or name in self.__dict__
                or any(name in cls.__dict__ for cls in type(self).__mro__)
            ):
                raise ValueError(
                    f"capability attribute cannot overwrite agent structure: {name!r}"
                )
        self._attributes.update(values)

    def add_capabilities(self, *capabilities: Capability) -> None:
        """Append declarations without changing an explicit selection."""
        combined = (*self._capabilities, *capabilities)
        names = [capability.name for capability in combined]
        if len(set(names)) != len(names):
            raise ValueError("capability names must be unique within an agent")
        self._capabilities = combined

    def add_nested_agents(self, *nested_agents: "DeployableAgent") -> None:
        """Append synchronous child definitions."""
        if any(not isinstance(agent, DeployableAgent) for agent in nested_agents):
            raise TypeError("child definitions must be DeployableAgent instances")
        self._nested_agents.extend(nested_agents)

    def add_background_agents(self, *agents: "DeployableAgent") -> None:
        """Append background child definitions."""
        if any(not isinstance(agent, DeployableAgent) for agent in agents):
            raise TypeError("child definitions must be DeployableAgent instances")
        self._background_agents.extend(agents)

    def agent_names(self, *, include_background: bool = True) -> frozenset[str]:
        """Validate all names and return identities in the selected branches.

        Excluding background agents also excludes their descendants, for
        foreground-only consumers such as conversation maintenance.
        """
        return frozenset(
            agent.name for agent in self._walk(include_background=include_background)
        )

    def validate(self) -> None:
        """Validate graph structure and the selected capabilities' requirements."""
        errors = [
            error
            for agent in self._walk()
            for error in agent._capability_errors(include_all=False)
        ]
        if errors:
            details = "\n".join(f"- {error}" for error in errors)
            raise ValueError(f"invalid agent configuration:\n{details}")

    def _capability_errors(self, *, include_all: bool) -> Iterator[str]:
        """Yield unmet attribute requirements for this configuration node."""
        missing = object()
        selection = {} if include_all else self.resolve_capabilities()
        for capability in self.capabilities:
            if selection.get(capability.name, True) is False:
                continue
            for name, expected in capability.required_attributes.items():
                value = getattr(self, name, missing)
                if (
                    value is not missing
                    and value is not None
                    and isinstance(value, expected)
                ):
                    continue
                owner = f"agent {self.name!r}, capability {type(capability).__name__}"
                types = expected if isinstance(expected, tuple) else (expected,)
                type_name = " or ".join(item.__name__ for item in types)
                requirement = f"attribute {name!r} must be {type_name}"
                if value is missing:
                    actual = "it is missing"
                elif value is None:
                    actual = "it is None"
                else:
                    actual = f"got {type(value).__name__}"
                yield f"{owner}: {requirement}; {actual}"

    def _walk(
        self, *, include_background: bool = True
    ) -> tuple["DeployableAgent", ...]:
        """Validate the full graph and collect selected branches breadth first."""
        pending: deque[tuple[DeployableAgent, bool, frozenset[int]]] = deque(
            [(self, True, frozenset())]
        )
        walked: list[DeployableAgent] = []
        names: set[str] = set()
        while pending:
            agent, foreground, ancestors = pending.popleft()
            if id(agent) in ancestors:
                raise ValueError("agent graph must not contain cycles")
            if agent.name in names:
                raise ValueError("agent names must be unique")
            names.add(agent.name)
            if include_background or foreground:
                walked.append(agent)
            ancestors = ancestors | {id(agent)}
            pending.extend(
                (child, foreground, ancestors) for child in agent.nested_agents
            )
            pending.extend(
                (child, False, ancestors) for child in agent.background_agents
            )
        return tuple(walked)

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Inspect the full declared graph, independently of capability selection.

        Use normal configuration validation and capability construction with no
        event sinks, collecting dependencies without registering alternatives
        together in a runtime. Include foreground and background descendants.
        No agent is invoked and no resource is checked or materialized.

        Each call builds fresh runtime state. Custom capability builders run as
        usual, including any construction effects they introduce; inspection
        does not provide filesystem isolation.
        """
        definitions = self._walk()
        errors = [
            error
            for agent in definitions
            for error in agent._capability_errors(include_all=True)
        ]
        if errors:
            details = "\n".join(f"- {error}" for error in errors)
            raise ValueError(f"invalid agent configuration:\n{details}")

        resources: list[ExternalDependency] = []
        for definition in definitions:
            endpoint = definition.agent_endpoint
            if definition.mode is not AgentMode.DETERMINISTIC and endpoint is not None:
                resources.extend(endpoint.external_dependencies())
            pipe = EventPipe()
            built = definition._build_capabilities(
                pipe, {capability.name: True for capability in definition.capabilities}
            )
            skill_tools = [tool for skill in built.skills for tool in skill.tools]
            default_first = sorted(built.tools, key=lambda tool: not tool.default)
            for tool in (*default_first, *skill_tools):
                resources.extend(tool.external_dependencies())
        return dedupe_external_dependencies(resources)

    def _capability_values(
        self, capability: Capability, pipe: EventPipe
    ) -> tuple[CapabilityValue, ...]:
        """Build one capability, refusing chained tools returned apart from their chain."""
        values = capability.build(self, pipe)
        try:
            for value in values:
                if not isinstance(value, Skill):
                    Tool.require_chain_start(value)
            _validate_default_chains([t for value in values for t in _value_tools(value)])
        except ValueError as error:
            raise ValueError(f"capability {capability.name!r}: {error}") from error
        return values

    def _build_capabilities(
        self, pipe: EventPipe, choices: Mapping[str, bool | SkillLoading]
    ) -> _BuiltCapabilities:
        """Build the chosen capabilities and sort their values by type."""
        built = _BuiltCapabilities()
        for capability in self.capabilities:
            choice = choices[capability.name]
            if choice is False:
                continue
            loading = capability.loading if choice is True else choice
            for value in self._capability_values(capability, pipe):
                if isinstance(value, Skill):
                    value.auto_load = loading is SkillLoading.AUTOMATIC
                    built.skills.append(value)
                else:
                    built.tools.extend(Tool.to_tool_list([value]))
        return built

    def build(
        self,
        *,
        event_sinks: Sequence[EventSink] = (),
        event_sink_factory: Callable[[str], Sequence[EventSink]] | None = None,
    ) -> tuple[Agent, tuple[Agent, ...]]:
        """Validate and build a fresh root with every background handle.

        Caller sinks reach foreground branches only. The optional factory gives
        each named agent its own fresh sinks. Construction starts no agents.
        Every agent gets ``inspect_self``.
        """
        self.validate()
        pipe = EventPipe(
            event_sinks=(
                *(event_sink_factory(self.name) if event_sink_factory else ()),
                *event_sinks,
            )
        )
        built = self._build_capabilities(pipe, self.resolve_capabilities())

        backgrounds: list[Agent] = []
        for definition in self.nested_agents:
            child, descendants = definition.build(
                event_sinks=event_sinks, event_sink_factory=event_sink_factory
            )
            built.tools.append(
                run_nested_agent(child).copy(
                    name=child.name, description=child.description
                )
            )
            backgrounds.extend(descendants)
        for definition in self.background_agents:
            child, descendants = definition.build(event_sink_factory=event_sink_factory)
            built.tools.append(
                run_background_agent(BackgroundAgentContext(agent=child)).copy(
                    name=f"start_background_agent_{child.name}"
                )
            )
            backgrounds.extend((child, *descendants))

        agent = Agent(
            name=self.name,
            description=self.description,
            agent_endpoint=self.agent_endpoint,
            event_pipe=pipe,
            mode=self.mode,
            automatic_tool_prompt=self.automatic_tool_prompt,
            system_prompt=self.system_prompt,
            tools=built.tools,
            skills=built.skills,
            initial_messages=self.initial_messages,
        )
        agent.add(tools=[inspect_self(OwnAgentContext(agent=agent))])
        return agent, tuple(backgrounds)


__all__ = [
    "Capability",
    "CapabilityValue",
    "SkillLoading",
    "DeployableAgent",
    "RequiredAttributeType",
    "RequiredAttributes",
]
