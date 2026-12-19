"""Stdin-only filters with no filesystem operands or permissions."""

import shlex
from pathlib import Path

from roboz.shed.models import CommandReady

from ..contracts import ParsedCommand, PreparedCommand


def prepare_filter(parsed: ParsedCommand, base: Path) -> PreparedCommand:
    """Pass only validated options to a filter that reads the incoming pipe."""
    argv = parsed.argv
    if parsed.operands:
        raise ValueError(f"{argv[0]} reads only stdin and takes no operands")
    return PreparedCommand(
        ready=CommandReady(
            command_name=argv[0],
            argv=argv,
            base_workdir=base,
            stdin="",
            display_command=shlex.join(argv),
        ),
        operations=[],
    )
