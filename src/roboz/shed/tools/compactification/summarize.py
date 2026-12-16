"""Shared LLM summarization for compactification and memory artifacts."""

import json
import logging
import math
from enum import StrEnum
from typing import Final

from roboz.shed.tools.contexts import DEFAULT_MAX_CHARS_TOLERANCE_PERCENT
from roboz.shed.tools.compactification.summary_prompts import (
    SUMMARY_OUTPUT_EXAMPLE,
    build_summary_length_feedback,
    build_summary_structure_feedback,
    build_summary_user_prompt,
)
from roboz.exceptions import LLMOutputFormatError
from roboz.llm import (
    EndpointLike,
    LLMEndpoint,
    MockLLMEndpoint,
    call_llm_api,
    get_basic_system_prompt,
    get_completion,
    resolve_endpoint,
)
from roboz.models import (
    NO_TRUNCATION,
    BaseNames,
    Message,
    Role,
    ScriptOutput,
    Str,
    render_content,
)
from roboz.runtime import EventPipe, log_with_data

logger = logging.getLogger(__name__)

SUMMARY_LENGTH_ATTEMPTS: Final[int] = 3

_PERCENT_SCALE: Final[int] = 100
_FIRST_ATTEMPT: Final[int] = 1
_MIN_TOLERANCE_PERCENT: Final[float] = 0.0
_RESPONSE_CHARS_KEY: Final[str] = "response_chars"
_REQUESTED_MAX_CHARS_KEY: Final[str] = "requested_max_chars"
_ACCEPTED_MAX_CHARS_KEY: Final[str] = "accepted_max_chars"
_TOLERANCE_PERCENT_KEY: Final[str] = "tolerance_percent"
_ATTEMPT_KEY: Final[str] = "attempt"
_MAX_ATTEMPTS_KEY: Final[str] = "max_attempts"
_ATTEMPTS_KEY: Final[str] = "attempts"
_SHORTEST_CHARS_KEY: Final[str] = "shortest_chars"
_MISSING_SECTIONS_KEY: Final[str] = "missing_sections"
_SHOWN_MAX_CHARS: Final[int] = 4_000


def _show(pipe: EventPipe | None, title: str, text: str) -> None:
    """Emit one part of the summarizer's call as script output, cut for display."""
    if pipe is None:
        return
    shown = text
    if len(text) > _SHOWN_MAX_CHARS:
        hidden = len(text) - _SHOWN_MAX_CHARS
        shown = f"{text[:_SHOWN_MAX_CHARS]}\n[{hidden} more characters not shown]"
    pipe(ScriptOutput(f"--- {title} · {len(text)} characters ---\n{shown}\n\n"))


def conversation_text(messages: list[Message]) -> str:
    """Render summary input with image references, omitting embedded image data.

    Image numbers are one-based within each message. Snapshot messages already
    carry their persisted sequence, and the summary input identifies the run.
    These references identify attachments; they do not describe their pixels.
    """
    sections = []
    for message in messages:
        lines = [f"## {message.role.value.upper()}", render_content(message)]
        for index, image in enumerate(message.images, start=1):
            source = (
                "embedded image; data in original message"
                if image.url.startswith("data:")
                else image.url
            )
            lines.append(f"[image {index}: {source}]")
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def _validate_tolerance_percent(tolerance_percent: float) -> None:
    if (
        not math.isfinite(tolerance_percent)
        or tolerance_percent < _MIN_TOLERANCE_PERCENT
    ):
        raise ValueError("max_chars_tolerance_percent must be finite and non-negative")


def _accepted_max_chars(*, max_chars: int, tolerance_percent: float) -> int:
    _validate_tolerance_percent(tolerance_percent)
    return math.ceil(
        max_chars * (_PERCENT_SCALE + tolerance_percent) / _PERCENT_SCALE
    )


