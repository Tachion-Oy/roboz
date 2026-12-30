"""Guarded comparisons and deletion preserve native arguments and results."""

import json
import os
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from filesystem_support import permissive_context
from roboz.models import render_content
from roboz import Agent, runtime
from roboz.exceptions import UserInputUnavailableError
from roboz.llm import MockLLMEndpoint
from roboz.models import Role, Str
from roboz.runtime import EventPipe
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext
from roboz.shed.models import ActionVerdict, GuardDenyReason, Operation, PermissionRule
from roboz.shed.tools.cli_commands import FileCommand, get_run_file_command
from roboz.shed.tools.cli_commands import paths
from roboz.shed.tools.cli_commands.command import resolve_command
from roboz.tools import stop


def _invoke(ctx: FilesystemContext, tokens: list) -> str:
    tools = get_run_file_command(ctx)
    agent = Agent(
        name="diff_delete_test",
        system_prompt="Compare or delete the requested files.",
        tools=[*tools, stop],
        agent_endpoint=MockLLMEndpoint(responses=[
            {"action": "run_file_command", "rationale": "Run", "value": tokens},
            {"action": "stop", "rationale": "Done", "value": "ok"},
        ]),
        initial_messages=None,
    )
    _, messages = agent.invoke()
    responses = [json.loads(render_content(m)) for m in messages if m.role == Role.USER]
    return next(
        r["value"] for r in reversed(responses)
        if r.get("caller") == "execute_file_command"
    )


def _resolve(base: Path, tokens: list):
    return resolve_command(base)(FileCommand(value=tokens), [])


def _delete_tokens(command: str) -> list:
    return [("trash", "CMD")] if command == "trash" else [
        ("rm", "CMD"), ("-rf", "FLG")
    ]


@pytest.mark.parametrize("flags, second", [
    ([], "same\n"),
    ([], "different\n"),
    (["-u"], "different\n"),
    (["--unified"], "different\n"),
    (["-q"], "different\n"),
    (["--brief"], "different\n"),
    (["-s"], "same\n"),
    (["--report-identical-files"], "same\n"),
    (["-i", "-w", "--"], "S A M E\n"),
    (["--ignore-case", "--ignore-all-space"], "S A M E\n"),
])
def test_diff_output_and_status_match_native(tmp_path: Path, flags, second) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("same\n")
    b.write_text(second)
    native = subprocess.run(["diff", *flags, str(a), str(b)], capture_output=True)
    result = _invoke(
        permissive_context(tmp_path),
        [
            ("diff", "CMD"), *((flag, "FLG") for flag in flags), ("a", "PTH"), ("b", "PTH")
        ],
    )
    status = "success" if native.returncode == 0 else "failure"
    assert result.startswith(f"Overall: {status} (exit {native.returncode})")
    if native.stdout:
        assert "\n" + native.stdout.decode().rstrip("\n") + "\n--- end:" in result
    else:
        assert "Command completed with no output:" in result


@pytest.mark.parametrize("operands, valid", [
    ([], False), (["a"], False), (["*.txt"], True), (["a", "*.txt"], False),
    (["a", "a"], True), (["b.txt", "a"], True),
])
def test_diff_counts_expanded_operands_and_preserves_order_and_repeats(
    tmp_path: Path, operands, valid,
) -> None:
    for name in ("a", "a.txt", "b.txt"):
        (tmp_path / name).touch()
    resolved = _resolve(tmp_path, [("diff", "CMD"), *((p, "PTH") for p in operands)])
    if not valid:
        assert "exactly two" in resolved.original_input.failure
        assert resolved.original_input.ready is None
        return
    expected = ["a.txt", "b.txt"] if operands == ["*.txt"] else operands
    assert resolved.original_input.ready.argv == ["diff", *(str(tmp_path / p) for p in expected)]
    assert [(i.operation, i.location) for i in resolved.items] == [
        (Operation.READ, tmp_path / p) for p in dict.fromkeys(expected)
    ]


@pytest.mark.parametrize("kind", ["directory", "symlink", "hardlink", "fifo", "missing"])
def test_diff_reuses_reader_restrictions(tmp_path: Path, kind) -> None:
    (tmp_path / "a").touch()
    b = tmp_path / "b"
    if kind == "directory":
        b.mkdir()
    elif kind == "symlink":
        b.symlink_to(tmp_path / "a")
    elif kind == "hardlink":
        b.hardlink_to(tmp_path / "a")
    elif kind == "fifo":
        os.mkfifo(b)
    resolved = _resolve(tmp_path, [("diff", "CMD"), ("a", "PTH"), ("b", "PTH")])
    assert resolved.original_input.failure
    assert resolved.original_input.ready is None


