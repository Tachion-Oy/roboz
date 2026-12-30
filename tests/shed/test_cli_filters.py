"""Stdin filters preserve native results without accepting filesystem operands."""

import subprocess

import pytest

from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext
from roboz.shed.tools.cli_commands import FileCommand, get_run_file_command
from roboz.shed.tools.cli_commands.command import resolve_command


@pytest.mark.parametrize(
    "command, options, content",
    [
        ("sort", ["-n", "-r", "-u"], b"10\n2\n10\n3\n"),
        ("sort", ["-nr"], b"10\n2\n10\n3\n"),
        ("sort", ["-h"], b"1G\n2K\n10M\n"),
        ("uniq", ["-c", "-d"], b"x\nx\ny\nx\n"),
        ("uniq", ["-u"], b"x\nx\ny\nx\n"),
        ("cut", ["-c", "-2,4,6-"], b"abcdefg\n"),
        ("cut", ["-b", "1-2"], b"\xc3\xa9abc\n"),
        ("cut", ["-d", "-", "-f", "2,4"], b"a-b-c-d\n"),
        ("sort", [], b""),
        ("uniq", [], b""),
        ("cut", ["-f", "1"], b""),
    ],
)
def test_filters_match_native_output_without_permissions(tmp_path, command, options, content):
    entry, guard, execute, continuation = get_run_file_command(FilesystemContext(PermissionPolicy(base=tmp_path)))
    tokens = [("tee", "CMD"), (content.decode(), "ARG"), ("|", "CTL"), (command, "CMD")]
    for index, option in enumerate(options):
        tag = "ARG" if command == "cut" and index % 2 else "FLG"
        tokens.append((option, tag))
    tokens.extend([("|", "CTL"), ("wc", "CMD")])
    progress = execute(guard(entry(FileCommand(value=tokens), []), []), [])
    resolved = continuation(progress, [])
    assert resolved.items == []
    result = execute(guard(resolved, []), [])
    native = subprocess.run(
        [command, *options], input=content, capture_output=True, check=True
    )
    assert "[error]" not in result.output
    assert result.stdin == native.stdout


@pytest.mark.parametrize(
    "command, arguments",
    [
        ("sort", [("in", "PTH")]),
        ("sort", [("-o", "FLG"), ("out", "ARG")]),
        ("sort", [("--files0-from=list", "FLG")]),
        ("sort", [("--compress-program=program", "FLG")]),
        ("sort", [("-T", "FLG"), ("tmp", "PTH")]),
        ("sort", [("-n", "FLG"), ("-h", "FLG")]),
        ("sort", [("-nh", "FLG")]),
        ("sort", [("-nr", "FLG"), ("-r", "FLG")]),
        ("uniq", [("-", "ARG"), ("out", "PTH")]),
        ("uniq", [("--", "FLG"), ("out", "ARG")]),
        ("uniq", [("-d", "FLG"), ("-u", "FLG")]),
        ("cut", []),
        ("cut", [("-b", "FLG"), ("1", "ARG"), ("-f", "FLG"), ("2", "ARG")]),
        ("cut", [("-c", "FLG"), ("1", "ARG"), ("-d", "FLG"), (",", "ARG")]),
        ("cut", [("-f", "FLG"), ("1", "ARG"), ("-d", "FLG"), ("é", "ARG")]),
        ("cut", [("-f", "FLG"), ("1", "ARG"), ("in", "ARG")]),
        ("cut", [("-b", "FLG"), ("1", "ARG"), ("in", "PTH")]),
    ],
)
def test_filters_reject_unsafe_or_conflicting_arguments(tmp_path, command, arguments):
    resolved = resolve_command(tmp_path)(
        FileCommand(value=[(command, "CMD"), *arguments]), []
    )
    assert resolved.original_input.failure
    assert resolved.original_input.ready is None


@pytest.mark.parametrize("positions", ["0", "00-1", "-", "2-1", "1,,2", "٢", "1-2-3", "--help"])
def test_cut_rejects_invalid_positions(tmp_path, positions):
    resolved = resolve_command(tmp_path)(
        FileCommand(value=[("cut", "CMD"), ("-c", "FLG"), (positions, "ARG")]), []
    )
    assert resolved.original_input.ready is None


def test_sort_fails_closed_when_native_buffer_is_exhausted(tmp_path):
    resolved = resolve_command(tmp_path)(FileCommand(value=[("sort", "CMD")]), [])
    result = subprocess.run(
        [*resolved.original_input.ready.argv, "--buffer-size=1K"],
        input=b"line\n" * 10000,
        capture_output=True,
        cwd=tmp_path,
    )
    assert result.returncode != 0 and b"/dev/null" in result.stderr
    assert not list(tmp_path.iterdir())
