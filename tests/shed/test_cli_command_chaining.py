"""Inline CTL operators preserve a guarded loop and Bash list semantics."""

import asyncio
import errno
import json
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from filesystem_support import permissive_context
from roboz.models import render_content
from roboz import Agent, runtime
from roboz.dependencies import ExecutableDependency
from roboz.llm import MockLLMEndpoint
from roboz.models import Role, Str
from roboz.models.truncation import LIGHT_MAX_CHARS
from roboz.runtime import EventPipe
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext
from roboz.shed.models import ActionVerdict, Operation, PermissionRule
from roboz.shed.tools.cli_commands import (
    FileCommand,
    Token,
    get_run_file_command,
)
from roboz.shed.tools.cli_commands.constants import (
    MAX_COMMAND_OUTPUT_CHARS,
    MAX_PIPED_OUTPUT_BYTES,
)
from roboz.tools import stop


def _copy(source: str, destination: str) -> list[Token]:
    return [("cp", "CMD"), (source, "PTH"), (destination, "PTH")]


def _invoke(tools: list, tokens: list[Token]) -> list[dict]:
    agent = Agent(
        name="command_chain_test",
        system_prompt="Transfer files.",
        tools=[*tools, stop],
        agent_endpoint=MockLLMEndpoint(
            responses=[
                {
                    "action": "run_file_command",
                    "rationale": "Transfer",
                    "value": tokens,
                },
                {"action": "stop", "rationale": "Done", "value": "ok"},
            ]
        ),
        initial_messages=None,
    )
    _, messages = agent.invoke()
    return [json.loads(render_content(m)) for m in messages if m.role == Role.USER]


def _result(responses: list[dict]) -> str:
    return next(
        r["value"]
        for r in reversed(responses)
        if r.get("caller") == "execute_file_command"
    )


def test_public_contract_accepts_only_tokens_and_rejects_progress() -> None:
    schema = FileCommand.model_json_schema()
    assert "sequence" not in FileCommand.model_fields
    assert "sequence" not in FileCommand(value=_copy("a", "b")).model_dump()
    assert "sequence" not in schema["properties"]
    assert "CommandSequence" not in schema.get("$defs", {})
    assert schema["$defs"]["CommandName"]["enum"] == [
        "cp", "mv", "pwd", "cat", "head", "tail", "wc", "sort", "uniq", "cut", "base64", "sed", "tee", "touch",
        "mkdir", "grep", "rg", "ls", "find", "diff", "trash", "rm",
    ]
    assert schema["$defs"]["ControlOperator"]["enum"] == ["&&", "||", ";", "|"]
    with pytest.raises(ValidationError):
        FileCommand.model_validate({"value": _copy("a", "b"), "chain": "&&"})
    with pytest.raises(ValidationError):
        FileCommand.model_validate({"value": _copy("a", "b"), "sequence": None})


@pytest.mark.parametrize(
    "tokens",
    [
        [("&&", "CTL"), *_copy("a", "b")],
        [*_copy("a", "b"), ("||", "CTL")],
        [*_copy("a", "b"), (";", "CTL"), ("|", "CTL"), *_copy("a", "c")],
        [*_copy("a", "b"), ("&", "CTL"), *_copy("a", "c")],
        [*_copy("a", "b"), ("&&", "CTL"), ("a", "PTH")],
        [*_copy("a", "b"), *_copy("a", "c")],
    ],
)
def test_malformed_sequence_rejects_before_first_transfer(
    tmp_path: Path, tokens
) -> None:
    with pytest.raises(ValidationError):
        FileCommand(value=tokens)
    (tmp_path / "a").write_text("data")
    tools = get_run_file_command(permissive_context(tmp_path))
    responses = _invoke(tools, tokens)
    assert not any(r.get("caller") == "guard_file_command" for r in responses)
    assert not any(r.get("caller") == "execute_file_command" for r in responses)
    assert not (tmp_path / "b").exists()