@pytest.mark.parametrize("identical", [False, True])
def test_diff_status_controls_chaining(tmp_path: Path, identical) -> None:
    (tmp_path / "a").write_text("a\n")
    (tmp_path / "b").write_text("a\n" if identical else "b\n")
    result = _invoke(
        permissive_context(tmp_path),
        [
            ("diff", "CMD"), ("a", "PTH"), ("b", "PTH"), ("&&", "CTL"),
            ("touch", "CMD"), ("equal", "PTH"), ("||", "CTL"),
            ("touch", "CMD"), ("different", "PTH"),
        ],
    )
    assert result.startswith("Overall: success")
    assert (tmp_path / "equal").exists() is identical
    assert (tmp_path / "different").exists() is not identical


@pytest.mark.parametrize("tokens", [
    [("diff", "CMD"), ("-r", "FLG")],
    [("diff", "CMD"), ("--unified=2", "FLG")],
    [("diff", "CMD"), ("-u", "FLG"), ("--unified", "FLG")],
    [("diff", "CMD"), ("-", "ARG")],
    [("trash", "CMD")],
    [("trash", "CMD"), ("file", "ARG")],
    [("trash", "CMD"), ("-f", "FLG"), ("file", "PTH")],
    [("rm", "CMD"), ("-rf", "FLG"), ("--recursive", "FLG")],
    [("rm", "CMD"), ("-r", "FLG"), ("-R", "FLG")],
    [("rm", "CMD"), ("--force=yes", "FLG")],
    [("rm", "CMD"), ("-i", "FLG")],
    [("rm", "CMD"), ("file", "ARG")],
    [("rm", "CMD"), ("file", "PTH"), ("-f", "FLG")],
    [("rm", "CMD"), ("--", "FLG"), ("-f", "FLG")],
])
def test_invalid_syntax_never_launches(tmp_path: Path, monkeypatch, tokens) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("Invalid command launched a process")

    monkeypatch.setattr(subprocess, "run", unexpected)
    assert _invoke(permissive_context(tmp_path), tokens).startswith("Overall: failure (exit 1)")


@pytest.fixture
def allow_rm(monkeypatch):
    monkeypatch.setattr(runtime, "interact_with_user", lambda *a, **kw: Str(value="yes"))
    return EventPipe()


@pytest.mark.parametrize("recursive_flag", ["-r", "-R", "--recursive"])
def test_rm_recursively_removes_all_entry_types_without_following_links(
    tmp_path: Path, recursive_flag, allow_rm,
) -> None:
    tree = tmp_path / "tree"
    (tree / ".hidden/nested").mkdir(parents=True)
    (tree / ".hidden/nested/data").write_text("hidden")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("target contents")
    (tree / "directory_link").symlink_to(outside, target_is_directory=True)
    (tree / "file_link").symlink_to(outside / "keep")
    (tree / "dangling").symlink_to(outside / "absent")
    (tree / "hardlink").hardlink_to(outside / "keep")
    os.mkfifo(tree / "fifo")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(tree / "socket"))
        result = _invoke(
            FilesystemContext(
                PermissionPolicy(
                    base=tmp_path,
                    allow=(PermissionRule(pattern="tree/**", operations={Operation.DELETE}),),
                ),
                pipe=allow_rm,
            ),
            [("rm", "CMD"), (recursive_flag, "FLG"), ("tree", "PTH")],
        )
    assert result.startswith("Overall: success")
    assert not tree.exists()
    assert (outside / "keep").read_text() == "target contents"
    assert (outside / "keep").stat().st_nlink == 1


@pytest.mark.parametrize("pattern", ["links/*", "links/**/*", "links/dangling"])
def test_rm_globs_select_terminal_links_including_dangling_links(
    tmp_path: Path, pattern, allow_rm,
) -> None:
    (tmp_path / "links").mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside/keep").write_text("survive")
    (tmp_path / "links/dangling").symlink_to(tmp_path / "absent")
    (tmp_path / "links/directory").symlink_to(tmp_path / "outside", target_is_directory=True)
    (tmp_path / "links/file").symlink_to(tmp_path / "outside/keep")
    result = _invoke(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                allow=(PermissionRule(pattern="links/*", operations={Operation.DELETE}),),
            ),
            pipe=allow_rm,
        ),
        [("rm", "CMD"), (pattern, "PTH")],
    )
    assert result.startswith("Overall: success")
    assert not (tmp_path / "links/dangling").is_symlink()
    if "*" in pattern:
        assert list((tmp_path / "links").iterdir()) == []
    assert (tmp_path / "outside/keep").read_text() == "survive"


