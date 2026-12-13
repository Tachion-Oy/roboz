"""Configured tool and skill capabilities for Shed agent definitions."""

import math
from _thread import LockType
from collections.abc import Collection
from pathlib import Path
from threading import Lock
from typing import cast

from roboz.shed.identifiers import (
    CONSOLIDATE_MEMORY_TOOL_NAME,
    PURGE_LOGS_TOOL_NAME,
    PURGE_MEMORY_TOOL_NAME,
    PURGE_SNAPSHOTS_TOOL_NAME,
    SLEEP_TOOL_NAME,
    SNAPSHOT_CONVERSATIONS_TOOL_NAME,
    STOP_WHEN_WATCHED_AGENTS_INACTIVE_TOOL_NAME,
)
from roboz.shed.skills import (
    FilesystemContext,
    context_maintenance_skill,
    filesystem_skill,
    pdf_skill,
)
from roboz.shed.tools import get_compactify_messages_when_needed_tool
from roboz.shed.tools.compactification import (
    DEFAULT_MAX_CHARS_TOLERANCE_PERCENT,
    DEFAULT_THRESHOLD_PERCENT,
)
from roboz.shed.tools.consolidate_memory import consolidate_memory
from roboz.shed.tools.contexts import (
    ConsolidateMemoryContext,
    PurgeFilesContext,
    SleepContext,
    SnapshotConversationsContext,
    StopWhenWatchedAgentsInactiveContext,
)
from roboz.shed.tools.purge_files import purge_files
from roboz.shed.tools.shell_command import get_run_shell_command
from roboz.shed.tools.sleep import sleep
from roboz.shed.tools.safe_scripts import (
    RemoteScriptContext,
    ScriptSocketDependency,
    SafeScriptContext,
    run_shell_script,
)
from roboz.shed.tools.bash_runner import (
    DEFAULT_TIMEOUT_S,
    DEFAULT_MAX_OUTPUT_BYTES,
    ExecutionPolicy,
)
from roboz.shed.tools.safe_scripts.protocol import (
    require_linux_transport,
)
from roboz.shed.tools.stop_when_watched_agents_inactive import (
    stop_when_watched_agents_inactive,
)
from roboz.shed.tools.snapshot_conversations import snapshot_conversations
from roboz.shed.sandbox import Sandbox
from roboz.agent import DefaultTool
from roboz.deployment import (
    Capability,
    SkillLoading,
    DeployableAgent,
    RequiredAttributeType,
    RequiredAttributes,
)
from roboz.llm import EndpointLike, LLMEndpoint, LLMEndpointRoute, MockLLMEndpoint
from roboz.runtime import EventPipe
from roboz.skill import Skill
from roboz.tooling import Tool
from roboz.tools import stop


class SafeScripts(Capability):
    """Bind trusted Bash scripts locally or through a private Linux host socket.

    The deployment must protect the script directory and its helper files from
    agent writes. Scripts run with the local or serving process's privileges.
    Remote execution settings and working directories belong to the host.
    """

    def __init__(
        self,
        *,
        selectable: bool = False,
        scripts_dir: Path | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        env_allowlist: tuple[str, ...] = (),
        socket_path: Path | None = None,
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="safe_scripts", selectable=selectable)
        self.scripts_dir = scripts_dir
        self.timeout_s = timeout_s
        self.max_output_bytes = max_output_bytes
        self.env_allowlist = env_allowlist
        self.socket_path = socket_path
        self._execution_lock: LockType = Lock()
        if (self.scripts_dir is None) == (self.socket_path is None):
            raise ValueError("supply exactly one of scripts_dir or socket_path")
        ExecutionPolicy(self.timeout_s, self.max_output_bytes, self.env_allowlist)
        if self.socket_path is not None:
            require_linux_transport()
            if (self.timeout_s, self.max_output_bytes, self.env_allowlist) != (
                DEFAULT_TIMEOUT_S,
                DEFAULT_MAX_OUTPUT_BYTES,
                (),
            ):
                raise ValueError("remote execution settings belong to the host service")

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the sandbox layout only for local execution."""
        return {"sandbox": Sandbox} if self.socket_path is None else {}

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Tool, ...]:
        """Bind a fresh script tool to this run's events and execution target."""
        ctx: SafeScriptContext | RemoteScriptContext
        if self.socket_path is not None:
            ctx = RemoteScriptContext(ScriptSocketDependency(self.socket_path), pipe)
        else:
            assert self.scripts_dir is not None
            sandbox = cast(Sandbox, agent.sandbox)
            ctx = SafeScriptContext(
                scripts_dir=self.scripts_dir,
                cwd=sandbox.resolved_root,
                pipe=pipe,
                timeout_s=self.timeout_s,
                max_output_bytes=self.max_output_bytes,
                env_allowlist=self.env_allowlist,
                execution_lock=self._execution_lock,
            )
        return (run_shell_script(ctx).copy(),)