@pytest.mark.parametrize("failure", ["denial", "preparation"])
def test_failure_labels_use_prepared_command_or_command_name(
    tmp_path: Path, failure: str
) -> None:
    source = tmp_path / "source file"
    source.write_text("data")
    tokens = [
        ("head", "CMD"), ("-n", "FLG"),
        ("2" if failure == "denial" else "-2", "ARG"), (source.name, "PTH"),
    ]
    tools = get_run_file_command(FilesystemContext(PermissionPolicy(base=tmp_path)))
    result = _result(_invoke(tools, tokens))
    label = shlex.join(["head", "-n", "2", str(source)]) if failure == "denial" else "head"
    assert result.startswith("Overall: failure (exit 1)")
    assert f"--- begin: {label} ---\n" in result
    assert f"--- end: {label} ---" in result


def test_one_continuation_reuses_guard_and_resolves_after_prior_writes(
    tmp_path: Path,
) -> None:
    (tmp_path / "source").write_text("data")
    tools = get_run_file_command(permissive_context(tmp_path))
    entry, guard, execute, continuation = tools
    assert entry.chained_to is None
    assert guard.chained_to == [entry, continuation]
    assert execute.chained_to == [guard]
    assert continuation.chained_to == [execute]
    tokens = [
        *_copy("source", "created.txt"),
        ("&&", "CTL"),
        ("mv", "CMD"),
        ("*.txt", "PTH"),
        ("renamed", "PTH"),
        ("&&", "CTL"),
        *_copy("renamed", "backup"),
    ]
    responses = _invoke(tools, tokens)
    assert [r["caller"] for r in responses] == [
        "run_file_command",
        "guard_file_command",
        "execute_file_command",
        "continue_file_command",
        "guard_file_command",
        "execute_file_command",
        "continue_file_command",
        "guard_file_command",
        "execute_file_command",
        "stop",
    ]
    assert _result(responses).startswith("Overall: success (exit 0)")
    assert (tmp_path / "backup").read_text() == "data"
    assert not (tmp_path / "created.txt").exists()
    for response in responses:
        if "original_input" in response:
            assert response["original_input"]["request"]["value"] == [
                list(t) for t in tokens
            ]
    assert _result(_invoke(tools, _copy("source", "fresh"))).startswith(
        "Overall: success"
    )
    assert (tmp_path / "fresh").read_text() == "data"


