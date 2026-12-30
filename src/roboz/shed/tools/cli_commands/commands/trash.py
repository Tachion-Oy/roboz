"""Move approved entries into a private, timestamped directory in tool storage."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from roboz.shed.models import CommandReady

from ..contracts import CommandSpec, ParsedCommand, PreparedCommand
from ..paths import inspect_entry_path, resolve_literal_path
from ..tokens import PATH_TOKEN
from .deletions import prepare_deletion


def prepare_trash(parsed: ParsedCommand, base: Path) -> PreparedCommand:
    """Require one or more hub-relative entries and DELETE on each entire tree."""
    operands = [parsed.tokens[index][0] for index in parsed.operands]
    if not operands:
        raise ValueError("trash requires at least one target PTH")
    for operand in operands:
        path = base / operand
        if (
            not path.is_relative_to(base)
            or path == base
            or ".." in path.parts
            or operand.rstrip("/").endswith("/.")
        ):
            raise ValueError(f"Unsafe trash target: {operand!r}")
    return prepare_deletion(["trash"], operands, base, recursive=True)


TRASH = CommandSpec(
    command=("trash", "CMD"),
    allowed=(PATH_TOKEN,),
    forbidden_pairs=(),
    always_ask=False,
    prepare_command=prepare_trash,
)


def _plan_moves(ready: CommandReady, storage: Path) -> list[tuple[Path, Path]]:
    base = ready.base_workdir
    sources: set[Path] = set()
    moves = []
    device = storage.stat().st_dev
    for value in ready.argv[1:]:
        source, entry = inspect_entry_path(value, base)
        if entry is None:
            raise ValueError(f"Missing trash target: {value!r}")
        if entry.st_dev != device:
            raise ValueError(f"Cross-filesystem trash is unsupported: {source}")
        if source == base or storage.is_relative_to(source) or source.is_relative_to(storage):
            raise ValueError(f"Unsafe trash target: {source}")
        if source in sources:
            raise ValueError(f"Duplicate trash target: {source}")
        sources.add(source)
        moves.append((source, source.relative_to(base)))
    for source in sources:
        if sources.intersection(source.parents):
            raise ValueError(f"Overlapping trash targets: {source}")
    return moves


def execute_trash(
    ready: CommandReady, tool_data_dir: Path | None
) -> subprocess.CompletedProcess[bytes]:
    """Preflight the batch and stop on the first rename failure, without unlinking."""
    base = ready.base_workdir
    recovery = None
    moved = 0
    try:
        if tool_data_dir is None:
            raise ValueError("No protected tool_data_dir configured")
        if base.is_relative_to(tool_data_dir):
            raise ValueError("Unsafe tool_data_dir")
        storage = resolve_literal_path(str(tool_data_dir / "trash"), base)
        if storage != tool_data_dir / "trash":
            raise ValueError("Unsafe trash storage")
        storage.mkdir(parents=True, exist_ok=True)
        moves = _plan_moves(ready, storage)
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H%M%SZ")
        directory = storage / f"{timestamp}-{uuid4().hex[:8]}"
        directory.mkdir(mode=0o700)
        recovery = directory
        for _, relative in moves:
            (recovery / relative).parent.mkdir(parents=True, exist_ok=True)
        for source, relative in moves:
            source.rename(recovery / relative)
            moved += 1
    except (ValueError, OSError) as error:
        detail = f"trash: {error}. Moved {moved} of {len(ready.argv) - 1} entries."
        if recovery is not None:
            detail += f" Recovery directory: {recovery}"
        return subprocess.CompletedProcess(ready.argv, 1, b"", detail.encode())
    count = "1 entry" if moved == 1 else f"{moved} entries"
    report = f"Moved {count}. Recovery directory: {recovery}\n"
    return subprocess.CompletedProcess(ready.argv, 0, report.encode(), b"")
