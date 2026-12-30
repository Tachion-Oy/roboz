"""Guarded sed runs sandboxed, and edits in place only with write permission."""

import json
from pathlib import Path

import pytest

from filesystem_support import permissive_context
from roboz import Agent
from roboz.llm import MockLLMEndpoint
from roboz.models import Role, render_content
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext
from roboz.shed.models import ActionVerdict, Operation, PermissionRule
from roboz.shed.tools.cli_commands import FileCommand, Token, get_run_file_command
from roboz.shed.tools.cli_commands.command import resolve_command
from roboz.tools import stop


def _run(ctx: FilesystemContext, tokens: list[Token]) -> str:
    agent = Agent(
        name="sed_test",
        system_prompt="Edit the requested files.",
        tools=[
            *get_run_file_command(ctx),
            stop,
        ],
        agent_endpoint=MockLLMEndpoint(
            responses=[
                {"action": "run_file_command", "rationale": "Edit", "value": tokens},
                {"action": "stop", "rationale": "Done", "value": "ok"},
            ]
        ),
        initial_messages=None,
    )
    _, messages = agent.invoke()
    outputs = [
        json.loads(render_content(message))
        for message in messages
        if message.role == Role.USER
    ]
    return next(
        output["value"]
        for output in reversed(outputs)
        if output.get("caller") == "execute_file_command"
    )


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes"
    path.write_text("one\ntwo\nthree\nfour\n")
    return path


@pytest.mark.parametrize("flag", ["-n", "-nE"])
def test_sed_prints_a_line_range_with_read_permission_only(tmp_path, notes, flag) -> None:
    tokens = [("sed", "CMD"), (flag, "FLG"), ("2,3p", "ARG"), ("notes", "PTH")]
    resolved = resolve_command(tmp_path)(FileCommand(value=tokens), [])
    assert [(item.operation, item.location) for item in resolved.items] == [
        (Operation.READ, notes)
    ]
    assert resolved.original_input.ready.argv[:2] == ["sed", "--sandbox"]
    result = _run(permissive_context(tmp_path), tokens)
    assert result.startswith("Overall: success (exit 0)")
    assert "\ntwo\nthree\n--- end:" in result
    assert notes.read_text() == "one\ntwo\nthree\nfour\n"


def test_sed_edits_piped_input_without_file_permissions(tmp_path, notes) -> None:
    tokens = [("sed", "CMD"), ("--regexp-extended", "FLG"), ("s/(o)/\\1\\1/", "ARG")]
    resolved = resolve_command(tmp_path)(FileCommand(value=tokens), [])
    assert resolved.items == []
    result = _run(
        permissive_context(tmp_path),
        [("head", "CMD"), ("notes", "PTH"), ("|", "CTL"), *tokens],
    )
    assert "\noone\ntwoo\nthree\nfoour\n--- end:" in result


def test_sed_in_place_rewrites_the_file_and_prints_nothing(tmp_path, notes) -> None:
    tokens = [("sed", "CMD"), ("-i", "FLG"), ("2,3d; s/four/4/", "ARG"), ("notes", "PTH")]
    resolved = resolve_command(tmp_path)(FileCommand(value=tokens), [])
    assert [(item.operation, item.location) for item in resolved.items] == [
        (Operation.READ, notes),
        (Operation.CREATE, notes),
        (Operation.DELETE, notes),
    ]
    result = _run(permissive_context(tmp_path), tokens)
    assert result.startswith("Overall: success (exit 0)")
    assert "Command completed with no output" in result
    assert notes.read_text() == "one\n4\n"


@pytest.mark.parametrize("operation", [Operation.CREATE, Operation.DELETE])
def test_sed_in_place_is_denied_without_write_permission(
    tmp_path, notes, operation
) -> None:
    result = _run(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                default_verdict=ActionVerdict.allow,
                deny=(PermissionRule("notes", {operation}),),
            )
        ),
        [("sed", "CMD"), ("--in-place", "FLG"), ("d", "ARG"), ("notes", "PTH")],
    )
    assert result.startswith("Overall: failure")
    assert notes.read_text() == "one\ntwo\nthree\nfour\n"


@pytest.mark.parametrize(
    "script",
    [
        "e touch made",
        "1e touch made",
        "s/one/touch made/e",
        "w made",
        "W made",
        "s/one/1/w made",
        "r other",
        "R other",
    ],
)
@pytest.mark.parametrize("in_place", [False, True])
def test_sandbox_rejects_scripts_that_run_programs_or_touch_other_files(
    tmp_path, notes, script: str, in_place: bool
) -> None:
    (tmp_path / "other").write_text("secret\n")
    flags: list[Token] = [("-i", "FLG")] if in_place else []
    result = _run(
        permissive_context(tmp_path),
        [("sed", "CMD"), *flags, (script, "ARG"), ("notes", "PTH")],
    )
    assert result.startswith("Overall: failure")
    assert "commands disabled in sandbox mode" in result
    assert "secret" not in result
    assert not (tmp_path / "made").exists()
    assert notes.read_text() == "one\ntwo\nthree\nfour\n"


@pytest.mark.parametrize(
    "tokens",
    [
        [("sed", "CMD")],
        [("sed", "CMD"), ("notes", "PTH")],
        [("sed", "CMD"), ("-i", "FLG"), ("d", "ARG")],
        [("sed", "CMD"), ("d", "ARG"), ("notes", "ARG")],
        [("sed", "CMD"), ("d", "ARG"), ("notes", "PTH"), ("-i", "FLG")],
        [("sed", "CMD"), ("-i.bak", "FLG"), ("d", "ARG"), ("notes", "PTH")],
        [("sed", "CMD"), ("--in-place=.bak", "FLG"), ("d", "ARG"), ("notes", "PTH")],
        [("sed", "CMD"), ("-f", "FLG"), ("script", "PTH"), ("notes", "PTH")],
        [("sed", "CMD"), ("-e", "FLG"), ("d", "ARG"), ("notes", "PTH")],
        [("sed", "CMD"), ("--sandbox", "FLG"), ("d", "ARG"), ("notes", "PTH")],
        [("sed", "CMD"), ("--follow-symlinks", "FLG"), ("d", "ARG"), ("notes", "PTH")],
        [("sed", "CMD"), ("-ni", "FLG"), ("d", "ARG"), ("notes", "PTH")],
        [("sed", "CMD"), ("-iE", "FLG"), ("d", "ARG"), ("notes", "PTH")],
        [("sed", "CMD"), ("-n", "FLG"), ("--quiet", "FLG"), ("p", "ARG")],
        [("sed", "CMD"), ("--", "FLG"), ("d", "ARG"), ("notes", "PTH")],
    ],
)
def test_invalid_sed_arguments_fail_before_execution(tmp_path, notes, tokens) -> None:
    resolved = resolve_command(tmp_path)(FileCommand(value=tokens), [])
    assert resolved.original_input.failure
    assert resolved.original_input.ready is None
    assert resolved.items == []
    assert notes.read_text() == "one\ntwo\nthree\nfour\n"
