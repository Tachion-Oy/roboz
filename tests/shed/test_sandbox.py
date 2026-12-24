from pathlib import Path

import pytest
from roboz.shed.models import (
    ApplyPatch,
    GuardFileSingle,
    GuardStatus,
    Operation,
    ParseError,
)
from roboz.shed.sandbox import PermissionPolicy, Sandbox
from roboz import runtime
from roboz.models import Str
from roboz.shed.tools import get_apply_patch
from roboz.shed.tools.guard import guard_items

from roboz.shed.tools.contexts import GuardContext


def _guard(policy, location, operation, *, pipe=None):
    return guard_items(
        items_to_guard=[
            GuardFileSingle(
                operation=operation,
                location=location.resolve(),
                value=Str(value="payload"),
            )
        ],
        original_input=Str(value="request"),
        ctx=GuardContext(
            base=policy.base,
            takes_precedence=policy.takes_precedence,
            allow=list(policy.allow),
            deny=list(policy.deny),
            ask=list(policy.ask),
            default_verdict=policy.default_verdict,
            pipe=pipe,
        ),
    )


def test_constructs_unscoped_sandbox_with_layout_configuration(tmp_path):
    sandbox = Sandbox(
        tmp_path,
        shared="workspace",
        logs=Path("conversation_logs"),
        memory=Path("persistent_memory"),
    )

    assert sandbox.root == tmp_path
    assert sandbox.shared == tmp_path / "workspace"
    assert sandbox.logs == Path("conversation_logs")
    assert sandbox.memory == Path("persistent_memory")
    assert sandbox.scope is None
    assert not list(tmp_path.iterdir())


