"""Filesystem sandbox layout and derived permissions for agent compositions."""

from dataclasses import dataclass
from glob import escape
from itertools import combinations
from pathlib import Path, PurePosixPath
from typing import TypedDict

from roboz.runtime import EventPipe

from .models import ActionVerdict, Operation, PermissionRule


class ToolOptions(TypedDict):
    """Permission and runtime keyword inputs accepted by guarded file tools."""

    base: Path
    default_verdict: ActionVerdict
    takes_precedence: ActionVerdict
    allow_rules: list[PermissionRule]
    deny_rules: list[PermissionRule]
    ask_rules: list[PermissionRule]
    pipe: EventPipe | None


@dataclass(frozen=True)
class PermissionPolicy:
    """An explicit tool boundary independent of application lifecycle concepts."""

    base: Path
    allow: tuple[PermissionRule, ...] = ()
    deny: tuple[PermissionRule, ...] = ()
    ask: tuple[PermissionRule, ...] = ()
    default_verdict: ActionVerdict = ActionVerdict.deny
    takes_precedence: ActionVerdict = ActionVerdict.deny
    tool_data_dir: Path | None = None

    def __post_init__(self) -> None:
        """Use one canonical base for resolvers and permission matching."""
        if self.base is None:
            raise ValueError("Base is required")
        if not self.base.is_absolute():
            raise ValueError("Base must be absolute")
        base = self.base.resolve()
        if base.is_file():
            raise ValueError("Base needs to be a folder")
        object.__setattr__(self, "base", base)
        storage = self.tool_data_dir
        if storage is not None and (
            base not in storage.parents or storage != storage.resolve()
        ):
            raise ValueError("tool_data_dir must be a resolved path inside the base")

    def _matches(
        self, rules: tuple[PermissionRule, ...], operation: Operation, location: Path
    ) -> bool:
        for rule in rules:
            if operation not in rule.operations:
                continue
            pattern = rule.pattern if isinstance(rule.pattern, str) else rule.pattern()
            path = location
            if not (pattern.startswith("/") or Path(pattern).is_absolute()):
                try:
                    path = location.relative_to(self.base)
                except ValueError:
                    continue
            if pattern.endswith("/**") and path.as_posix() == pattern[:-3]:
                return True
            if PurePosixPath(path.as_posix()).full_match(pattern):
                return True
        return False

    def denial_reason(self, operation: Operation, location: Path) -> str | None:
        """Authorize a resolved location before any interaction with the user."""
        storage = self.tool_data_dir
        if storage is not None and operation in (Operation.CREATE, Operation.DELETE):
            if location.is_relative_to(storage) or (
                operation == Operation.DELETE and storage.is_relative_to(location)
            ):
                return f"Protected tool storage: {location}"

        allow = self._matches(self.allow, operation, location)
        deny = self._matches(self.deny, operation, location)
        if allow and deny:
            verdict = self.takes_precedence
        elif allow:
            verdict = ActionVerdict.allow
        elif deny:
            verdict = ActionVerdict.deny
        else:
            verdict = self.default_verdict
        if verdict == ActionVerdict.deny:
            return f"Denied {operation}: {str(location)!r}"
        return None

    def requires_approval(self, operation: Operation, location: Path) -> bool:
        """Check approval rules only after all required operations are authorized."""
        return self._matches(self.ask, operation, location)

    @classmethod
    def local(cls, base: Path, *, tool_data_dir: Path | None = None) -> "PermissionPolicy":
        """Allow operations inside this root; deny paths outside it.

        These tool guards are not an operating-system sandbox. The demo uses
        read commands and the Python patch tool, without arbitrary shell access.
        """
        return cls(
            base=base.resolve(),
            tool_data_dir=tool_data_dir,
            allow=(
                PermissionRule(
                    "**", {Operation.READ, Operation.CREATE, Operation.DELETE}
                ),
            ),
        )

    def tool_options(self, pipe: EventPipe | None) -> ToolOptions:
        """Bind this permission policy to the owning agent's cancellation pipe."""
        return {
            "base": self.base,
            "default_verdict": self.default_verdict,
            "takes_precedence": self.takes_precedence,
            "allow_rules": list(self.allow),
            "deny_rules": list(self.deny),
            "ask_rules": list(self.ask),
            "pipe": pipe,
        }