@pytest.mark.parametrize("name", ["&&", "||", ";", "|"])
def test_operator_text_in_pth_is_literal(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_text("data")
    tools = get_run_file_command(permissive_context(tmp_path))
    assert _result(_invoke(tools, _copy(name, "target"))).startswith("Overall: success")
    assert (tmp_path / "target").read_text() == "data"


@pytest.mark.skipif(not shutil.which("bash"), reason="Requires Bash")
@pytest.mark.parametrize("operator", ["&&", "||"])
def test_recursive_partial_move_status_controls_continuation(
    tmp_path: Path, operator: str
) -> None:
    native, guarded = tmp_path / "native", tmp_path / "guarded"
    for root in (native, guarded):
        (root / "src/nested").mkdir(parents=True)
        (root / "src/file").write_text("data")
        (root / "out").mkdir()
    expected = subprocess.run(
        [
            "bash",
            "--noprofile",
            "--norc",
            "-c",
            shlex.join(
                [
                    "mv",
                    f"{native}/src/",
                    f"{native}/src/file",
                    f"{native}/src/nested",
                    "out",
                ]
            )
            + f" {operator} "
            + shlex.join(["cp", "out/src/file", "continued"]),
        ],
        cwd=native,
        capture_output=True,
    )
    tokens: list[Token] = [
        ("mv", "CMD"),
        ("src/", "PTH"),
        ("src/**", "PTH"),
        ("out", "PTH"),
        (operator, "CTL"),
        *_copy("out/src/file", "continued"),
    ]
    responses = _invoke(
        get_run_file_command(permissive_context(guarded)),
        tokens,
    )
    status = "success" if expected.returncode == 0 else "failure"
    result = _result(responses)
    assert result.startswith(f"Overall: {status} (exit {expected.returncode})")
    assert "Command failed (exit 1)" in result
    assert not (guarded / "src").exists()
    assert (guarded / "out/src/file").read_text() == "data"
    assert (guarded / "continued").exists() is (operator == "||")
    contents = [
        {
            str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
            for path in root.rglob("*")
        }
        for root in (native, guarded)
    ]
    assert contents[0] == contents[1]


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize(
    ("sources", "operators"),
    [
        (["missing", "source", "source"], ["&&", "||"]),
        (["source", "missing", "source"], ["||", "&&"]),
        (["missing", "source", "source", "source"], ["&&", "|", ";"]),
        (
            ["missing", "source", "source", "source", "source"],
            ["&&", "|", "|", "||"],
        ),
        (["missing", "source", "source"], ["|", "&&"]),
        (["source", "missing", "source"], ["||", "|"]),
        (["source", "missing", "source", "missing"], ["&&", "||", ";"]),
        (["source", "missing", "source", "source"], ["|", "&&", "||"]),
    ],
)
def test_mixed_lists_match_shell(
    tmp_path: Path, sources: list[str], operators: list[str], shell: str
) -> None:
    if not shutil.which(shell):
        pytest.skip(f"Requires {shell}")
    native, guarded = tmp_path / "native", tmp_path / "guarded"
    for root in [native, guarded]:
        root.mkdir()
        (root / "source").write_text("data")
    tokens: list[Token] = []
    script: list[str] = []
    for i, source in enumerate(sources):
        if i:
            tokens.append((operators[i - 1], "CTL"))
            script.append(operators[i - 1])
        tokens.extend(_copy(source, f"out{i}"))
        script.append(shlex.join(["cp", source, f"out{i}"]))
    expected = subprocess.run(
        [shell, "-f", "-c", " ".join(script)],
        cwd=native,
        capture_output=True,
        check=False,
    )
    tools = get_run_file_command(permissive_context(guarded))
    result = _result(_invoke(tools, tokens))
    status = "success" if expected.returncode == 0 else "failure"
    assert result.startswith(f"Overall: {status} (exit {expected.returncode})")
    assert {p.name: p.read_text() for p in guarded.iterdir()} == {
        p.name: p.read_text() for p in native.iterdir()
    }


def test_skipped_pipeline_never_scans_sources_or_prompts(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "source").write_text("data")
    (tmp_path / "blocked").mkdir()
    original_iterdir = Path.iterdir

    def iterdir(path: Path):
        assert path != tmp_path / "blocked", "Skipped pattern was expanded"
        return original_iterdir(path)

    def unexpected_prompt(*args, **kwargs):
        pytest.fail("Skipped command requested approval")

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(runtime, "interact_with_user", unexpected_prompt)
    tools = get_run_file_command(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                default_verdict=ActionVerdict.allow,
                ask=(PermissionRule(pattern="skip*", operations={Operation.CREATE}),),
            ),
            pipe=EventPipe(),
        )
    )
    tokens = [
        *_copy("source", "first"),
        ("||", "CTL"),
        *_copy("blocked/*", "skip1"),
        ("|", "CTL"),
        *_copy("source", "skip2"),
        (";", "CTL"),
        *_copy("first", "last"),
    ]
    responses = _invoke(tools, tokens)
    assert _result(responses).startswith("Overall: success")
    assert sum(r["caller"] == "guard_file_command" for r in responses) == 2
    assert (tmp_path / "last").read_text() == "data"


