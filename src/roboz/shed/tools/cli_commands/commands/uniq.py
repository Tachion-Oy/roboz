"""Guarded adjacent-line filtering without input or output files."""

import re

from ..contracts import CommandSpec, TokenRule
from ..tokens import END_OPTIONS
from .filters import prepare_filter

UNIQ = CommandSpec(
    command=("uniq", "CMD"),
    allowed=(
        END_OPTIONS,
        TokenRule(tag="FLG", pattern=re.compile(r"-c"), option="-c"),
        TokenRule(tag="FLG", pattern=re.compile(r"-d"), option="-d"),
        TokenRule(tag="FLG", pattern=re.compile(r"-u"), option="-u"),
    ),
    forbidden_pairs=(("-d", "-u"),),
    always_ask=False,
    prepare_command=prepare_filter,
)
