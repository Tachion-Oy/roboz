"""Shared setup for tests that allow even paths outside the working directory."""

from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.models import ActionVerdict
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext


def permissive_context(base: Path, pipe: EventPipe | None = None) -> FilesystemContext:
    return FilesystemContext(
        permissions=PermissionPolicy(base=base, default_verdict=ActionVerdict.allow),
        pipe=pipe,
    )