@pytest.mark.parametrize("rm_reply", ["no", "y"])
def test_failed_trash_then_rm_requires_independent_approval(tmp_path, monkeypatch, rm_reply):
    target = tmp_path / "a"
    target.write_text("original")
    prompts = []
    replies = iter(["yes", rm_reply])

    def answer(message, **kwargs):
        assert target.read_text() == "original"
        prompts.append(message)
        return Str(value=next(replies))

    monkeypatch.setattr(runtime, "interact_with_user", answer)
    tools = get_run_file_command(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                default_verdict=ActionVerdict.allow,
                ask=(PermissionRule(pattern="a", operations={Operation.DELETE}),),
            ),
            pipe=EventPipe(),
        )
    )
    result = _result(_invoke(tools, [
        ("trash", "CMD"), ("a", "PTH"), ("||", "CTL"), ("rm", "CMD"), ("a", "PTH"),
    ]))

    trash_prompt, rm_prompt = prompts
    assert "Allow delete" in trash_prompt
    assert "Permanently delete" in rm_prompt and target.as_posix() in rm_prompt
    assert "No protected tool_data_dir" in result
    assert result.count("Permission prompt:") == 2
    assert result.startswith("Overall: success") is (rm_reply == "y")
    assert target.exists() is (rm_reply == "no")


@pytest.mark.parametrize("denial", ["policy", "approval"])
def test_denied_step_never_launches_and_fallback_is_guarded(
    tmp_path: Path, monkeypatch, denial: str
) -> None:
    (tmp_path / "source").write_text("data")
    (tmp_path / "protected").write_text("old")
    prompts: list[str] = []
    launched: list[str] = []
    original_run = subprocess.run

    def approve(message: str, **kwargs):
        prompts.append(message)
        return Str(value="no" if "protected" in message else "yes")

    def run(argv, *, cwd, input, **kwargs):
        launched.append(Path(argv[-1]).name)
        return original_run(argv, cwd=cwd, input=input, **kwargs)

    monkeypatch.setattr(runtime, "interact_with_user", approve)
    monkeypatch.setattr(subprocess, "run", run)
    protected = PermissionRule(pattern="protected", operations={Operation.DELETE})
    tools = get_run_file_command(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                default_verdict=ActionVerdict.allow,
                deny=(protected,) if denial == "policy" else (),
                ask=(
                    protected,
                    PermissionRule(pattern="fallback", operations={Operation.CREATE}),
                ),
            ),
            pipe=EventPipe(),
        )
    )
    responses = _invoke(
        tools,
        [
            *_copy("source", "protected"),
            ("||", "CTL"),
            *_copy("source", "fallback"),
            (";", "CTL"),
            *_copy("source", "protected"),
        ],
    )
    assert _result(responses).startswith("Overall: failure (exit 1)")
    assert launched == ["fallback"]
    assert (tmp_path / "protected").read_text() == "old"
    assert (tmp_path / "fallback").read_text() == "data"
    assert len(prompts) == (1 if denial == "policy" else 3)


@pytest.mark.parametrize("stdout", [b"", b"  data\n\n"])
def test_pipeline_preserves_exact_stdout_and_uses_last_status(
    tmp_path: Path, monkeypatch, stdout: bytes
) -> None:
    (tmp_path / "source").write_text("data")
    inputs: list[bytes] = []

    def run(argv, *, cwd, input, **kwargs):
        inputs.append(input)
        return subprocess.CompletedProcess(
            argv, 7 if len(inputs) == 1 else 0, stdout, b"diagnostic"
        )

    monkeypatch.setattr(subprocess, "run", run)
    tools = get_run_file_command(permissive_context(tmp_path))
    result = _result(
        _invoke(
            tools,
            [
                *_copy("source", "one"),
                ("|", "CTL"),
                *_copy("source", "two"),
                ("&&", "CTL"),
                *_copy("source", "three"),
            ],
        )
    )
    assert inputs == [b"", stdout, b""]
    assert result.startswith("Overall: success (exit 0)")
    assert "exit 7" in result and "stderr:\ndiagnostic" in result


