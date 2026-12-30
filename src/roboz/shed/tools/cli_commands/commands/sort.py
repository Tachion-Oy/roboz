"""Guarded in-memory sorting of piped lines."""

import re
from pathlib import Path

from ..contracts import CommandSpec, ParsedCommand, PreparedCommand, TokenRule
from ..tokens import END_OPTIONS
from .filters import prepare_filter


def prepare_sort(parsed: ParsedCommand, base: Path) -> PreparedCommand:
    """Fail if GNU sort attempts to spill input to a temporary file."""
    prepared = prepare_filter(parsed, base)
    prepared.ready.argv.insert(1, "--temporary-directory=/dev/null")
    return prepared


SORT = CommandSpec(
    command=("sort", "CMD"),
    allowed=(
        END_OPTIONS,
        TokenRule(tag="FLG", pattern=re.compile(r"-n"), option="-n"),
        TokenRule(tag="FLG", pattern=re.compile(r"-h"), option="-h"),
        TokenRule(tag="FLG", pattern=re.compile(r"-r"), option="-r"),
        TokenRule(tag="FLG", pattern=re.compile(r"-u"), option="-u"),
    ),
    forbidden_pairs=(("-n", "-h"),),
    always_ask=False,
    prepare_command=prepare_sort,
)
