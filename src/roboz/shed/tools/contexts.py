"""Concrete contexts and caller-owned state for Shed tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from roboz.shed.models import ActionVerdict, PermissionRule
from roboz.dependencies import ExternalDependency
from roboz.llm import EndpointLike
from roboz.models.truncation import TruncationSpec
from roboz.runtime import EventPipe
from roboz.tooling.context import HasExternalDependencies

if TYPE_CHECKING:
    from roboz.shed.tools.runner import ExecutableCommandCatalog


DEFAULT_MAX_CHARS_TOLERANCE_PERCENT: Final[float] = 15.0


@dataclass(frozen=True, kw_only=True)
class GuardContext:
    """Permission rules and caller-owned controls for a guarded operation."""

    base: Path | None
    takes_precedence: ActionVerdict
    deny: list[PermissionRule]
    allow: list[PermissionRule]
    ask: list[PermissionRule]
    default_verdict: ActionVerdict
    tool_data_dir: Path | None = None
    pipe: EventPipe | None = None

    def __post_init__(self) -> None:
        """Compare recovery storage and guarded targets using resolved paths."""
        data = self.tool_data_dir
        if data is not None and data != data.resolve():
            raise ValueError("tool_data_dir must be an absolute, resolved path")


@dataclass(frozen=True, kw_only=True)
class FileCommandExecutionContext(HasExternalDependencies):
    """Executable bindings and output limits for permitted file commands."""

    truncation: TruncationSpec
    commands: ExecutableCommandCatalog
    tool_data_dir: Path | None = None

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Report declared commands without resolving or running executables."""
        return self.commands.external_dependencies()


@dataclass
class CompactionState:
    """Successful compactions shared by tools bound to the same context."""

    count: int = 0


@dataclass(frozen=True, kw_only=True)
class CompactionContext(HasExternalDependencies):
    """Compaction settings and state, fresh for each constructed context."""

    endpoint: EndpointLike
    threshold_percent: float
    system_prompt: str
    skill_message: str
    pipe: EventPipe | None = None
    timeout_s: float | None = None
    state: CompactionState = field(default_factory=CompactionState)

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Report the summary endpoint without initializing its client."""
        return self.endpoint.external_dependencies()


@dataclass(frozen=True, kw_only=True)
class SnapshotConversationsContext(HasExternalDependencies):
    """Configured artifact locations, summary endpoint, and processing limits."""

    endpoint: EndpointLike
    conversation_root: Path
    snapshot_root: Path
    memory_root: Path
    agent_names: set[str]
    token_growth_threshold: int
    max_chars: int
    max_chars_tolerance_percent: float = DEFAULT_MAX_CHARS_TOLERANCE_PERCENT
    timeout_s: float | None = None
    pipe: EventPipe | None = None

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Report the summary endpoint without reading artifacts or calling it."""
        return self.endpoint.external_dependencies()


@dataclass(frozen=True, kw_only=True)
class ConsolidateMemoryContext(HasExternalDependencies):
    """Configured artifact locations, summary endpoint, and processing limits."""

    endpoint: EndpointLike
    snapshot_root: Path
    memory_root: Path
    conversation_root: Path
    agent_names: set[str]
    min_pending_snapshots: int
    max_pending_age_seconds: float
    max_chars: int
    max_chars_tolerance_percent: float = DEFAULT_MAX_CHARS_TOLERANCE_PERCENT
    timeout_s: float | None = None
    pipe: EventPipe | None = None

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Report the summary endpoint without reading artifacts or calling it."""
        return self.endpoint.external_dependencies()


@dataclass(frozen=True, kw_only=True)
class PurgeFilesContext:
    """Artifact roots, selection pattern, and retention limits."""

    pattern: str
    max_files: int
    folders: list[Path]
    prune_empty_directories: bool = False


@dataclass(frozen=True, kw_only=True)
class StopWhenWatchedAgentsInactiveContext:
    """Watched conversations used to decide when maintenance may stop."""

    conversation_root: Path
    agent_names: set[str]


@dataclass(frozen=True, kw_only=True)
class SleepContext:
    """Default wait, the run's pipe that interrupts it, and optional watched runs."""

    pipe: EventPipe
    seconds: float
    conversation_root: Path | None = None
    agent_names: set[str] = field(default_factory=set)
