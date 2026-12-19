"""Pattern, operand, and file validation shared by grep and rg."""

import re
import shlex
import stat
from collections.abc import Callable
from pathlib import Path

from roboz.shed.models import CommandReady

from ..contracts import ParsedCommand, TokenRule
from ..paths import directory_entries, expand_source_path
from ..tokens import END_OPTIONS, PATH_TOKEN
from .writers import inspect_file_path


SEARCH_TOKENS = (
    END_OPTIONS,
    PATH_TOKEN,
    TokenRule(tag="ARG", pattern=re.compile(r"[^\x00]*", re.DOTALL)),
    TokenRule(tag="FLG", pattern=re.compile(r"-n|--line-number"), option="-n"),
    TokenRule(tag="FLG", pattern=re.compile(r"-i|--ignore-case"), option="-i"),
    TokenRule(tag="FLG", pattern=re.compile(r"-v|--invert-match"), option="-v"),
    TokenRule(tag="FLG", pattern=re.compile(r"-F|--fixed-strings"), option="-F"),
    TokenRule(tag="FLG", pattern=re.compile(r"-w|--word-regexp"), option="-w"),
    TokenRule(tag="FLG", pattern=re.compile(r"-x|--line-regexp"), option="-x"),
    TokenRule(tag="FLG", pattern=re.compile(r"-c|--count"), option="-c"),
    TokenRule(tag="FLG", pattern=re.compile(r"-l|--files-with-matches"), option="-l"),
    TokenRule(tag="FLG", pattern=re.compile(r"-q|--quiet"), option="-q"),
    TokenRule(tag="FLG", pattern=re.compile(r"-o|--only-matching"), option="-o"),
    TokenRule(tag="FLG", pattern=re.compile(r"-H|--with-filename"), option="-H"),
    TokenRule(
        tag="FLG", pattern=re.compile(r"-m|--max-count"), option="-m", takes="ARG"
    ),
    TokenRule(
        tag="FLG", pattern=re.compile(r"-A|--after-context"), option="-A", takes="ARG"
    ),
    TokenRule(
        tag="FLG", pattern=re.compile(r"-B|--before-context"), option="-B", takes="ARG"
    ),
    TokenRule(tag="FLG", pattern=re.compile(r"-C|--context"), option="-C", takes="ARG"),
)


def search_arguments(parsed: ParsedCommand, base: Path) -> tuple[list[str], list[str]]:
    """Separate the pattern from paths and protect it from native option parsing."""
    if not parsed.operands or parsed.tokens[parsed.operands[0]][1] != "ARG":
        raise ValueError("Search requires a pattern ARG before input PTHs")
    for option in ("-m", "-A", "-B", "-C"):
        if option in parsed.options:
            value = parsed.tokens[parsed.options[option] + 1][0]
            if re.fullmatch(r"[0-9]+", value) is None:
                raise ValueError(f"{option} requires an unsigned decimal ARG")
    if "-M" in parsed.options:
        limit = parsed.tokens[parsed.options["-M"] + 1][0]
        if not re.fullmatch(r"0*[1-9][0-9]*", limit):
            raise ValueError("-M requires a positive decimal ARG")
    elif "--max-columns-preview" in parsed.options:
        raise ValueError("--max-columns-preview requires -M or --max-columns")
    first = parsed.operands[0]
    flags = parsed.argv[1:parsed.options.get("--", first)]
    if "-g" in parsed.options:
        index = parsed.options["-g"]
        glob = parsed.tokens[index + 1][0]
        if not glob:
            raise ValueError("-g requires a nonempty glob ARG")
        flags[index - 1:index + 1] = [f"--glob={glob}"]
    argv = [parsed.argv[0], *flags, "-e", parsed.tokens[first][0], "--"]
    paths: list[str] = []
    for index in parsed.operands[1:]:
        value, tag = parsed.tokens[index]
        if tag == "PTH":
            paths.extend(expand_source_path(value, base))
        elif value == "-":
            paths.append("-")
        else:
            raise ValueError("Search inputs must be PTH or stdin '-' tagged ARG")
    return argv, paths


def search_ready(argv: list[str], base: Path) -> CommandReady:
    """Build a native search command with empty stdin when no pipe is present."""
    return CommandReady(
        command_name=argv[0],
        argv=argv,
        base_workdir=base,
        stdin="",
        display_command=shlex.join(argv),
    )


def search_path(path_arg: str, base: Path) -> tuple[Path, bool]:
    """Require an existing directory or an unaliased regular file."""
    resolved_path, entry = inspect_file_path(path_arg, base)
    if entry is None:
        raise ValueError(f"Search path must exist: {resolved_path}")
    return resolved_path, stat.S_ISDIR(entry.st_mode)


def recursive_children(
    directory: Path, check_deadline: Callable[[], None], *, follow: bool = False
) -> list[Path]:
    """Select direct children in reverse order for stack-based traversal.

    Following mode includes links and special entries so callers can reject them
    during path validation. Otherwise native search skips those entries.
    """
    children: list[Path] = []
    for entry in directory_entries(directory, check_deadline):
        mode = entry.stat(follow_symlinks=False).st_mode
        if follow or stat.S_ISREG(mode) or stat.S_ISDIR(mode):
            children.append(directory / entry.name)
    check_deadline()
    children.sort(reverse=True)
    check_deadline()
    return children