class ShellCommands(Capability):
    """Bind arbitrary Bash commands that run only after the user approves each one.

    Commands run in the sandbox root with this application's privileges, its
    `PATH`, and otherwise only the allowed environment variables. The approval
    prompt is the only guard; it cannot be disabled.
    """

    def __init__(
        self,
        *,
        selectable: bool = False,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        env_allowlist: tuple[str, ...] = (),
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="shell_commands", selectable=selectable)
        self.policy = ExecutionPolicy(timeout_s, max_output_bytes, env_allowlist)

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the owning agent's configured sandbox."""
        return {"sandbox": Sandbox}

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Tool, ...]:
        """Bind the approval chain to the sandbox root and this run's pipe."""
        sandbox = cast(Sandbox, agent.sandbox)
        return tuple(
            get_run_shell_command(
                base=sandbox.resolved_root, pipe=pipe, policy=self.policy
            )
        )


_ENDPOINT_TYPES = (LLMEndpoint, MockLLMEndpoint, LLMEndpointRoute)
_AGENT_ENDPOINT_REQUIRED: RequiredAttributes = {
    "agent_endpoint": _ENDPOINT_TYPES,
}


class Filesystem(Capability):
    """Bind guarded commands, patches, and image reading as one filesystem skill.

    The skill loads automatically unless ``loading`` says on demand.
    """

    def __init__(self, *, loading: SkillLoading = SkillLoading.AUTOMATIC) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="filesystem", loading=loading)

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the owning agent's configured sandbox."""
        return {"sandbox": Sandbox}

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Skill, ...]:
        """Construct all tool chains with this agent's permissions and event pipe."""
        sandbox = cast(Sandbox, agent.sandbox)
        skill = filesystem_skill(
            FilesystemContext(permissions=sandbox.permissions(), pipe=pipe)
        )
        return (skill,)


class Pdf(Capability):
    """Bind PDF reading as a guarded skill."""

    def __init__(self, *, loading: SkillLoading = SkillLoading.AUTOMATIC) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="pdf", loading=loading)

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the owning agent's configured sandbox."""
        return {"sandbox": Sandbox}

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Skill, ...]:
        """Bind PDF reading to the owner's file permissions."""
        sandbox = cast(Sandbox, agent.sandbox)
        return (pdf_skill(**sandbox.permissions().tool_options(pipe)),)


class Compactification(Capability):
    """Automatic context compaction, bound to the selected or owning endpoint."""

    def __init__(
        self,
        *,
        endpoint: EndpointLike | None = None,
        threshold_percent: float = DEFAULT_THRESHOLD_PERCENT,
        timeout_s: float | None = None,
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="compactification")
        self.endpoint = endpoint
        self.threshold_percent = threshold_percent
        self.timeout_s = timeout_s

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the owner's endpoint only when no override is configured."""
        return _AGENT_ENDPOINT_REQUIRED if self.endpoint is None else {}

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[DefaultTool, ...]:
        """Use the configured endpoint, falling back to the agent's endpoint."""
        endpoint = (
            self.endpoint
            if self.endpoint is not None
            else cast(EndpointLike, agent.agent_endpoint)
        )
        return (
            DefaultTool(
                get_compactify_messages_when_needed_tool(
                    endpoint=endpoint,
                    threshold_percent=self.threshold_percent,
                    timeout_s=self.timeout_s,
                    pipe=pipe,
                )
            ),
        )


class ContextMaintenance(Capability):
    """Context window status and on-demand compaction as a skill.

    Pass the automatic ``Compactification`` threshold so the reported headroom
    matches it. The endpoint defaults to the owning agent's model.
    """

    def __init__(
        self,
        *,
        endpoint: EndpointLike | None = None,
        threshold_percent: float = DEFAULT_THRESHOLD_PERCENT,
        timeout_s: float | None = None,
        loading: SkillLoading = SkillLoading.AUTOMATIC,
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="context_maintenance", loading=loading)
        self.endpoint = endpoint
        self.threshold_percent = threshold_percent
        self.timeout_s = timeout_s

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the owner's endpoint only when no override is configured."""
        return _AGENT_ENDPOINT_REQUIRED if self.endpoint is None else {}

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Skill, ...]:
        """Use the configured endpoint, falling back to the agent's endpoint."""
        endpoint = (
            self.endpoint
            if self.endpoint is not None
            else cast(EndpointLike, agent.agent_endpoint)
        )
        return (
            context_maintenance_skill(
                endpoint=endpoint,
                threshold_percent=self.threshold_percent,
                pipe=pipe,
                timeout_s=self.timeout_s,
            ),
        )