@pytest.mark.parametrize("failure", ["preparation", "denial", "timeout"])
def test_failed_pipeline_stage_supplies_empty_input_to_next_guarded_stage(
    tmp_path: Path, monkeypatch, failure: str
) -> None:
    (tmp_path / "source").write_text("data")
    inputs: list[bytes] = []

    def run(argv, *, cwd, input, **kwargs):
        inputs.append(input)
        if Path(argv[-1]).name == "first":
            raise subprocess.TimeoutExpired(argv, 1, output="discard partial")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", run)
    tools = get_run_file_command(
        FilesystemContext(
            PermissionPolicy(
                base=tmp_path,
                default_verdict=ActionVerdict.allow,
                deny=(PermissionRule(pattern="first", operations={Operation.CREATE}),)
                if failure == "denial"
                else (),
            )
        )
    )
    source = "missing" if failure == "preparation" else "source"
    responses = _invoke(
        tools,
        [
            *_copy(source, "first"),
            ("|", "CTL"),
            *_copy("source", "last"),
        ],
    )
    assert inputs == ([b"", b""] if failure == "timeout" else [b""])
    assert sum(r["caller"] == "guard_file_command" for r in responses) == 2
    result = _result(responses)
    assert result.startswith("Overall: success (exit 0)")
    assert "discard partial" not in result


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        ("lookup", 127),
        ("disappeared", 127),
        ("permission", 126),
        ("format", 126),
        ("timeout", 124),
        ("signal", 143),
    ],
)
def test_ordinary_process_failures_allow_fallback(
    tmp_path: Path, monkeypatch, failure: str, status: int
) -> None:
    (tmp_path / "source").write_text("data")
    launched: list[str] = []
    original_require = ExecutableDependency.require

    def require(binding):
        if failure == "lookup" and binding.executable == "cp":
            raise FileNotFoundError("Missing cp")
        return original_require(binding)

    def run(argv, *, cwd, input, **kwargs):
        launched.append(Path(argv[0]).name)
        if launched[-1] == "cp":
            if failure == "disappeared":
                raise FileNotFoundError(2, "Missing executable", argv[0])
            if failure == "permission":
                raise PermissionError("Cannot launch executable")
            if failure == "format":
                raise OSError(errno.ENOEXEC, "Invalid executable format", argv[0])
            if failure == "timeout":
                raise subprocess.TimeoutExpired(
                    argv, 1, output="discard partial", stderr="discard error"
                )
            return subprocess.CompletedProcess(argv, -15, b"", b"")
        return subprocess.CompletedProcess(argv, 0, b"fallback", b"")

    monkeypatch.setattr(ExecutableDependency, "require", require)
    monkeypatch.setattr(subprocess, "run", run)
    tools = get_run_file_command(permissive_context(tmp_path))
    result = _result(
        _invoke(
            tools,
            [
                *_copy("source", "first"),
                ("||", "CTL"),
                ("mv", "CMD"),
                ("source", "PTH"),
                ("fallback", "PTH"),
            ],
        )
    )
    assert launched == (["mv"] if failure == "lookup" else ["cp", "mv"])
    assert result.startswith("Overall: success (exit 0)")
    assert f"exit {status}" in result
    assert "discard" not in result


@pytest.mark.parametrize("failure", ["error", "oversized", "cancelled"])
def test_terminal_failures_never_reach_fallback(
    tmp_path: Path, monkeypatch, failure: str
) -> None:
    (tmp_path / "source").write_text("data")
    launched: list[list[str]] = []

    def run(argv, *, cwd, input, **kwargs):
        launched.append(argv)
        if failure == "error":
            raise OSError("Unexpected process failure")
        if failure == "cancelled":
            raise asyncio.CancelledError()
        return subprocess.CompletedProcess(
            argv, 0, b"x" * (MAX_COMMAND_OUTPUT_CHARS + 1), b""
        )

    monkeypatch.setattr(subprocess, "run", run)
    tools = get_run_file_command(permissive_context(tmp_path))
    tokens = [*_copy("source", "first"), ("||", "CTL"), *_copy("source", "fallback")]
    if failure == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            _invoke(tools, tokens)
    else:
        assert _result(_invoke(tools, tokens)).startswith("Overall: failure")
    assert len(launched) == 1


