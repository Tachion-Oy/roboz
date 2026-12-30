"""Guarded base64 token policy and regular-file requirements."""

import re

from ..contracts import CommandSpec, TokenRule
from .readers import _READ_TOKENS, prepare_read

BASE64 = CommandSpec(
    command=("base64", "CMD"),
    allowed=(
        *_READ_TOKENS,
        TokenRule(tag="ARG", pattern=re.compile(r"[0-9]+")),
        TokenRule(tag="FLG", pattern=re.compile(r"-w|--wrap"), option="-w", takes="ARG"),
        TokenRule(tag="FLG", pattern=re.compile(r"-d|--decode"), option="-d"),
    ),
    forbidden_pairs=(),
    always_ask=False,
    prepare_command=prepare_read,
)
