"""Truncation policies attached to model and tool outputs."""

from dataclasses import dataclass
from enum import IntEnum, auto
from typing import Final, TypeAlias

LIGHT_MAX_CHARS: Final[int] = 40_000
GRADED_STUB_DISTANCE: Final[int] = 50
GRADED_REMOVE_DISTANCE: Final[int] = 200
ERROR_RETRY_DISTANCE: Final[int] = 100


class Severity(IntEnum):
    """How aggressively a message's content is cut for LLM context.

    LIGHT  - cap every string field at LIGHT_MAX_CHARS characters; structure kept.
    STUB   - collapse to a placeholder (plus caller/action); body discarded.
    REMOVE - drop the message from context entirely.
    """

    LIGHT = auto()
    STUB = auto()
    REMOVE = auto()


@dataclass(frozen=True, slots=True)
class Truncation:
    """Apply one severity after a message reaches a distance threshold."""

    threshold: int
    severity: Severity

    @classmethod
    def to_rules_list(cls, spec: "TruncationSpec") -> list["Truncation"]:
        """Single rule or graded list → list (shallow copy if already a list)."""
        if isinstance(spec, cls):
            return [spec]
        assert isinstance(spec, list)
        return list(spec)


TruncationSpec: TypeAlias = Truncation | list[Truncation]

DEFAULT = Truncation(threshold=0, severity=Severity.LIGHT)
NO_TRUNCATION = Truncation(threshold=-1, severity=Severity.LIGHT)
NO_MESSAGE = Truncation(threshold=0, severity=Severity.REMOVE)
ERROR_RETRY = [
    Truncation(threshold=0, severity=Severity.LIGHT),
    Truncation(threshold=ERROR_RETRY_DISTANCE, severity=Severity.REMOVE),
]

GRADED = [
    Truncation(threshold=0, severity=Severity.LIGHT),
    Truncation(threshold=GRADED_STUB_DISTANCE, severity=Severity.STUB),
    Truncation(threshold=GRADED_REMOVE_DISTANCE, severity=Severity.REMOVE),
]
