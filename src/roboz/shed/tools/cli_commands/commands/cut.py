"""Guarded byte, character, or field selection from piped lines."""

import re
from pathlib import Path

from ..contracts import CommandSpec, ParsedCommand, PreparedCommand, TokenRule
from ..tokens import END_OPTIONS
from .filters import prepare_filter


def _validate_range(value: str) -> None:
    start, separator, end = value.partition("-")
    if not start and not end:
        raise ValueError("cut requires a position or range")
    for position in (start, end):
        if position and not re.fullmatch(r"0*[1-9][0-9]*", position):
            raise ValueError("cut positions must be positive decimal integers")
    if separator and start and end and int(start) > int(end):
        raise ValueError("cut ranges must be ascending")


def prepare_cut(parsed: ParsedCommand, base: Path) -> PreparedCommand:
    """Require one selection list and allow a single-byte field delimiter."""
    modes = parsed.options.keys() & {"-b", "-c", "-f"}
    if len(modes) != 1:
        raise ValueError("cut requires exactly one of -b, -c or -f")
    positions = parsed.tokens[parsed.options[modes.pop()] + 1][0]
    for value in positions.split(","):
        _validate_range(value)
    if "-d" in parsed.options:
        delimiter = parsed.tokens[parsed.options["-d"] + 1][0]
        if "-f" not in parsed.options or len(delimiter.encode()) != 1:
            raise ValueError("cut -d requires -f and a single-byte delimiter")
    return prepare_filter(parsed, base)


CUT = CommandSpec(
    command=("cut", "CMD"),
    allowed=(
        END_OPTIONS,
        TokenRule(tag="ARG", pattern=re.compile(r"[^\x00]+")),
        TokenRule(tag="FLG", pattern=re.compile(r"-c"), option="-c", takes="ARG"),
        TokenRule(tag="FLG", pattern=re.compile(r"-b"), option="-b", takes="ARG"),
        TokenRule(tag="FLG", pattern=re.compile(r"-f"), option="-f", takes="ARG"),
        TokenRule(tag="FLG", pattern=re.compile(r"-d"), option="-d", takes="ARG"),
    ),
    forbidden_pairs=(),
    always_ask=False,
    prepare_command=prepare_cut,
)
