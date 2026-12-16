"""Shared prompt fragments for conversation summaries."""

from collections.abc import Mapping
from typing import Final

from roboz.models import BaseNames

SUMMARY_OUTPUT_EXAMPLE: Final[Mapping[str, str]] = {
    BaseNames.VALUE_FIELD: "## Summary\n- Durable fact."
}

_PERCENT_SCALE: Final[int] = 100
_MINIMUM_OVERAGE_PERCENT: Final[int] = 1
_MIN_CHARACTER_BUDGET: Final[int] = 0


def build_summary_user_prompt(
    *, instructions: str, conversation: str, max_chars: int | None
) -> str:
    """Build the task prompt, including the optional output-size contract."""
    size_instructions = (
        "\n\n## Output size\n\n"
        f"The requested budget for the decoded `value` string is {max_chars} "
        "characters. Do not count characters or pack the response to the "
        "boundary. Select decisively, drop the least important content first, "
        "and aim comfortably below the budget."
        if max_chars is not None
        else ""
    )
    return (
        "## Instructions\n\n"
        f"{instructions}{size_instructions}\n\n"
        "## Conversation content\n\n"
        f"{conversation}"
    )


def build_summary_length_feedback(*, response_chars: int, max_chars: int) -> str:
    """Build the corrective prompt for an over-length summary."""
    overage = (
        f"roughly {max(
            _MINIMUM_OVERAGE_PERCENT,
            round((response_chars - max_chars) / max_chars * _PERCENT_SCALE),
        )}% over"
        if max_chars > _MIN_CHARACTER_BUDGET
        else "over"
    )
    return (
        f"The response was {overage} the requested budget. "
        "Rewrite it substantially shorter. Use that percentage only as a rough "
        "guide; do not count characters or preserve content merely because it "
        "appeared before. Remove complete low-priority items first and leave "
        "comfortable headroom."
    )


def build_summary_structure_feedback(missing: list[str]) -> str:
    """Build the corrective prompt for a summary that lacks required headings."""
    headings = ", ".join(f"`{heading}`" for heading in missing)
    return (
        "Your previous output did not have the required structure. "
        f"Missing section headings: {headings}. "
        "Write the complete response again with every required heading on its "
        "own line, exactly as written."
    )


__all__ = [
    "SUMMARY_OUTPUT_EXAMPLE",
    "build_summary_length_feedback",
    "build_summary_structure_feedback",
    "build_summary_user_prompt",
]
