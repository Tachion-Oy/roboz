"""Stdin-only filters with no filesystem operands or permissions."""

import shlex
from pathlib import Path

from roboz.shed.models import CommandReady

from ..contracts import ParsedCommand, PreparedCommand


def prepare_filter(
    parsed: ParsedCommand, base: Path, *, fixed_options: tuple[str, ...] = ()
) -> PreparedCommand:
    """Pass only validated options to a filter that reads the incoming pipe."""
    if parsed.operands:
        raise ValueError(f"{parsed.argv[0]} reads only stdin and takes no operands")
    name, *options = parsed.argv
    return PreparedCommand(
        ready=CommandReady(
            command_name=name,
            argv=[name, *fixed_options, *options],
            base_workdir=base,
            stdin="",
            display_command=shlex.join(parsed.argv),
        ),
        operations=[],
    )