@pytest.mark.parametrize("operand", ["link/file", "link/../safe", "link/.", "link/", "link/*"])
def test_symlink_parent_paths_prevent_every_deletion(tmp_path: Path, operand) -> None:
    (tmp_path / "safe").touch()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside/file").touch()
    (tmp_path / "link").symlink_to(tmp_path / "outside", target_is_directory=True)
    result = _invoke(
        permissive_context(tmp_path),
        [*_delete_tokens("rm"), ("safe", "PTH"), (operand, "PTH")],
    )
    assert result.startswith("Overall: failure")
    assert (tmp_path / "safe").exists()
    assert (tmp_path / "outside/file").exists()


@pytest.mark.parametrize("operand, exit_code, removed", [
    ("tree/", 0, True), ("tree/.", 1, False), ("tree/nested/..", 1, False),
    ("file/", 1, False), ("absent/../file", 1, False),
])
def test_rm_preserves_meaningful_path_suffixes(tmp_path: Path, operand, exit_code, removed, allow_rm) -> None:
    (tmp_path / "tree/nested").mkdir(parents=True)
    (tmp_path / "tree/nested/keep").touch()
    (tmp_path / "file").touch()
    tokens = [("rm", "CMD"), ("-r", "FLG"), (operand, "PTH")]
    resolved = _resolve(tmp_path, tokens)
    assert resolved.original_input.ready.argv[-1] == str(tmp_path) + "/" + operand
    result = _invoke(permissive_context(tmp_path, pipe=allow_rm), tokens)
    assert f"(exit {exit_code})" in result.splitlines()[0]
    assert (tmp_path / "tree").exists() is not removed
    assert (tmp_path / "file").exists()


@pytest.mark.parametrize("flags, operands, exit_code", [
    ([], [], 1), (["-f"], [], 0), (["--force"], ["absent"], 0),
    ([], ["absent"], 1), (["-f"], ["file", "absent"], 0),
    ([], ["file", "absent"], 1), ([], ["directory"], 1),
    (["--"], ["--force"], 0), (["--"], ["-"], 0),
])
def test_rm_native_missing_no_operand_and_nonrecursive_behavior(
    tmp_path: Path, flags, operands, exit_code, allow_rm,
) -> None:
    for name in ("file", "--force", "-"):
        (tmp_path / name).touch()
    (tmp_path / "directory").mkdir()
    result = _invoke(
        permissive_context(tmp_path, pipe=allow_rm),
        [
            ("rm", "CMD"), *((f, "FLG") for f in flags), *((p, "PTH") for p in operands)
        ],
    )
    assert result.count("Permission prompt: Permanently delete") == 1
    assert f"(exit {exit_code})" in result.splitlines()[0]
    assert (tmp_path / "file").exists() is ("file" not in operands)
    assert (tmp_path / "directory").is_dir()
    for name in ("--force", "-"):
        assert (tmp_path / name).exists() is (name not in operands)


def test_only_reached_rm_commands_require_fresh_approval(tmp_path, monkeypatch):
    for name in ("a.old", "b.old", "extra", "keep"):
        (tmp_path / name).touch()
    prompts = []
    replies = iter(["YeS", "no"])

    def answer(message, **kwargs):
        prompts.append(message)
        return Str(value=next(replies))

    monkeypatch.setattr(runtime, "interact_with_user", answer)
    result = _invoke(
        permissive_context(tmp_path, pipe=EventPipe()),
        [
            ("rm", "CMD"), ("*.old", "PTH"), ("extra", "PTH"),
            ("||", "CTL"), ("rm", "CMD"), ("keep", "PTH"),
            (";", "CTL"), ("cat", "CMD"), ("keep", "PTH"),
            (";", "CTL"), ("rm", "CMD"), ("-rf", "FLG"), ("keep", "PTH"),
        ],
    )
    assert len(prompts) == 2
    assert all(name in prompts[0] for name in ("a.old", "b.old", "extra"))
    assert "keep" in prompts[1] and "cannot be undone" in prompts[1]
    assert 'User reply: "YeS"' in result and 'User reply: "no"' in result
    assert list(tmp_path.iterdir()) == [tmp_path / "keep"]