def test_resolved_paths_require_a_scope_only_for_project_access(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sandbox = Sandbox(Path("root"), shared="team/work")
    assert sandbox.root == tmp_path / "root"
    assert sandbox.readonly == sandbox.root / "readonly"
    assert sandbox.shared == sandbox.root / "team/work"
    assert sandbox.projects == sandbox.root / "projects"
    with pytest.raises(ValueError, match="configure_scope"):
        _ = sandbox.project_dir()
    with pytest.raises(ValueError, match="configure_scope"):
        sandbox.artifact_dir("notes")
    assert not list(tmp_path.iterdir())


def test_copy_preserves_layout_and_revalidates_under_another_root(tmp_path):
    root, other = tmp_path / "root", tmp_path / "other"
    external = tmp_path / "logs"
    original = Sandbox(
        root, "refs", "team", "jobs", external,
        Path("history"), Path("notes"), scope="one",
    )
    same = original.copy()
    moved = original.copy(root=other)
    assert original != same
    assert same.project_dir() == original.project_dir()
    assert moved.scope == "one"
    assert moved.readonly == other / "refs"
    assert moved.shared == other / "team"
    assert moved.project_logs_dir() == external
    assert moved.project_snapshots_dir() == other / "jobs/one/history"
    assert moved.project_memory_dir() == other / "jobs/one/notes"
    moved.configure_scope("two")
    assert original.scope == "one"
    assert not list(tmp_path.iterdir())

    (other / "jobs").mkdir(parents=True)
    (other / "jobs/one").symlink_to("elsewhere", target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        original.copy(root=other)
    assert original.project_dir() == root / "jobs/one"


def test_unscoped_copy_can_be_configured_independently(tmp_path):
    original = Sandbox(tmp_path)
    copied = original.copy()
    assert copied.scope is None
    copied.configure_scope("two")
    assert original.scope is None
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "name", ["root", "readonly", "shared", "projects", "logs", "snapshots", "memory", "scope"]
)
def test_configuration_is_read_only(tmp_path, name):
    with pytest.raises(AttributeError):
        setattr(Sandbox(tmp_path), name, "other")


@pytest.mark.parametrize("original_scope", [None, "original"])
def test_for_project_preserves_layout_and_keeps_scopes_independent(
    tmp_path, original_scope
):
    sandbox = Sandbox(
        tmp_path / "root",
        readonly="references",
        shared="team",
        projects="jobs",
        logs=Path("conversations"),
        snapshots=Path("summaries"),
        memory=Path("knowledge"),
        scope=original_scope,
    )
    first = sandbox.for_project("one")
    second = sandbox.for_project("two")

    assert first is not sandbox and second is not sandbox and first is not second
    assert sandbox.scope == original_scope
    for scoped, slug in ((first, "one"), (second, "two")):
        project = tmp_path / "root/jobs" / slug
        assert scoped.readonly == tmp_path / "root/references"
        assert scoped.shared == tmp_path / "root/team"
        assert scoped.project_dir() == project
        assert scoped.project_logs_dir() == project / "conversations"
        assert scoped.project_snapshots_dir() == project / "summaries"
        assert scoped.project_memory_dir() == project / "knowledge"
    second.configure_scope("three")
    assert first.project_dir() == tmp_path / "root/jobs/one"
    assert sandbox.scope == original_scope
    assert not sandbox.root.exists()


@pytest.mark.parametrize("slug", ["one", "two"])
def test_for_project_permissions_allow_only_the_selected_project(tmp_path, slug):
    sandbox = Sandbox(tmp_path / "root", projects="jobs")
    policy = sandbox.for_project(slug).permissions()
    for project in ("one", "two"):
        result = _guard(
            policy, sandbox.projects / project / "file.txt", Operation.CREATE
        )
        expected = GuardStatus.ALLOWED if project == slug else GuardStatus.DENIED
        assert result.status == expected
    assert sandbox.scope is None
    assert not sandbox.root.exists()


@pytest.mark.parametrize(
    "slug,memory",
    [("", "memory"), ("../escape", "memory"), ("one", "../escape"), ("one", "logs")],
)
def test_for_project_validates_without_changing_source(tmp_path, slug, memory):
    sandbox = Sandbox(tmp_path / "root", memory=Path(memory))
    with pytest.raises(ValueError):
        sandbox.for_project(slug)
    assert sandbox.scope is None
    assert not sandbox.root.exists()


@pytest.mark.parametrize("target_exists", [False, True])
def test_for_project_rejects_symbolic_link_aliases(tmp_path, target_exists):
    sandbox = Sandbox(tmp_path, projects="jobs", scope="original")
    sandbox.projects.mkdir()
    target = sandbox.projects / "other"
    if target_exists:
        target.mkdir()
    (sandbox.projects / "alias").symlink_to("other", target_is_directory=True)

    with pytest.raises(ValueError, match="symbolic link"):
        sandbox.for_project("alias")
    with pytest.raises(ValueError, match="symbolic link"):
        sandbox.configure_scope("alias")
    assert sandbox.scope == "original"
    assert target.exists() == target_exists


def test_project_alias_added_after_configuration_cannot_redirect_paths(tmp_path):
    sandbox = Sandbox(tmp_path).for_project("alias")
    target = sandbox.projects / "other"
    target.mkdir(parents=True)
    (sandbox.projects / "alias").symlink_to(target, target_is_directory=True)

    with pytest.raises(ValueError, match="symbolic link"):
        sandbox.permissions()
    with pytest.raises(ValueError, match="symbolic link"):
        sandbox.project_logs_dir()


def test_configure_scope_preserves_policy_and_validates_before_mutation(tmp_path):
    sandbox = Sandbox(tmp_path, projects="jobs")
    with pytest.raises(ValueError, match="configure_scope"):
        sandbox.permissions()
    sandbox.configure_scope("one")
    assert sandbox.project_dir() == tmp_path / "jobs/one"
    captured = sandbox.copy()
    for invalid in ("", "..", "../escape", "nested/folder", str(tmp_path)):
        with pytest.raises(ValueError):
            sandbox.configure_scope(invalid)
        assert sandbox.scope == "one"
    sandbox.configure_scope("two")
    assert captured.scope == "one"
    assert sandbox.scope == "two"
    assert not list(tmp_path.iterdir())


def test_sandbox_names_and_persistence_are_independently_configurable(tmp_path):
    sandbox = Sandbox(
        tmp_path / "root",
        readonly="references",
        shared="team",
        projects="jobs",
        logs=tmp_path / "separate-logs",
        snapshots=Path("summaries"),
        memory=Path("knowledge"),
    )
    sandbox.configure_scope("research")
    project_root = sandbox.project_dir()
    assert project_root == tmp_path / "root/jobs/research"
    assert sandbox.project_logs_dir() == tmp_path / "separate-logs"
    assert sandbox.project_snapshots_dir() == project_root / "summaries"
    assert sandbox.artifact_dir("reports/draft") == (project_root / "reports/draft")
    assert sandbox.shared == tmp_path / "root/team"
    assert not sandbox.root.exists()
    with pytest.raises(ValueError, match="inside"):
        sandbox.artifact_dir("../escape")
    with pytest.raises(ValueError, match="overlap"):
        Sandbox(
            tmp_path, snapshots=Path("summaries"), memory=Path("summaries/nested"),
            scope="one",
        )
    with pytest.raises(ValueError, match="overlap"):
        Sandbox(tmp_path, shared="readonly/nested")


@pytest.mark.parametrize(
    ("field", "accessor"),
    [
        ("logs", "project_logs_dir"),
        ("snapshots", "project_snapshots_dir"),
        ("memory", "project_memory_dir"),
    ],
)
def test_sandbox_accepts_nested_relative_persistence_without_creating_dirs(
    tmp_path: Path, field: str, accessor: str
):
    sandbox = Sandbox(tmp_path / "sandbox", **{field: Path("storage/nested")})
    sandbox.configure_scope("research")
    method = getattr(sandbox, accessor)
    assert method() == sandbox.project_dir() / "storage/nested"
    assert not sandbox.root.exists()


@pytest.mark.parametrize("field", ["logs", "snapshots", "memory"])
@pytest.mark.parametrize("path", ["../escape", "nested/../../escape", "."])
def test_sandbox_rejects_relative_persistence_outside_project(
    tmp_path: Path, field: str, path: str
):
    sandbox = Sandbox(tmp_path / "sandbox", **{field: Path(path)})
    with pytest.raises(ValueError, match="inside"):
        sandbox.configure_scope("research")
    assert not tmp_path.joinpath("sandbox").exists()


@pytest.mark.parametrize(
    ("field", "accessor"),
    [
        ("logs", "project_logs_dir"),
        ("snapshots", "project_snapshots_dir"),
        ("memory", "project_memory_dir"),
    ],
)
def test_sandbox_rejects_escaping_persistence_symlink(
    tmp_path: Path, field: str, accessor: str
):
    sandbox = Sandbox(tmp_path / "sandbox", **{field: Path("linked/nested")})
    sandbox.configure_scope("research")
    project_root = sandbox.project_dir()
    project_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (project_root / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="inside"):
        getattr(sandbox, accessor)()
    assert not (outside / "nested").exists()


@pytest.mark.parametrize(
    ("field", "accessor"),
    [
        ("logs", "project_logs_dir"),
        ("snapshots", "project_snapshots_dir"),
        ("memory", "project_memory_dir"),
    ],
)
def test_sandbox_accepts_absolute_external_persistence(
    tmp_path: Path, field: str, accessor: str
):
    outside = tmp_path / "outside"
    sandbox = Sandbox(tmp_path / "sandbox", **{field: outside / "nested/../storage"})
    sandbox.configure_scope("research")
    assert getattr(sandbox, accessor)() == outside / "storage"
    assert not sandbox.root.exists()
    assert not outside.exists()


@pytest.mark.parametrize(
    ("field", "accessor"),
    [
        ("logs", "project_logs_dir"),
        ("snapshots", "project_snapshots_dir"),
        ("memory", "project_memory_dir"),
    ],
)
@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_sandbox_rejects_overlapping_persistence(
    tmp_path: Path, field: str, accessor: str, absolute: bool, nested: bool
):
    sandbox = Sandbox(tmp_path / "sandbox")
    sandbox.configure_scope("research")
    other = "memory" if field == "logs" else "logs"
    path = Path(other) / "nested" if nested else Path(other)
    if absolute:
        path = sandbox.project_dir() / path
    with pytest.raises(ValueError, match="overlap"):
        changed = Sandbox(sandbox.root, scope="research", **{field: path})
        getattr(changed, accessor)()
    assert not sandbox.root.exists()


@pytest.mark.parametrize("project_scoped", [False, True])
def test_policy_denies_escape_and_symlink_target(tmp_path: Path, project_scoped):
    root = tmp_path / "sandbox"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    (root / "link.txt").symlink_to(outside)
    sandbox = Sandbox(root)
    if project_scoped:
        sandbox.configure_scope("research")
    policy = sandbox.permissions() if project_scoped else PermissionPolicy.local(root)
    entry, guard, execute = get_apply_patch(**policy.tool_options(runtime.EventPipe()))
    for path in [outside, root / ".." / "outside.txt", root / "link.txt"]:
        prepared = entry(
            ApplyPatch(path=str(path), old_string="", new_string="changed"), []
        )
        if isinstance(prepared, ParseError):
            assert "Symlinks are unsupported" in prepared.message
            assert not guard.chain_condition(prepared)
        else:
            result = guard(prepared, [])
            assert result.status == GuardStatus.DENIED
            assert not execute.chain_condition(result)
    assert outside.read_text() == "private"
    prepared = entry(
        ApplyPatch(
            path=str((sandbox.project_dir() if project_scoped else root) / "new.txt"),
            old_string="",
            new_string="created",
        ),
        [],
    )
    assert guard(prepared, []).status == GuardStatus.ALLOWED


@pytest.mark.parametrize(
    "area,operation,allowed",
    [
        ("references", Operation.READ, True),
        ("team", Operation.READ, True),
        ("work/other", Operation.READ, True),
        ("work/my-project", Operation.CREATE, True),
        ("work/my-project", Operation.DELETE, True),
        ("references", Operation.CREATE, False),
        ("work/other", Operation.DELETE, False),
        ("../outside", Operation.READ, False),
        ("../outside", Operation.CREATE, False),
    ],
)
def test_configured_sandbox_permission_boundaries(tmp_path, area, operation, allowed):
    sandbox = Sandbox(
        tmp_path / "root", readonly="references", shared="team", projects="work"
    )
    sandbox.configure_scope("my-project")
    policy = sandbox.permissions()
    result = _guard(policy, policy.base / area / "file.txt", operation)
    assert result.status == (GuardStatus.ALLOWED if allowed else GuardStatus.DENIED)


@pytest.mark.parametrize(
    "reply,expected", [("yes", GuardStatus.ALLOWED), ("no", GuardStatus.DENIED)]
)
def test_shared_writes_require_confirmation(tmp_path, monkeypatch, reply, expected):
    sandbox = Sandbox(tmp_path / "root")
    sandbox.configure_scope("my-project")
    policy = sandbox.permissions()
    prompts = []

    def interact(message, *, with_reply):
        assert with_reply
        prompts.append(message)
        return Str(value=reply)

    monkeypatch.setattr(runtime, "interact_with_user", interact)
    result = _guard(
        policy,
        sandbox.shared / "file.txt",
        Operation.CREATE,
        pipe=runtime.EventPipe(),
    )
    assert result.status == expected and len(prompts) == 1


@pytest.mark.parametrize(
    "projects,shared,slug,sibling",
    [
        ("projects", "shared", "*", "projects/other"),
        ("projects", "shared", "**", "projects/other/nested"),
        ("projects", "team?", "mine", "team1"),
        ("work[ab]", "shared", "mine", "worka/mine"),
    ],
)
def test_project_permission_paths_treat_globs_as_literal_names(
    tmp_path, monkeypatch, projects, shared, slug, sibling
):
    prompts = []
    monkeypatch.setattr(
        runtime,
        "interact_with_user",
        lambda *args, **kwargs: Str(value=prompts.append(args) or "yes"),
    )

    sandbox = Sandbox(tmp_path, projects=projects, shared=shared)
    sandbox.configure_scope(slug)
    policy = sandbox.permissions()
    for operation in (Operation.CREATE, Operation.DELETE):
        for location in (
            sandbox.project_dir(),
            sandbox.project_dir() / "file.txt",
        ):
            prompts.clear()
            result = _guard(policy, location, operation, pipe=runtime.EventPipe())
            assert result.status == GuardStatus.ALLOWED
            assert not prompts
        for location in (sandbox.shared, sandbox.shared / "file.txt"):
            prompts.clear()
            result = _guard(policy, location, operation, pipe=runtime.EventPipe())
            assert result.status == GuardStatus.ALLOWED
            assert len(prompts) == 1
        assert (
            _guard(policy, tmp_path / sibling / "file.txt", operation).status
            == GuardStatus.DENIED
        )
