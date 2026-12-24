"""Agent composition and synchronous tool-execution runtime."""

from __future__ import annotations

from collections.abc import Collection
from logging import getLogger
from pathlib import Path
from queue import Queue
from threading import RLock
from typing import Any, Literal, Sequence, TypedDict, Unpack

from rich.console import Console
from rich.table import Table

from roboz.agent._execution_context import (
    bind_agent_endpoint,
    get_active_agent_stack,
    pop_active_agent,
    push_active_agent,
    reset_agent_endpoint,
    validate_agent_name,
)
from roboz.agent._notifications import (
    AUTO_LOAD_SKILLS_BANNER,
    INTERRUPT_PROMPT_TO_USER,
    INTERRUPTED_GENERATION_CONTEXT,
    auto_load_skill_rationale,
    provider_failure_notice,
    unavailable_notice,
)
from roboz.agent._prompts import get_agentic_system_prompt
from roboz.agent._tool_observer import ToolInvocationObserver
from roboz.agent.prompt_llm_tool import PromptLLMContext, _validate_action, prompt_llm
from roboz.dependencies import (
    ExternalDependency,
    dedupe_external_dependencies,
)
from roboz.exceptions import (
    ExternalCallCancelledError,
    ExternalCallInterruptedError,
    LLMCallTimeoutError,
    LLMError,
    LLMImageInputError,
    LLMOutputFormatError,
    LLMProviderRequestError,
    LLMProviderUnavailableError,
    LLMUnknownProviderError,
    StopAgent,
)
from roboz.llm.binding import resolve_endpoint
from roboz.llm.completion import _REPAIRABLE_ERRORS, decode_raw_JSON
from roboz.llm.endpoints import (
    EndpointLike,
    LLMEndpoint,
    LLMEndpointRoute,
    MockLLMEndpoint,
)
from roboz.models import (
    AgentMode,
    Empty,
    Invoke,
    Message,
    MessageKind,
    Role,
    RuntimeObservation,
    Stop,
    Str,
)
from roboz.models._schema import get_constituent_types
from roboz.models._serialization import get_finalized_message
from roboz.runtime.events import EventSink
from roboz.runtime.io import Output, bind_output, get_bound_output, reset_output
from roboz.runtime.observability import (
    FailureKind,
    RuntimeEventCategory,
    RuntimeEventLevel,
)
from roboz.runtime.persistence import RunStatus
from roboz.runtime.pipe import EventPipe
from roboz.skill.core import Skill
from roboz.tooling.context import HasExternalDependencies
from roboz.tooling.core import Factory, Tool
from roboz.tooling.decorators import tool
from roboz.tools.interaction import NO_REPLY, prompt_user

logger = getLogger(__name__)


class AgentInputs(TypedDict, total=False):
    """Optional fields for `Agent.copy(**...)`; each key replaces the copied value."""

    name: str
    description: str
    tools: Sequence[Tool]
    skills: Sequence[Skill]
    system_prompt: str
    automatic_tool_prompt: bool
    mode: AgentMode
    custom_prompt_user_tool: Tool | None
    agent_endpoint: EndpointLike | None
    initial_messages: Sequence[Path | str] | None
    event_pipe: EventPipe | None


type _QueueEntry = tuple[Tool | Sequence[Tool] | Skill, bool]


class _ToolQueue(Queue[_QueueEntry]):
    """Synchronize batch validation with registration by the agent thread."""

    def __init__(self, agent: Agent) -> None:
        super().__init__()
        self.agent = agent
        self.registration = RLock()

    def snapshot(self) -> tuple[_QueueEntry, ...]:
        """Read the pending entries in order."""
        with self.mutex:
            return tuple(self.queue)

    def put_many(self, entries: Sequence[_QueueEntry]) -> None:
        """Publish a capability change only after validating the entire batch."""
        with self.registration:
            self.agent._queued_tool_changes((*self.snapshot(), *entries))
            for entry in entries:
                super().put(entry)

    def put(self, item: _QueueEntry, block: bool = True, timeout: float | None = None) -> None:
        """Validate one entry together with the other pending changes."""
        self.put_many([item])