class ConversationSnapshots(Capability):
    """Automatic bounded snapshots of the selected agents' conversations.

    The endpoint defaults to the owning agent's model. Timeout is in seconds;
    summary tolerance is a finite, non-negative percentage above max_chars.
    """

    def __init__(
        self,
        *,
        endpoint: EndpointLike | None = None,
        token_growth_threshold: int = 20000,
        max_chars: int = 8000,
        max_chars_tolerance_percent: float = DEFAULT_MAX_CHARS_TOLERANCE_PERCENT,
        timeout_s: float = 300.0,
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="conversation_snapshots")
        self.endpoint = endpoint
        self.token_growth_threshold = token_growth_threshold
        self.max_chars = max_chars
        self.max_chars_tolerance_percent = max_chars_tolerance_percent
        self.timeout_s = timeout_s
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be greater than zero")
        if (
            not math.isfinite(self.max_chars_tolerance_percent)
            or self.max_chars_tolerance_percent < 0
        ):
            raise ValueError(
                "max_chars_tolerance_percent must be finite and non-negative"
            )

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Declare project, watched-name, and optional endpoint inputs."""
        required: dict[str, RequiredAttributeType] = {
            "sandbox": Sandbox,
            "watched_agent_names": Collection,
        }
        if self.endpoint is None:
            required.update(_AGENT_ENDPOINT_REQUIRED)
        return required

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[DefaultTool, ...]:
        """Bind snapshotting to its chosen model and the owning agent's pipe."""
        sandbox = cast(Sandbox, agent.sandbox)
        watched_agent_names = cast(Collection[str], agent.watched_agent_names)
        endpoint = (
            self.endpoint
            if self.endpoint is not None
            else cast(EndpointLike, agent.agent_endpoint)
        )
        return (
            DefaultTool(
                snapshot_conversations(
                    SnapshotConversationsContext(
                        endpoint=endpoint,
                        conversation_root=sandbox.project_logs_dir(),
                        snapshot_root=sandbox.project_snapshots_dir(),
                        memory_root=sandbox.project_memory_dir(),
                        agent_names=set(watched_agent_names),
                        token_growth_threshold=self.token_growth_threshold,
                        max_chars=self.max_chars,
                        max_chars_tolerance_percent=self.max_chars_tolerance_percent,
                        timeout_s=self.timeout_s,
                        pipe=pipe,
                    )
                ).copy(name=SNAPSHOT_CONVERSATIONS_TOOL_NAME)
            ),
        )


class MemoryConsolidation(Capability):
    """Automatic consolidation of pending snapshots into durable memory.

    The endpoint defaults to the owning agent's model. Age and timeout are in
    seconds; summary tolerance is a finite, non-negative percentage above max_chars.
    """

    def __init__(
        self,
        *,
        endpoint: EndpointLike | None = None,
        min_pending_snapshots: int = 3,
        max_pending_age_seconds: float = 86400.0,
        max_chars: int = 12000,
        max_chars_tolerance_percent: float = DEFAULT_MAX_CHARS_TOLERANCE_PERCENT,
        timeout_s: float = 300.0,
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="memory_consolidation")
        self.endpoint = endpoint
        self.min_pending_snapshots = min_pending_snapshots
        self.max_pending_age_seconds = max_pending_age_seconds
        self.max_chars = max_chars
        self.max_chars_tolerance_percent = max_chars_tolerance_percent
        self.timeout_s = timeout_s
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be greater than zero")
        if (
            not math.isfinite(self.max_chars_tolerance_percent)
            or self.max_chars_tolerance_percent < 0
        ):
            raise ValueError(
                "max_chars_tolerance_percent must be finite and non-negative"
            )

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Declare project, watched-name, and optional endpoint inputs."""
        required: dict[str, RequiredAttributeType] = {
            "sandbox": Sandbox,
            "watched_agent_names": Collection,
        }
        if self.endpoint is None:
            required.update(_AGENT_ENDPOINT_REQUIRED)
        return required

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[DefaultTool, ...]:
        """Bind consolidation to its chosen model and the owning agent's pipe."""
        sandbox = cast(Sandbox, agent.sandbox)
        watched_agent_names = cast(Collection[str], agent.watched_agent_names)
        endpoint = (
            self.endpoint
            if self.endpoint is not None
            else cast(EndpointLike, agent.agent_endpoint)
        )
        return (
            DefaultTool(
                consolidate_memory(
                    ConsolidateMemoryContext(
                        endpoint=endpoint,
                        snapshot_root=sandbox.project_snapshots_dir(),
                        memory_root=sandbox.project_memory_dir(),
                        conversation_root=sandbox.project_logs_dir(),
                        agent_names=set(watched_agent_names),
                        min_pending_snapshots=self.min_pending_snapshots,
                        max_pending_age_seconds=self.max_pending_age_seconds,
                        max_chars=self.max_chars,
                        max_chars_tolerance_percent=self.max_chars_tolerance_percent,
                        timeout_s=self.timeout_s,
                        pipe=pipe,
                    )
                ).copy(name=CONSOLIDATE_MEMORY_TOOL_NAME)
            ),
        )