def _within(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if (
        not name
        or Path(name).is_absolute()
        or path == root
        or not path.is_relative_to(root)
    ):
        raise ValueError("folder must remain inside its root")
    return path


def _require_disjoint(label: str, *paths: Path) -> None:
    for left, right in combinations(paths, 2):
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise ValueError(f"{label} must not overlap")


class Sandbox:
    """One configurable filesystem scope and its derived tool boundaries.

    This is a tool-level guard, not an operating-system sandbox. Constructing
    or configuring it creates no directories. Configure a scope before asking
    for project paths or permissions. Relative persistence paths must remain
    inside that project; absolute paths explicitly select external storage.
    """

    def __init__(
        self,
        root: Path,
        readonly: str = "readonly",
        shared: str = "shared",
        projects: str = "projects",
        logs: Path = Path("logs"),
        snapshots: Path = Path("snapshots"),
        memory: Path = Path("memory"),
        *,
        tool_data_dir: str = "tool-data",
        scope: str | None = None,
    ) -> None:
        """Validate the layout and optional initial scope without creating folders."""
        self._root = root
        self._readonly = readonly
        self._shared = shared
        self._projects = projects
        self._logs = logs
        self._snapshots = snapshots
        self._memory = memory
        self._tool_data_dir = tool_data_dir
        self._scope: str | None = None
        _require_disjoint(
            "sandbox areas", self.readonly, self.shared, self.projects, self.tool_data_dir
        )
        if scope is not None:
            self.configure_scope(scope)

    def _copy(self, root: Path, scope: str | None) -> "Sandbox":
        return Sandbox(
            root,
            readonly=self._readonly,
            shared=self._shared,
            projects=self._projects,
            logs=self._logs,
            snapshots=self._snapshots,
            memory=self._memory,
            tool_data_dir=self._tool_data_dir,
            scope=scope,
        )

    def copy(self, *, root: Path | None = None) -> "Sandbox":
        """Return an independent sandbox, validating its layout under the chosen root."""
        return self._copy(self._root if root is None else root, self._scope)

    @property
    def scope(self) -> str | None:
        """Return the selected project folder, if configured."""
        return self._scope

    @property
    def root(self) -> Path:
        """Return the absolute sandbox root."""
        return self._root.resolve()

    @property
    def readonly(self) -> Path:
        """Return the reference-file area."""
        return _within(self.root, self._readonly)

    @property
    def shared(self) -> Path:
        """Return the shared working area."""
        return _within(self.root, self._shared)

    @property
    def projects(self) -> Path:
        """Return the parent of project directories."""
        return _within(self.root, self._projects)

    @property
    def tool_data_dir(self) -> Path:
        """Return the shared tool storage area."""
        return _within(self.root, self._tool_data_dir)

    def _resolve_project(self, folder: str) -> Path:
        """Resolve one direct child, rejecting symbolic-link project aliases."""
        if len(Path(folder).parts) != 1:
            raise ValueError("scope must be a single folder name")
        projects = self.projects
        if (projects / folder).is_symlink():
            raise ValueError("project folder must not be a symbolic link")
        return _within(projects, folder)

    def configure_scope(self, folder: str) -> None:
        """Select a direct child of projects without creating directories.

        Permit writes in that folder, require confirmation for shared-area
        writes, and retain read access throughout the sandbox. Other writes
        remain denied. Relative persistence paths use the selected folder.
        Invalid selections leave the previous configuration unchanged.
        """
        project = self._resolve_project(folder)
        self._persistence_paths(project)
        self._scope = folder

    def for_project(self, project_slug: str) -> "Sandbox":
        """Return a validated project-scoped copy without changing this instance.

        Create no directories. Pass the copy to agent construction and retain
        its scope for the lifetime of that agent graph.
        """
        return self._copy(self._root, project_slug)

    @property
    def project(self) -> Path:
        """Return the configured project directory."""
        if self.scope is None:
            raise ValueError("sandbox scope is not configured; call configure_scope()")
        return self._resolve_project(self.scope)

    def _persistence_paths(self, project: Path) -> tuple[Path, Path, Path]:
        """Resolve and validate persistence paths for a project."""

        def resolve(path: Path) -> Path:
            return path.resolve() if path.is_absolute() else _within(project, str(path))

        paths = (
            resolve(self._logs),
            resolve(self._snapshots),
            resolve(self._memory),
        )
        _require_disjoint("persistence folders", *paths)
        return paths

    def permissions(self) -> PermissionPolicy:
        """Read inside the sandbox, write one project, and confirm shared writes.

        Other writes and all paths outside the sandbox are denied. Deriving
        the tool policy creates no directories and starts no runtime work.
        Configured folder names are literal, including glob metacharacters.
        """
        project = self.project
        writes = {Operation.CREATE, Operation.DELETE}
        project_pattern = escape(project.relative_to(self.root).as_posix())
        shared_pattern = escape(self.shared.relative_to(self.root).as_posix())
        shared = (
            PermissionRule(shared_pattern, writes),
            PermissionRule(f"{shared_pattern}/**", writes),
        )
        return PermissionPolicy(
            base=self.root,
            tool_data_dir=self.tool_data_dir,
            allow=(
                PermissionRule("**", {Operation.READ}),
                PermissionRule(project_pattern, writes),
                PermissionRule(f"{project_pattern}/**", writes),
                *shared,
            ),
            ask=shared,
            takes_precedence=ActionVerdict.allow,
        )

    @property
    def logs(self) -> Path:
        """Return the configured project's conversation-log root."""
        return self._persistence_paths(self.project)[0]

    @property
    def snapshots(self) -> Path:
        """Return the configured project's conversation snapshot root."""
        return self._persistence_paths(self.project)[1]

    @property
    def memory(self) -> Path:
        """Return the configured project's consolidated memory root."""
        return self._persistence_paths(self.project)[2]

    def artifact(self, name: str) -> Path:
        """Resolve an additional artifact folder without creating it."""
        return _within(self.project, name)