def _initial_messages(
    *,
    system_prompt: str,
    instructions: str,
    conversation: str,
    max_chars: int | None,
) -> list[Message]:
    prompt = get_basic_system_prompt(
        system_prompt=system_prompt,
        OutputModel=Str,
        output_example=SUMMARY_OUTPUT_EXAMPLE,
    )
    return [
        Message(role=Role.SYSTEM, content=prompt),
        Message(
            role=Role.USER,
            content=build_summary_user_prompt(
                instructions=instructions,
                conversation=conversation,
                max_chars=max_chars,
            ),
            truncation=NO_TRUNCATION,
        ),
    ]


def _complete_summary(
    *,
    endpoint: LLMEndpoint | MockLLMEndpoint,
    messages: list[Message],
    pipe: EventPipe | None,
    timeout_s: float | None,
) -> str:
    value = get_completion(
        messages=messages,
        LlmOutputModel=Str,
        error_pipe=pipe,
        include_raw_response_in_reprompt=False,
        call_llm_api=lambda request: call_llm_api(
            endpoint, request, pipe=pipe, timeout_s=timeout_s
        ),
    )[BaseNames.VALUE_FIELD]
    if pipe is not None:
        pipe.raise_if_cancelled()
    return value if isinstance(value, str) else str(value)


def _append_feedback(
    *,
    messages: list[Message],
    pipe: EventPipe | None,
    response: str,
    feedback: str,
) -> None:
    rejected = Message(
        role=Role.ASSISTANT,
        content=json.dumps({BaseNames.VALUE_FIELD: response}, ensure_ascii=False),
    )
    messages.extend([rejected, Message(role=Role.USER, content=feedback)])
    _show(pipe, "Request", feedback)


def _missing_sections(response: str, sections: type[StrEnum] | None) -> list[str]:
    if sections is None:
        return []
    lines = {line.strip() for line in response.splitlines()}
    return [section.value for section in sections if section.value not in lines]


def _complete_accepted_summary(
    *,
    endpoint: LLMEndpoint | MockLLMEndpoint,
    messages: list[Message],
    pipe: EventPipe | None,
    sections: type[StrEnum] | None,
    max_chars: int | None,
    max_chars_tolerance_percent: float,
    timeout_s: float | None,
) -> str:
    _validate_tolerance_percent(max_chars_tolerance_percent)
    accepted_max_chars = (
        None
        if max_chars is None
        else _accepted_max_chars(
            max_chars=max_chars,
            tolerance_percent=max_chars_tolerance_percent,
        )
    )
    attempts = SUMMARY_LENGTH_ATTEMPTS
    if sections is None and max_chars is None:
        attempts = _FIRST_ATTEMPT
    shortest = ""
    for attempt in range(_FIRST_ATTEMPT, attempts + _FIRST_ATTEMPT):
        response = _complete_summary(
            endpoint=endpoint,
            messages=messages,
            pipe=pipe,
            timeout_s=timeout_s,
        )
        _show(pipe, f"Answer {attempt} of {attempts}", response)
        missing = _missing_sections(response, sections)
        if missing:
            log_with_data(
                logger,
                logging.WARNING,
                (
                    "Summary lacked required sections "
                    f"(attempt={attempt}/{attempts}, missing={len(missing)}, "
                    f"response_chars={len(response)})"
                ),
                data={
                    _ATTEMPT_KEY: attempt,
                    _MAX_ATTEMPTS_KEY: attempts,
                    _MISSING_SECTIONS_KEY: len(missing),
                    _RESPONSE_CHARS_KEY: len(response),
                },
            )
            _append_feedback(
                messages=messages,
                pipe=pipe,
                response=response,
                feedback=build_summary_structure_feedback(missing),
            )
            continue
        if accepted_max_chars is None or len(response) <= accepted_max_chars:
            if max_chars is not None and len(response) > max_chars:
                log_with_data(
                    logger,
                    logging.INFO,
                    (
                        "Summary accepted within tolerance "
                        f"(response_chars={len(response)}, "
                        f"requested_max_chars={max_chars})"
                    ),
                    data={
                        _RESPONSE_CHARS_KEY: len(response),
                        _REQUESTED_MAX_CHARS_KEY: max_chars,
                        _ACCEPTED_MAX_CHARS_KEY: accepted_max_chars,
                        _TOLERANCE_PERCENT_KEY: max_chars_tolerance_percent,
                    },
                )
            return response
        assert max_chars is not None
        if not shortest or len(response) < len(shortest):
            shortest = response
        log_with_data(
            logger,
            logging.WARNING,
            (
                "Summary exceeded character limit "
                f"(attempt={attempt}/{attempts}, response_chars={len(response)}, "
                f"requested_max_chars={max_chars})"
            ),
            data={
                _ATTEMPT_KEY: attempt,
                _MAX_ATTEMPTS_KEY: attempts,
                _RESPONSE_CHARS_KEY: len(response),
                _REQUESTED_MAX_CHARS_KEY: max_chars,
                _ACCEPTED_MAX_CHARS_KEY: accepted_max_chars,
                _TOLERANCE_PERCENT_KEY: max_chars_tolerance_percent,
            },
        )
        _append_feedback(
            messages=messages,
            pipe=pipe,
            response=response,
            feedback=build_summary_length_feedback(
                response_chars=len(response), max_chars=max_chars
            ),
        )
    if not shortest:
        raise LLMOutputFormatError("Summary lacked required sections in every attempt")
    log_with_data(
        logger,
        logging.WARNING,
        (
            "Summary length attempts exhausted "
            f"(attempts={attempts}, shortest_chars={len(shortest)})"
        ),
        data={
            _ATTEMPTS_KEY: attempts,
            _SHORTEST_CHARS_KEY: len(shortest),
            _REQUESTED_MAX_CHARS_KEY: max_chars,
            _ACCEPTED_MAX_CHARS_KEY: accepted_max_chars,
            _TOLERANCE_PERCENT_KEY: max_chars_tolerance_percent,
        },
    )
    return shortest