class ArtifactRetention(Capability):
    """Automatic retention limits for project logs, snapshots, and memory."""

    def __init__(
        self,
        *,
        max_log_files: int = 500,
        max_snapshot_files: int = 100,
        max_memory_files: int = 10,
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="artifact_retention")
        self.max_log_files = max_log_files
        self.max_snapshot_files = max_snapshot_files
        self.max_memory_files = max_memory_files

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the owning agent's project sandbox."""
        return {"sandbox": Sandbox}

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[DefaultTool, ...]:
        """Bind retention to the selected project without requiring a model."""
        sandbox = cast(Sandbox, agent.sandbox)
        return (
            DefaultTool(
                purge_files(
                    PurgeFilesContext(
                        folders=[sandbox.project_logs_dir()],
                        pattern="*.json",
                        max_files=self.max_log_files,
                    )
                ).copy(name=PURGE_LOGS_TOOL_NAME)
            ),
            DefaultTool(
                purge_files(
                    PurgeFilesContext(
                        folders=[sandbox.project_snapshots_dir()],
                        pattern="*.md",
                        max_files=self.max_snapshot_files,
                        prune_empty_directories=True,
                    )
                ).copy(name=PURGE_SNAPSHOTS_TOOL_NAME)
            ),
            DefaultTool(
                purge_files(
                    PurgeFilesContext(
                        folders=[sandbox.project_memory_dir()],
                        pattern="*.md",
                        max_files=self.max_memory_files,
                    )
                ).copy(name=PURGE_MEMORY_TOOL_NAME)
            ),
        )


class MaintenanceCadence(Capability):
    """Wait between cycles while watched conversations are active; stop when idle.

    Place this after maintenance capabilities so their work runs before waiting.
    Waiting observes the owning agent's cancellation independently of any model.
    """

    def __init__(
        self,
        *,
        seconds: float = 120.0,
    ) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="maintenance_cadence")
        self.seconds = seconds

    @property
    def required_attributes(self) -> RequiredAttributes:
        """Require the project and conversations observed between cycles."""
        return {
            "sandbox": Sandbox,
            "watched_agent_names": Collection,
        }

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[DefaultTool, ...]:
        """Bind cadence and inactive-agent stopping to cancellation state."""
        sandbox = cast(Sandbox, agent.sandbox)
        watched_agent_names = cast(Collection[str], agent.watched_agent_names)
        return (
            DefaultTool(
                stop_when_watched_agents_inactive(
                    StopWhenWatchedAgentsInactiveContext(
                        conversation_root=sandbox.project_logs_dir(),
                        agent_names=set(watched_agent_names),
                    )
                ).copy(name=STOP_WHEN_WATCHED_AGENTS_INACTIVE_TOOL_NAME)
            ),
            DefaultTool(
                sleep(
                    SleepContext(
                        pipe=pipe,
                        seconds=self.seconds,
                        conversation_root=sandbox.project_logs_dir(),
                        agent_names=set(watched_agent_names),
                    )
                ).copy(name=SLEEP_TOOL_NAME)
            ),
        )


class Stop(Capability):
    """Let the model end the run with its final answer."""

    def __init__(self) -> None:
        """Name the capability after its tool."""
        super().__init__(name="stop")

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Tool, ...]:
        """Return the stop tool."""
        return (stop,)


class Sleep(Capability):
    """Let the model wait for background work, such as parallel subagents.

    The model may choose each wait's length; ``seconds`` is the default. The
    run's cancellation and the user's interrupt end a wait.
    """

    def __init__(self, *, seconds: float = 20.0) -> None:
        """Keep configuration for fresh runtime bindings on each build."""
        super().__init__(name="sleep")
        self.seconds = seconds

    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Tool, ...]:
        """Bind the wait to this run's pipe."""
        return (sleep(SleepContext(pipe=pipe, seconds=self.seconds)).copy(),)