class Agent(HasExternalDependencies):
    """Agent primitive.

    The agent uses the supplied :class:`~roboz.runtime.pipe.EventPipe`, or creates
    its own per-agent pipe when one is not supplied. ``event_sinks`` is a flat
    list of callbacks attached to a newly created pipe. Hosts compose CLI,
    run-scoped, process-scoped, or agent-specific callbacks before creating the
    agent; Agent does not construct or distinguish those scopes.

    The scheduler runs defaults in configuration order when an ordinary
    chain ends. Defaults are hidden from the model and cannot participate in
    chains in either direction. Model-driven cycles end with prompt_llm.
    """

    def __init__(
        self,
        *,
        name: str,
        description: str = "",
        tools: Sequence[Tool | Sequence[Tool]] | None = None,
        skills: Sequence[Skill] | None = None,
        system_prompt: str = "",
        automatic_tool_prompt: bool = True,
        mode: AgentMode = AgentMode.STEERABLE,
        custom_prompt_user_tool: Tool | None = None,
        agent_endpoint: EndpointLike | None,
        initial_messages: Sequence[Path | str] | None = None,
        event_sinks: Sequence[EventSink] | None = None,
        event_pipe: EventPipe | None = None,
    ):
        """Initialize and validate an agent's tools, skills, endpoint, and event pipe."""
        if event_pipe is not None and event_sinks is not None:
            raise ValueError("pass either event_pipe or event_sinks, not both")
        self.name = validate_agent_name(name)
        self.description = description
        self.tools = Tool.to_tool_list(tools)
        self.pipe = (
            event_pipe if event_pipe is not None else EventPipe(event_sinks=event_sinks)
        )
        self.event_sinks = self.pipe.event_sinks
        self._tool_invocations = ToolInvocationObserver(
            agent_name=self.name, pipe=self.pipe
        )
        self.skills = skills
        self.system_prompt = system_prompt
        self.automatic_tool_prompt = automatic_tool_prompt
        self._init_execution_mode(
            mode=mode,
            custom_prompt_user_tool=custom_prompt_user_tool,
            agent_endpoint=agent_endpoint,
        )

        self.initial_messages = initial_messages if initial_messages else []

        self.active_tools: dict[str, Tool] = {}
        self.passive_tools: dict[str, Tool] = {}
        self.messages: list[Message] = []
        self._skills: dict[str, Skill] = {}
        self._loaded_skills: set[Skill] = set()
        self.tool_queue = _ToolQueue(self)
        self.loaded_from_queue: list[str] = []
        self.unavailable: set[str] = set()
        self._ephemeral_default_tools: list[Tool] = []

        all_tools = self._append_tools_reducer(
            [self.prompt_user_tool], "tool", [t for t in self.tools if not t.default]
        )
        all_tools = self._append_tools_reducer(skills, "skill", all_tools)
        self._init_tools(tools=all_tools, skill=None)

        if skills is not None:
            self._validate_default_chains([t for skill in skills for t in skill.tools])
            self._skills = {skill.name: skill for skill in skills}

        self.full_system_prompt = self._get_full_system_prompt(
            self.automatic_tool_prompt
        )

    def _init_execution_mode(
        self,
        *,
        mode: AgentMode,
        custom_prompt_user_tool: Tool | None,
        agent_endpoint: EndpointLike | None,
    ) -> None:
        """Validate and initialize mode-dependent agent configuration."""
        try:
            self.mode = AgentMode(mode)
        except ValueError as error:
            raise ValueError(f"Unsupported agent mode: {mode!r}") from error
        if self.mode is not AgentMode.DETERMINISTIC and not self.system_prompt.strip():
            raise ValueError(
                f"Agent '{self.name}' is {self.mode} but has an empty system prompt. "
                "Model-driven flows require a non-empty system_prompt."
            )
        self.default_tools = [t for t in self.tools if t.default]
        if self.mode is AgentMode.DETERMINISTIC and not self.default_tools:
            raise ValueError("No default tools for a deterministic instance.")
        if (
            not self.mode.allows_user_interaction
            and custom_prompt_user_tool is not None
        ):
            raise ValueError(
                "autonomous agents cannot configure custom_prompt_user_tool"
            )
        self.prompt_user_tool = (
            None
            if not self.mode.allows_user_interaction
            else (
                prompt_user(NO_REPLY)
                if custom_prompt_user_tool is None
                else custom_prompt_user_tool
            )
        )
        if agent_endpoint is not None and not isinstance(
            agent_endpoint, (LLMEndpoint, MockLLMEndpoint, LLMEndpointRoute)
        ):
            raise TypeError(
                "agent_endpoint must be an LLMEndpoint, MockLLMEndpoint or LLMEndpointRoute"
            )
        if self.mode is not AgentMode.DETERMINISTIC and agent_endpoint is None:
            raise ValueError("model-driven instances require agent_endpoint")
        self.agent_endpoint = agent_endpoint

    @staticmethod
    def _append_tools_reducer(
        addition: list | Sequence | None,
        method: Literal["skill", "tool"],
        current_value: list,
    ) -> list[Tool]:

        if method == "tool":
            if addition is not None:
                return current_value + [a for a in addition if a is not None]
            return current_value
        else:
            if addition is not None:
                return current_value + [s.get_skill_as_tool() for s in addition]
            return current_value

    def _get_full_system_prompt(
        self,
        use_generated_tool_instructions,
    ) -> str:
        if use_generated_tool_instructions and self.system_prompt:
            auto_loaded_names = {s.name for s in self._skills.values() if s.auto_load}
            tools_for_prompt = [
                t for t in self.active_tools.values() if t.name not in auto_loaded_names
            ]
            return get_agentic_system_prompt(
                system_prompt=self.system_prompt,
                tools=tools_for_prompt,
                skills=[s for s in self._skills.values() if not s.auto_load],
                allow_user_input=self.mode.allows_user_interaction,
            )
        return self.system_prompt

    def copy(self, **overrides: Unpack[AgentInputs]) -> Agent:
        """Copy this agent configuration while preserving its event pipe by default."""
        copy_mode = AgentMode(overrides.get("mode", self.mode))
        old_input: AgentInputs = {
            "name": self.name,
            "description": self.description,
            "tools": self.tools,
            "skills": list(self._skills.values()),
            "system_prompt": self.system_prompt,
            "automatic_tool_prompt": self.automatic_tool_prompt,
            "mode": self.mode,
            "custom_prompt_user_tool": (
                None if not copy_mode.allows_user_interaction else self.prompt_user_tool
            ),
            "agent_endpoint": self.agent_endpoint,
            "initial_messages": None
            if not self.initial_messages
            else self.initial_messages,
            "event_pipe": self.pipe,
        }
        return Agent(**(old_input | overrides))

    def accepts_action(self, reply: str) -> bool:
        """Check a model reply against the currently registered action schemas.

        This does not call the model, dispatch a tool, or change the conversation.
        Availability is checked separately when the agent dispatches an action.
        """
        try:
            _validate_action(decode_raw_JSON(reply), tuple(self.active_tools.values()))
        except _REPAIRABLE_ERRORS:
            return False
        return True

    def _init_prompt_llm_tool(self) -> None:
        if self.mode is AgentMode.DETERMINISTIC:
            self._prompt_llm_tool = None
            return
        endpoint = self.agent_endpoint
        if endpoint is None:
            raise RuntimeError("model-driven instance has no endpoint")
        self._prompt_llm_tool = prompt_llm(
            PromptLLMContext(
                active_tools=tuple(self.active_tools.values()),
                endpoint=endpoint,
                pipe=self.pipe,
            )
        )

    def _init_tools(self, *, tools: Sequence[Tool], skill: Skill | None):
        for t in self.default_tools:
            if any(
                issubclass(output_type, Invoke)
                for output_type in get_constituent_types(t.OutputModel)
            ):
                raise ValueError(f"Default tool '{t.name}' cannot return Invoke")

        registered_tools = set(tools)
        if skill:
            registered_tools |= set(skill.tools)

        self._validate_tool_chains(registered_tools | set(self.default_tools))
        for t in registered_tools:
            if t.chained_to:
                self.passive_tools[t.id] = t
                continue
            self.active_tools[t.id] = t
        self._init_prompt_llm_tool()

    def external_dependencies(
        self,
        *,
        include_lazy_skills: bool = True,
    ) -> tuple[ExternalDependency, ...]:
        """Derive the agent's dependency catalog exclusively from its Tool graph."""
        tools: list[Tool | None] = [
            self._prompt_llm_tool,
            self.prompt_user_tool,
            *self.default_tools,
            *self.active_tools.values(),
            *self.passive_tools.values(),
        ]
        if include_lazy_skills:
            for skill in self.skills or ():
                tools.extend(skill.tools)

        return dedupe_external_dependencies(
            [
                resource
                for tool in tools
                if tool is not None
                for resource in tool.external_dependencies()
            ]
        )

    @staticmethod
    def _get_validated_chained_tool_id(
        chained_tool: Tool | Factory, all_tools: dict[str, Tool], tool
    ) -> str:
        ref_id = getattr(chained_tool, "id", None)
        if ref_id not in all_tools:
            logger.error(
                f"Chained tool '{getattr(chained_tool, 'name', 'Unknown')}' (id: {ref_id}) "
                f"for tool '{tool.name}' does not exist in agent tools"
            )
            raise ValueError
        return ref_id

    @staticmethod
    def _validate_link(chained_tool: Tool, tool: Tool):
        types_to_check = get_constituent_types(chained_tool.OutputModel)
        types_to_check = [t for t in types_to_check if not issubclass(t, Stop)]

        for arg in types_to_check:
            if not issubclass(arg, Empty):
                logger.error(
                    f"Chained tool '{chained_tool.name}' must have output that is a subclass of {Empty}, "
                    f"got '{arg.__name__}'"
                )
                raise ValueError

        if types_to_check and not any(
            issubclass(arg, tool.InputModel) for arg in types_to_check
        ):
            logger.error(
                f"Chained tool '{chained_tool.name}' must have output that is a subclass of tool input {tool.InputModel}, "
                f"got {list(types_to_check)}"
            )
            raise ValueError

    def _validate_default_chains(self, tools: Collection[Tool]) -> None:
        """Reject chain links involving defaults, using bound tool identities."""
        scheduled = {tool.id: tool for tool in self.default_tools}
        scheduled.update((tool.id, tool) for tool in tools if tool.default)
        for candidate in tools:
            if candidate.default and candidate.chained_to:
                raise ValueError(f"Default tool '{candidate.name}' cannot declare chained_to")
            for parent in candidate.chained_to or ():
                if (default := scheduled.get(parent.id)) is not None:
                    raise ValueError(
                        f"Tool '{candidate.name}' cannot follow default tool '{default.name}'"
                    )

    def _validate_tool_chains(self, tools: set[Tool]) -> None:
        """Validate chain identities and the input and output types of each link."""
        self._validate_default_chains(tools)
        active_names = [t.name for t in tools if not t.chained_to]
        if len(active_names) != len(set(active_names)):
            raise ValueError(f"Duplicate tool name {active_names=}")

        all_tools: dict[str, Tool] = {}
        for t in tools:
            if t.id in all_tools:
                logger.error(f"Duplicate tool id '{t.id}' for {t.name=}")
                raise ValueError
            all_tools[t.id] = t

        for t in tools:
            if t.chained_to is None:
                continue

            for chained_tool in t.chained_to:
                chained_id = self._get_validated_chained_tool_id(
                    chained_tool, all_tools, t
                )
                self._validate_link(all_tools[chained_id], t)

    def get_next_tool(
        self, tool: Tool[Empty, Any] | None, output: Invoke | Empty | Stop | Stop
    ) -> Tool:
        """Resolve the unique active, chained, or default tool for an output."""
        with self.tool_queue.registration:
            self._load_queued_tools()
        chained_tools = []
        if isinstance(output, Invoke):
            if output.action in self.unavailable:
                return self._unavailable_tool(output.action)
            self._init_skill(output)
            for t in self.active_tools.values():
                if t.name == output.action:
                    return t
            raise RuntimeError(f"Called tool {output.action} does not exist!")

        for passive in self.passive_tools.values():
            assert passive.chained_to is not None
            for chained_tool in passive.chained_to:
                if (
                    tool
                    and chained_tool.id == tool.id
                    and passive.chain_condition(output)
                ):
                    chained_tools.append(passive)
        if len(chained_tools) == 1:
            return chained_tools[0]
        if len(chained_tools) == 0:
            return self.pop_ephemeral_default_tool()
        logger.error(f"Many True next links in {[c.name for c in chained_tools]}")
        raise RuntimeError

    def _queued_tool_changes(
        self, entries: Sequence[_QueueEntry]
    ) -> tuple[list[Tool | Skill], set[str]]:
        """Validate new definitions and compute availability after the batch."""
        added: list[Tool | Skill] = []
        candidates = [t for skill in self._skills.values() for t in skill.tools]
        unavailable = self.unavailable.copy()
        skill_names = set(self._skills)
        chain_roots = {t.name for t in (*self.active_tools.values(), *self.default_tools)}
        known = self.active_tools | self.passive_tools
        for item, available in entries:
            if isinstance(item, Skill):
                names = {item.name, *(t.name for t in item.tools if not t.chained_to)}
                if available and item.name not in skill_names:
                    added.append(item)
                    candidates.extend(item.tools)
                    skill_names.add(item.name)
            else:
                chain = Tool.to_tool_list([item])
                Tool.require_chain_start(chain)
                names = {t.name for t in chain if not t.chained_to}
                new = [t for t in chain if t.id not in known]
                if available and new and not names & chain_roots:
                    added.extend(new)
                    candidates.extend(new)
                    chain_roots |= names
            if available:
                unavailable -= names
            else:
                unavailable |= names

        self._validate_default_chains(candidates)
        return added, unavailable

    def _load_queued_tools(self) -> None:
        """Register new definitions and apply availability changes in one step."""
        entries = self.tool_queue.snapshot()
        if not entries:
            return
        added, unavailable = self._queued_tool_changes(entries)
        tools: list[Tool] = []
        default_tools: list[Tool] = []
        skills: dict[str, Skill] = {}
        for item in added:
            if isinstance(item, Skill):
                skills[item.name] = item
                tools.append(item.get_skill_as_tool())
            else:
                (default_tools if item.default else tools).append(item)
        for _ in entries:
            self.tool_queue.get_nowait()
            self.tool_queue.task_done()
        self.unavailable.clear()
        self.unavailable.update(unavailable)
        if not tools and not default_tools:
            return
        self.default_tools += default_tools
        self.add(tools=tools)
        self._skills.update(skills)
        self.loaded_from_queue += [t.name for t in tools if not t.chained_to]
        if self._ephemeral_default_tools and self._prompt_llm_tool is not None:
            self._ephemeral_default_tools[-1] = self._prompt_llm_tool

    @staticmethod
    def _unavailable_tool(name: str) -> Tool[Empty, Str]:
        def unavailable(input: Empty, messages: list[Message]) -> Str:
            return Str(value=unavailable_notice(name))

        return Tool(
            caller=unavailable, chained_to=None, chain_condition=lambda _: True
        ).rename(name)

    def pop_ephemeral_default_tool(self) -> Tool:
        """Return the next default tool, starting a new scheduling cycle as needed."""
        if not self._ephemeral_default_tools:
            self._ephemeral_default_tools = [
                t for t in self.default_tools if t.name not in self.unavailable
            ]
            if self._prompt_llm_tool is not None:
                self._ephemeral_default_tools.append(self._prompt_llm_tool)
        tool = self._ephemeral_default_tools.pop(0)
        if not tool.default:
            raise RuntimeError(f"Scheduled default tool '{tool.name}' has default=False")
        return tool

    def append_and_pipe(self, message: Message):
        """Append a message to conversation state and emit it through the pipe."""
        self.messages += [message]
        self.pipe(message)

    @staticmethod
    def _startup_message(text: str) -> Message:
        @tool
        def startup_context(input: Empty, messages: list[Message]) -> Str:
            """Return the startup context."""
            return Str(value=text)

        return get_finalized_message(
            startup_context(Empty(), []),
            startup_context,
            message_kind=MessageKind.STARTUP_CONTEXT,
        )

    @staticmethod
    def _get_stored_message(location: Path) -> Message | None:
        if not location.is_dir() and location.suffix == ".md":
            return Agent._startup_message(location.read_text())
        if location.is_dir() and list(location.glob("*.md")):
            sorted_location = sorted(location.glob("*.md"), reverse=True)[0]
            return Agent._startup_message(sorted_location.read_text())

    def _init_messages(self):
        self.messages.clear()
        if self.full_system_prompt:
            self.append_and_pipe(
                Message(
                    role=Role.SYSTEM,
                    content=self.full_system_prompt,
                    message_kind=MessageKind.SYSTEM_MESSAGE,
                )
            )

        for i in self.initial_messages:
            if isinstance(i, Path):
                if msg := self._get_stored_message(i):
                    self.append_and_pipe(msg)
                continue
            if isinstance(i, str):
                self.append_and_pipe(self._startup_message(i))
                continue
            logger.error(
                "Invalid initial message type=%s",
                type(i).__name__,
            )
            raise ValueError

    def add(self, *, tools: list[Tool] | None = None, skill: Skill | None = None):
        """Add tools or a loaded skill and regenerate model-facing instructions."""
        current_tools = list(self.active_tools.values()) + list(
            self.passive_tools.values()
        )

        self._init_tools(
            tools=current_tools + tools if tools else current_tools, skill=skill
        )
        if self.automatic_tool_prompt and self.system_prompt:
            self.full_system_prompt = self._get_full_system_prompt(
                self.automatic_tool_prompt
            )

    def _init_skill(self, output: Invoke | Empty | Stop) -> None:
        """Load a skill's tools only after the skill is invoked.

        Enforce declared skill dependency order and avoid loading a skill more
        than once during one run.
        """
        if not isinstance(output, Invoke):
            return
        if (skill := self._skills.get(output.action)) is not None:
            if skill in self._loaded_skills:
                return
            if (
                skill.depends_on is not None
                and skill.depends_on not in self._loaded_skills
            ):
                raise RuntimeError(
                    f"The {skill.name=} depends on {skill.depends_on=}, which has not been loaded."
                )
            self._loaded_skills.add(skill)
            self.add(skill=skill)

    def auto_load_skills(self):
        """Load configured automatic skills and emit their instruction messages."""
        auto_loaded = [s for s in self._skills.values() if s.auto_load]
        if auto_loaded:
            self.append_and_pipe(
                get_finalized_message(
                    Str(value=AUTO_LOAD_SKILLS_BANNER),
                    message_kind=MessageKind.AUTO_LOAD_BANNER,
                )
            )
        for skill in auto_loaded:
            output = Invoke.model_validate(
                {
                    "action": skill.name,
                    "rationale": auto_load_skill_rationale(skill.name),
                }
            )
            self._init_skill(output)
            tool = self.get_next_tool(self._prompt_llm_tool, output)
            self._invoke_auxiliary(tool, output, MessageKind.AUTO_LOADED_SKILL)

    def _invoke_auxiliary(
        self, tool: Tool, input: Invoke | Empty, kind: MessageKind | None = None
    ) -> None:
        """Run a startup or recovery tool outside the scheduling loop."""
        with self.pipe.tool_invocation(tool.name):
            output = self._tool_invocations.invoke(tool, input, self.messages)
            self.append_and_pipe(get_finalized_message(output, tool, message_kind=kind))

    def _initialize_pipe_for_invoke(self, *, dry_run: bool) -> None:
        """Initialize run metadata from the current endpoint selection.

        Resources own their construction caches; a live reference may select a
        different endpoint for each invocation of the same agent.
        """
        endpoint: LLMEndpoint | MockLLMEndpoint | None = None
        if self.mode is not AgentMode.DETERMINISTIC:
            configured_endpoint = self.agent_endpoint
            if configured_endpoint is None:
                raise RuntimeError("model-driven instance has no endpoint")
            endpoint = resolve_endpoint(configured_endpoint)
        self.pipe.initialize(
            dry_run=dry_run,
            agent_name=self.name,
            agent_description=self.description or None,
            api_name=getattr(endpoint, "api_name", None),
            model_name=getattr(endpoint, "model_name", None),
            max_context_tokens=getattr(endpoint, "max_context_tokens", None),
            temperature=getattr(endpoint, "temperature", None),
            output_format=getattr(endpoint, "output_format", None),
        )

    def _advance_by_step(
        self, tool: Tool | None, output: Invoke | Empty
    ) -> tuple[Tool | None, Invoke | Empty | Stop]:
        self.pipe.raise_if_cancelled()
        tool = self.get_next_tool(tool, output)
        self.pipe.raise_if_cancelled()
        with self.pipe.tool_invocation(tool.name):
            return self._invoke_step(tool, output)

    def _invoke_step(
        self, tool: Tool, output: Invoke | Empty
    ) -> tuple[Tool | None, Invoke | Empty | Stop]:
        try:
            tool_output = self._tool_invocations.invoke(tool, output, self.messages)
        except (
            LLMProviderRequestError,
            LLMImageInputError,
            LLMOutputFormatError,
            LLMProviderUnavailableError,
            LLMUnknownProviderError,
            LLMCallTimeoutError,
        ) as error:
            if not self.mode.allows_user_interaction:
                raise
            return self._handle_provider_request_error(error)
        except ExternalCallInterruptedError:
            if not self.mode.allows_user_interaction:
                raise
            logger.info(
                "Interrupt caught (ExternalCallInterruptedError) in agent '%s' "
                "while running tool '%s'",
                self.name,
                getattr(tool, "name", None),
            )
            return self._handle_interrupt()
        except KeyboardInterrupt:
            if not self.mode.allows_user_interaction:
                raise
            if not self.pipe.interrupted:
                logger.info(
                    "KeyboardInterrupt in agent '%s' without interrupt flag set; "
                    "re-raising",
                    self.name,
                )
                raise
            logger.info(
                "KeyboardInterrupt in agent '%s' with interrupt flag set; "
                "handling as interrupt",
                self.name,
            )
            return self._handle_interrupt()
        message = get_finalized_message(tool_output, tool)
        self.append_and_pipe(message)
        return tool, tool_output

    def _handle_interrupt(self) -> tuple[None, Empty]:
        logger.info("Handling interrupt for agent '%s'", self.name)
        self.pipe.clear_interrupt()
        self.append_and_pipe(
            get_finalized_message(
                Str(value=INTERRUPTED_GENERATION_CONTEXT),
                message_kind=MessageKind.INTERRUPTED_GENERATION,
            )
        )
        prompt_user_tool = self.prompt_user_tool
        if prompt_user_tool is None:
            raise RuntimeError("user interaction tool is unavailable")
        interrupt_input = prompt_user_tool.InputModel(value=INTERRUPT_PROMPT_TO_USER)
        self._invoke_auxiliary(prompt_user_tool, interrupt_input)
        self._ephemeral_default_tools = []
        return None, Empty()

    def _handle_provider_request_error(
        self, error: LLMError
    ) -> tuple[None, Empty]:
        logger.info(
            "Recoverable provider request failure in agent '%s': %s",
            self.name,
            type(error).__name__,
        )
        prompt_user_tool = self.prompt_user_tool
        if prompt_user_tool is None:
            raise RuntimeError("user interaction tool is unavailable")
        notice = provider_failure_notice(error)
        self.pipe(
            RuntimeObservation(
                category=RuntimeEventCategory.LLM,
                kind=FailureKind.FAILED,
                level=RuntimeEventLevel.ERROR,
                message=notice,
            )
        )
        if get_bound_output() == Output.CLI:
            prompt = notice
        else:
            prompt = ""
        retry_input = prompt_user_tool.InputModel(value=prompt)
        self._invoke_auxiliary(prompt_user_tool, retry_input)
        self._ephemeral_default_tools = []
        return None, Empty()

    def invoke(
        self,
        *,
        input: Empty | None = None,
        dry_run: bool = False,
    ) -> tuple[Stop, list[Message]]:
        """Run the agent synchronously until it stops or is cancelled."""
        stack_token = None
        endpoint_token = bind_agent_endpoint(lambda: self.agent_endpoint)
        output_token = bind_output(
            get_bound_output(default=Output.CLI)
            if self.mode.allows_user_interaction
            else None
        )
        exit_status = RunStatus.FAILED
        logger.debug(
            "Invoke start: agent='%s' stack=%s dry_run=%s",
            self.name,
            get_active_agent_stack(),
            dry_run,
        )
        try:
            self._initialize_pipe_for_invoke(dry_run=dry_run)
            if not dry_run:
                stack_token = push_active_agent(self.name)
            self._init_messages()
            self._loaded_skills.clear()
            self.auto_load_skills()
            self._ephemeral_default_tools = []

            tool = None
            output = Empty() if input is None else input
            while True:
                tool, output = self._advance_by_step(tool, output)
                if isinstance(output, Stop):
                    exit_status = RunStatus.COMPLETED
                    return output, self.messages
        except (StopAgent, KeyboardInterrupt, ExternalCallCancelledError) as e:
            exit_status = RunStatus.CANCELLED
            logger.info(
                "Invoke terminating: agent='%s' via %s",
                self.name,
                type(e).__name__,
            )
            if isinstance(e, KeyboardInterrupt):
                raise
            return Stop(), self.messages
        finally:
            logger.debug(
                "Invoke end: agent='%s' status=%s",
                self.name,
                exit_status,
            )
            try:
                self.pipe.finalize_run(status=exit_status)
            finally:
                reset_output(output_token)
                reset_agent_endpoint(endpoint_token)
                if stack_token is not None:
                    pop_active_agent(stack_token)

    def show_agent_info(self):
        """Render configured tools, storage locations, and initial messages."""
        self.pipe.initialize(dry_run=True)

        console = Console()
        self._init_messages()
        self.auto_load_skills()
        self._show_tools(console)
        print()
        self._show_locations(console)
        print()
        self._show_initial_messages(console)

    def _show_tools(self, console: Console):
        conf_table = Table(title="Tools", show_header=True, header_style="bold magenta")
        conf_table.add_column("Type", style="dim")
        conf_table.add_column("Name", style="cyan")
        conf_table.add_column("Description")
        conf_table.add_column("Chained To")
        conf_table.add_column("External Dependencies")

        no_description = "Not provided"

        def _get_chained_to(t: Tool) -> str:
            if not t.chained_to:
                return "-"
            return ", ".join([c.name for c in t.chained_to])

        def _get_external_dependencies(tools: Sequence[Tool]) -> str:
            dependencies = dedupe_external_dependencies(
                dependency
                for tool in tools
                for dependency in tool.external_dependencies()
            )
            if not dependencies:
                return "-"
            return ", ".join(
                f"{dependency.dependency_id} ({dependency.kind.value})"
                for dependency in dependencies
            )

        if self._prompt_llm_tool is not None:
            conf_table.add_row(
                "Prompter",
                self._prompt_llm_tool.name or "Not set",
                f"Configured for {self.mode} execution.",
                "-",
                _get_external_dependencies((self._prompt_llm_tool,)),
            )

        for t in self.active_tools.values():
            conf_table.add_row(
                "Active",
                t.name,
                t.description or no_description,
                _get_chained_to(t),
                _get_external_dependencies((t,)),
            )

        for id, t in self.passive_tools.items():
            conf_table.add_row(
                "Passive",
                t.name,
                t.description or no_description,
                _get_chained_to(t),
                _get_external_dependencies((t,)),
            )

        default_tool_names = (
            ", ".join(t.name for t in self.default_tools)
            if self.default_tools
            else "None"
        )
        conf_table.add_row(
            "Default Tools",
            default_tool_names,
            "Configured fallback tool list.",
            "-",
            _get_external_dependencies(self.default_tools),
        )

        console.print(conf_table, end="\n\n")

    def _show_locations(self, console: Console):
        loc_table = Table(
            title="Persisted Locations", show_header=True, header_style="bold green"
        )
        loc_table.add_column("Item", style="dim")
        loc_table.add_column("Path", style="blue")
        loc_table.add_column("Items", justify="right", style="dim")

        data_root = self.pipe.data_path if self.pipe.data_path else None
        if data_root is None:
            loc_table.add_row("Data location", "Not set", "-")
            console.print(loc_table, end="\n\n")
            return

        n = (
            sum(1 for _ in data_root.iterdir())
            if data_root.is_dir() and data_root.exists()
            else 0
        )
        loc_table.add_row("Data location", str(data_root), str(n))
        console.print(loc_table, end="\n\n")

    def _show_initial_messages(self, console: Console):
        msg_table = Table(
            title="Initial Messages", show_header=True, header_style="bold yellow"
        )
        msg_table.add_column("Type", style="dim")
        msg_table.add_column("Content")
        if Role.SYSTEM not in {m.role for m in self.messages}:
            self.messages = [Message(role=Role.SYSTEM, content="None")] + self.messages

        for m in self.messages:
            if m.role == Role.USER:
                msg_table.add_row("User", m.content)
                msg_table.add_row("", "")
                continue
            msg_table.add_row("System", m.content)
            msg_table.add_row("", "")

        console.print(msg_table)
        self.messages.clear()