@pytest.mark.parametrize("targets", [[], ["one", "two"]])
def test_declined_rm_reports_one_command_denial(tmp_path, monkeypatch, targets):
    prompts = []

    def decline(message, **kwargs):
        prompts.append(message)
        return Str(value="no")

    monkeypatch.setattr(runtime, "interact_with_user", decline)
    entry, guard, _, _ = get_run_file_command(permissive_context(tmp_path, pipe=EventPipe()))
    command = FileCommand(value=[("rm", "CMD"), ("-f", "FLG"), *((p, "PTH") for p in targets)])
    resolved = entry(command, [])
    assert resolved.command_approval.operation == Operation.EXECUTE
    assert [item.operation for item in resolved.items] == [Operation.DELETE] * len(targets)
    result = guard(resolved, [])
    assert len(prompts) == 1
    assert result.deny_reason == GuardDenyReason.USER_DECLINED
    denial, = result.items
    assert denial.location == tmp_path
    assert denial.value.command_name == "rm"


@pytest.mark.parametrize(
    "reply", ["ok", "yes please", "", None, "cancel", "cancelled", "no pipe", "unavailable"]
)
def test_rm_force_requires_explicit_consent(tmp_path, monkeypatch, reply):
    pipe = EventPipe()
    if reply == "cancelled":
        pipe.cancel()
    target = tmp_path / "keep"
    target.touch()

    def answer(message, **kwargs):
        if reply == "cancel":
            pipe.cancel()
            return Str(value="y")
        if reply == "unavailable":
            raise UserInputUnavailableError("offline")
        if reply in ("cancelled", "no pipe"):
            pytest.fail("Unexpected interaction")
        return Str(value=reply) if reply is not None else None

    monkeypatch.setattr(runtime, "interact_with_user", answer)
    result = _invoke(
        permissive_context(tmp_path, pipe=None if reply == "no pipe" else pipe),
        [("rm", "CMD"), ("-f", "FLG"), ("keep", "PTH")],
    )
    assert result.startswith("Overall: failure")
    assert target.exists()


@pytest.mark.parametrize("command", ["rm", "trash"])
@pytest.mark.parametrize("decision", ["deny", "decline", "approve"])
def test_deletion_permissions_and_approvals_complete_before_one_launch(
    tmp_path: Path, monkeypatch, command, decision,
) -> None:
    (tmp_path / "tree/.hidden").mkdir(parents=True)
    (tmp_path / "tree/.hidden/file").touch()
    prompts = []
    data = tmp_path / "tool-data"

    def approve(message, **kwargs):
        assert (tmp_path / "tree/.hidden/file").exists() and not data.exists()
        prompts.append(message)
        return Str(value="no" if decision == "decline" else "yes")

    monkeypatch.setattr(runtime, "interact_with_user", approve)
    result = _invoke(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                tool_data_dir=data,
                allow=(PermissionRule(pattern="tree/**", operations={Operation.DELETE}),),
                deny=(
                    PermissionRule(
                        pattern="tree/.hidden/file", operations={Operation.DELETE}
                    ),
                )
                if decision == "deny"
                else (),
                ask=(PermissionRule(pattern="tree/**", operations={Operation.DELETE}),),
            ),
            pipe=EventPipe(),
        ),
        [*_delete_tokens(command), ("tree", "PTH")],
    )
    assert result.startswith("Overall: success") is (decision == "approve")
    assert len(prompts) == {"deny": 0, "decline": 1, "approve": 1 if command == "rm" else 3}[decision]
    if command == "rm" and prompts:
        assert "Permanently delete 3 entries" in prompts[0]
        assert "tree/.hidden/file" in prompts[0]
    assert (tmp_path / "tree/.hidden/file").exists() is (decision != "approve")
    assert data.exists() is (command == "trash" and decision == "approve")