def test_piped_stdout_does_not_count_towards_the_reported_output_limit(
    tmp_path: Path,
) -> None:
    size = MAX_COMMAND_OUTPUT_CHARS + 50_000
    (tmp_path / "big").write_text("x" * size)
    tools = get_run_file_command(permissive_context(tmp_path))
    result = _result(
        _invoke(
            tools,
            [
                ("cat", "CMD"),
                ("big", "PTH"),
                ("|", "CTL"),
                ("tee", "CMD"),
                ("copy", "PTH"),
                ("|", "CTL"),
                ("wc", "CMD"),
                ("-c", "FLG"),
            ],
        )
    )
    assert result.startswith("Overall: success (exit 0)")
    assert f"\n{size}\n" in result
    assert (tmp_path / "copy").stat().st_size == size


def test_step_records_keep_their_own_result_and_not_the_whole_call(
    tmp_path: Path,
) -> None:
    (tmp_path / "first").write_text("alpha\n")
    (tmp_path / "second").write_text("beta\n")
    tools = get_run_file_command(permissive_context(tmp_path))
    responses = _invoke(
        tools,
        [
            ("cat", "CMD"),
            ("first", "PTH"),
            (";", "CTL"),
            ("cat", "CMD"),
            ("second", "PTH"),
            (";", "CTL"),
            ("cat", "CMD"),
            ("first", "PTH"),
        ],
    )
    steps = [r for r in responses if r.get("caller", "").endswith("_file_command")]
    repeated = {"original_input", "request", "remaining", "accumulated_output", "stdin"}
    assert not any(repeated & step.keys() for step in steps)
    outputs = [step["output"] for step in steps if "output" in step]
    assert len(outputs) == 2
    assert "alpha" in outputs[0] and "beta" not in outputs[0]
    assert "beta" in outputs[1] and "alpha" not in outputs[1]
    checked = [
        (item["location"], item["verdict"])
        for step in steps
        if step["caller"] == "guard_file_command"
        for item in step["items"]
    ]
    assert checked == [
        (str(tmp_path / "first"), "allow"),
        (str(tmp_path / "second"), "allow"),
        (str(tmp_path / "first"), "allow"),
    ]
    assert "alpha\n" in _result(responses) and "beta\n" in _result(responses)


def test_piped_bytes_are_not_stored_in_messages(tmp_path: Path) -> None:
    size = 30_000
    (tmp_path / "data").write_text("x" * size)
    tools = get_run_file_command(permissive_context(tmp_path))
    responses = _invoke(
        tools,
        [
            ("cat", "CMD"),
            ("data", "PTH"),
            ("|", "CTL"),
            ("tee", "CMD"),
            ("copy", "PTH"),
            ("|", "CTL"),
            ("wc", "CMD"),
            ("-c", "FLG"),
        ],
    )
    assert f"\n{size}\n" in _result(responses)
    assert len(json.dumps(responses)) < size


def test_pipe_carries_exactly_100_mb(tmp_path: Path) -> None:
    with (tmp_path / "data").open("wb") as stream:
        stream.truncate(100_000_000)
    tools = get_run_file_command(permissive_context(tmp_path))
    result = _result(_invoke(tools, [
        ("cat", "CMD"), ("data", "PTH"), ("|", "CTL"), ("wc", "CMD"), ("-c", "FLG"),
    ]))
    assert result.startswith("Overall: success (exit 0)")
    assert "\n100000000\n" in result


