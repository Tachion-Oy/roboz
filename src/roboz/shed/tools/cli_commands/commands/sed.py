"""Guarded GNU sed in sandbox mode with one script ARG and guarded file operands."""

import re
import shlex
from pathlib import Path

from roboz.shed.models import CommandReady, Operation

from ..contracts import CommandSpec, ParsedCommand, PreparedCommand, TokenRule
from ..tokens import PATH_TOKEN
from .readers import prepare_read


def prepare_sed(parsed: ParsedCommand, base: Path) -> PreparedCommand:
    """Force sandbox mode; require READ on inputs, and CREATE and DELETE with -i."""
    if not parsed.operands or parsed.tokens[parsed.operands[0]][1] != "ARG":
        raise ValueError("sed requires one script ARG before input PTHs")
    script_index = parsed.operands[0]
    inputs = ParsedCommand(parsed.tokens, parsed.operands[1:], parsed.options)
    prepared = prepare_read(inputs, base)
    paths = prepared.ready.argv[script_index + 1 :]
    operations = list(prepared.operations)
    if "-i" in parsed.options:
        if not operations:
            raise ValueError("sed -i requires input PTHs")
        for _, path in prepared.operations:
            operations.append((Operation.CREATE, path))
            operations.append((Operation.DELETE, path))
    flags = parsed.argv[1:script_index]
    script = parsed.tokens[script_index][0]
    argv = ["sed", "--sandbox", *flags, "-e", script, "--", *paths]
    return PreparedCommand(
        ready=CommandReady(
            command_name="sed",
            argv=argv,
            base_workdir=base,
            stdin="",
            display_command=shlex.join(argv),
        ),
        operations=operations,
    )


SED = CommandSpec(
    command=("sed", "CMD"),
    allowed=(
        PATH_TOKEN,
        TokenRule(tag="ARG", pattern=re.compile(r"[^\x00]+", re.DOTALL)),
        TokenRule(tag="FLG", pattern=re.compile(r"-n|--quiet|--silent"), option="-n"),
        TokenRule(tag="FLG", pattern=re.compile(r"-E|-r|--regexp-extended"), option="-E"),
        TokenRule(tag="FLG", pattern=re.compile(r"-i|--in-place"), option="-i"),
    ),
    forbidden_pairs=(),
    always_ask=False,
    prepare_command=prepare_sed,
)