@pytest.mark.parametrize("command", ["rm", "trash"])
@pytest.mark.parametrize("operands", [["first", "tree"], ["first", "missing/../tree", "tree"]])
def test_denied_descendant_prevents_actual_deletion(
    tmp_path: Path, monkeypatch, command, operands,
) -> None:
    (tmp_path / "first").touch()
    (tmp_path / "tree/.hidden").mkdir(parents=True)
    (tmp_path / "tree/.hidden/keep").touch()

    def unexpected(*args, **kwargs):
        pytest.fail("Denied deletion launched a process")

    monkeypatch.setattr(subprocess, "run", unexpected)
    result = _invoke(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                default_verdict=ActionVerdict.allow,
                tool_data_dir=tmp_path / "tool-data",
                deny=(
                    PermissionRule(
                        pattern="tree/.hidden/keep", operations={Operation.DELETE}
                    ),
                ),
            )
        ),
        [*_delete_tokens(command), *((p, "PTH") for p in operands)],
    )
    assert result.startswith("Overall: failure")
    assert (tmp_path / "first").exists()
    assert (tmp_path / "tree/.hidden/keep").exists()


def test_force_does_not_bypass_missing_target_policy_or_unmatched_glob(tmp_path: Path) -> None:
    (tmp_path / "safe").touch()
    for operand in ("missing", "missing*"):
        result = _invoke(
            FilesystemContext(
                PermissionPolicy(
                    base=tmp_path,
                    default_verdict=ActionVerdict.allow,
                    deny=(PermissionRule(pattern="missing", operations={Operation.DELETE}),),
                )
            ),
            [("rm", "CMD"), ("-f", "FLG"), ("safe", "PTH"), (operand, "PTH")],
        )
        assert result.startswith("Overall: failure")
        assert (tmp_path / "safe").exists()


@pytest.mark.parametrize("command", ["rm", "trash"])
@pytest.mark.parametrize("glob", [False, True])
def test_deletion_deadline_covers_all_operands_and_glob_expansion(
    tmp_path: Path, monkeypatch, command, glob,
) -> None:
    (tmp_path / "first").mkdir()
    (tmp_path / "first/a").touch()
    (tmp_path / "second").mkdir()
    (tmp_path / "second/b").touch()
    (tmp_path / "third").mkdir()
    elapsed = 0
    enumerated = []
    native_scandir = os.scandir

    def slow_entries(entries):
        nonlocal elapsed
        for entry in entries:
            elapsed += 31
            enumerated.append(entry.path)
            yield entry

    @contextmanager
    def slow_scandir(path):
        with native_scandir(path) as entries:
            yield slow_entries(entries)

    def unexpected(*args, **kwargs):
        pytest.fail("Timed-out preparation launched a process")

    monkeypatch.setattr(paths, "monotonic", lambda: elapsed)
    monkeypatch.setattr(paths, "scandir", slow_scandir)
    monkeypatch.setattr(subprocess, "run", unexpected)
    operands = ["**/*"] if glob else ["first", "second"]
    result = _invoke(
        permissive_context(tmp_path),
        [*_delete_tokens(command), *((p, "PTH") for p in operands)],
    )
    assert "Deletion preparation timed out after 60 seconds" in result
    assert len(enumerated) == 2
    assert (tmp_path / "first/a").exists() and (tmp_path / "second/b").exists()


def test_trash_preserves_repeated_trees_and_terminal_links(tmp_path):
    data = tmp_path / "tool-data"
    entries = tmp_path / "entries"
    target = tmp_path / "keep"
    target.write_text("unchanged")
    for content in ("first", "second"):
        (entries / "directory/.hidden").mkdir(parents=True)
        (entries / "directory/.hidden/ää.txt").write_text(content)
        (entries / "file name").write_text(content)
        (entries / "link").symlink_to(target)
        (entries / "dangling").symlink_to(tmp_path / "missing")
        result = _invoke(
            FilesystemContext(
                PermissionPolicy(
                    base=tmp_path, default_verdict=ActionVerdict.allow, tool_data_dir=data
                )
            ),
            [
                ("trash", "CMD"), ("entries/*", "PTH"), ("&&", "CTL"),
                ("touch", "CMD"), ("done", "PTH"),
            ],
        )
        assert "Moved 4 entries" in result and (tmp_path / "done").exists()
        assert list(entries.iterdir()) == []

    batches = list((data / "trash").iterdir())
    assert len(batches) == 2
    assert {(p / "entries/file name").read_text() for p in batches} == {"first", "second"}
    for batch in batches:
        saved = batch / "entries"
        assert (saved / "directory/.hidden/ää.txt").read_text() == (saved / "file name").read_text()
        assert (saved / "link").readlink() == target
        assert (saved / "dangling").readlink() == tmp_path / "missing"
    assert target.read_text() == "unchanged"