def summarize_conversation_segment(
    *,
    endpoint: EndpointLike,
    system_prompt: str,
    instructions: str,
    conversation: str,
    sections: type[StrEnum] | None = None,
    max_chars: int | None = None,
    max_chars_tolerance_percent: float = DEFAULT_MAX_CHARS_TOLERANCE_PERCENT,
    timeout_s: float | None = None,
    pipe: EventPipe | None = None,
) -> str:
    """Summarize ``conversation``, sending a rejected answer back with a correction.

    An answer is rejected when a heading of ``sections`` is missing or it exceeds
    ``max_chars`` beyond ``max_chars_tolerance_percent``, for at most
    ``SUMMARY_LENGTH_ATTEMPTS`` attempts. The shortest answer with every heading
    is then returned; ``LLMOutputFormatError`` is raised when there is none.
    """
    normalized_instructions = instructions.strip()
    if not normalized_instructions:
        raise ValueError("instructions must be a non-empty string")

    llm_messages = _initial_messages(
        system_prompt=system_prompt,
        instructions=normalized_instructions,
        conversation=conversation,
        max_chars=max_chars,
    )
    resolved = resolve_endpoint(endpoint)
    system, request = llm_messages
    _show(
        pipe,
        f"System prompt · {resolved.api_name}/{resolved.model_name}",
        system.content,
    )
    _show(pipe, "Request", request.content)

    return _complete_accepted_summary(
        endpoint=resolved,
        messages=llm_messages,
        pipe=pipe,
        sections=sections,
        max_chars=max_chars,
        max_chars_tolerance_percent=max_chars_tolerance_percent,
        timeout_s=timeout_s,
    )


__all__ = [
    "DEFAULT_MAX_CHARS_TOLERANCE_PERCENT",
    "SUMMARY_LENGTH_ATTEMPTS",
    "summarize_conversation_segment",
]