def test_piped_stdout_over_the_pipe_limit_stops_the_chain(tmp_path: Path) -> None:
    with (tmp_path / "huge").open("wb") as stream:
        stream.truncate(MAX_PIPED_OUTPUT_BYTES + 1)
    tools = get_run_file_command(permissive_context(tmp_path))
    result = _result(
        _invoke(
            tools,
            [
                ("cat", "CMD"),
                ("huge", "PTH"),
                ("|", "CTL"),
                ("tee", "CMD"),
                ("copy", "PTH"),
            ],
        )
    )
    assert result.startswith("Overall: failure (output too large; exit 0)")
    assert f"Piped output too large ({MAX_PIPED_OUTPUT_BYTES + 1} bytes" in result
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize("terminal_error", [False, True])
def test_sequence_history_is_bounded_and_keeps_latest_diagnostics(
    tmp_path: Path, monkeypatch, terminal_error: bool
) -> None:
    (tmp_path / "source").write_text("data")
    calls = []

    def run(argv, *, cwd, input, **kwargs):
        step = len(calls)
        calls.append(argv)
        if terminal_error and step == 3:
            raise OSError("latest execution error")
        stdout = f"start-{step}\n" + "x" * (LIGHT_MAX_CHARS // 2) + f"\nend-{step}"
        return subprocess.CompletedProcess(
            argv, 7 if step == 3 else 0, stdout.encode(), f"diagnostic-{step}".encode()
        )

    monkeypatch.setattr(subprocess, "run", run)
    tokens: list[Token] = []
    for step in range(4):
        if tokens:
            tokens.append((";", "CTL"))
        tokens.extend(_copy("source", f"out{step}"))
    responses = _invoke(
        get_run_file_command(permissive_context(tmp_path)),
        tokens,
    )
    outputs = [r["output"] for r in responses if "output" in r]
    assert len(calls) == 4 and len(outputs) == 3
    for step, output in enumerate(outputs):
        assert f"start-{step}" in output and output.count("start-") == 1
    result = _result(responses)
    assert len(result) <= LIGHT_MAX_CHARS
    assert result.count("earlier command output omitted") == 1
    assert "start-0" not in result
    if terminal_error:
        assert result.startswith("Overall: failure (execution error)")
        assert "latest execution error" in result
    else:
        assert result.startswith("Overall: failure (exit 7)")
        assert "end-3" in result and "stderr:\ndiagnostic-3" in result


def test_bounding_history_preserves_full_piped_stdout(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "source").write_text("data")
    stdout = "p" * (LIGHT_MAX_CHARS + 1)
    inputs = []

    def run(argv, *, cwd, input, **kwargs):
        inputs.append(input)
        if len(inputs) == 1:
            return subprocess.CompletedProcess(
                argv, 0, stdout.encode(), b"s" * (LIGHT_MAX_CHARS + 1)
            )
        return subprocess.CompletedProcess(argv, 0, b"latest pipeline output", b"")

    monkeypatch.setattr(subprocess, "run", run)
    responses = _invoke(
        get_run_file_command(permissive_context(tmp_path)),
        [*_copy("source", "first"), ("|", "CTL"), *_copy("source", "last")],
    )
    assert inputs == [b"", stdout.encode()]
    output = next(r["output"] for r in responses if "output" in r)
    assert "[stdout: piped to next command]" in output and stdout not in output
    result = _result(responses)
    assert len(result) <= LIGHT_MAX_CHARS
    assert result.startswith("Overall: success (exit 0)")
    assert "earlier command output omitted" in result
    assert "latest pipeline output" in result


@pytest.mark.parametrize("allowed", [Operation.READ, Operation.CREATE])
def test_each_filter_is_guarded_between_independent_read_and_write_checks(tmp_path, allowed):
    (tmp_path / "source").write_text("private,x\nprivate,y\n")
    tools = get_run_file_command(
        FilesystemContext(
            PermissionPolicy(base=tmp_path, allow=(PermissionRule("*", {allowed}),))
        )
    )
    responses = _invoke(tools, [
        ("cat", "CMD"), ("source", "PTH"), ("|", "CTL"),
        ("cut", "CMD"), ("-d", "FLG"), (",", "ARG"), ("-f", "FLG"), ("1", "ARG"),
        ("|", "CTL"), ("sort", "CMD"), ("|", "CTL"), ("uniq", "CMD"),
        ("|", "CTL"), ("tee", "CMD"), ("output", "PTH"),
    ])
    assert sum(r["caller"] == "guard_file_command" for r in responses) == 5
    report = _result(responses)
    assert "private" not in report
    if allowed == Operation.READ:
        assert f"Denied {Operation.CREATE}" in report
        assert not (tmp_path / "output").exists()
    else:
        assert f"Denied {Operation.READ}" in report
        assert (tmp_path / "output").read_bytes() == b""
