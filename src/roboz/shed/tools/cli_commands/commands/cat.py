"""Guarded cat token policy and regular-file requirements."""

import re

from ..contracts import CommandSpec, TokenRule
from .readers import _READ_TOKENS, prepare_read

CAT = CommandSpec(
    command=("cat", "CMD"),
    allowed=(
        *_READ_TOKENS,
        TokenRule(tag="FLG", pattern=re.compile(r"-n|--number"), option="-n"),
        TokenRule(tag="FLG", pattern=re.compile(r"-b|--number-nonblank"), option="-b"),
        TokenRule(tag="FLG", pattern=re.compile(r"-s|--squeeze-blank"), option="-s"),
        TokenRule(tag="FLG", pattern=re.compile(r"-E|--show-ends"), option="-E"),
        TokenRule(tag="FLG", pattern=re.compile(r"-T|--show-tabs"), option="-T"),
    ),
    forbidden_pairs=(),
    always_ask=False,
    prepare_command=prepare_read,
)
