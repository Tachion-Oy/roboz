"""Raw text completions and structured parsing, validation, and retry prompting."""

import json
import logging
import re
from collections.abc import Callable, Sequence
from functools import partial
from json import JSONDecodeError
from typing import Final, cast, overload

from pydantic import BaseModel, ValidationError

from roboz.exceptions import LLMOutputFormatError, NonexistentTool
from roboz.llm._truncation import get_truncated_messages_for_context
from roboz.llm.binding import LLMTelemetryDict
from roboz.llm.calls import call_llm_api as _call_llm_api
from roboz.llm.endpoints import EndpointLike
from roboz.llm.prompts import (
    ACTION_FIX_PROMPT,
    EMPTY_FIX_PROMPT,
    JSON_FIX_PROMPT,
    PYDANTIC_FIX_PROMPT,
)
from roboz.models import Message, Role
from roboz.models._serialization import reduce_escapes
from roboz.models.truncation import ERROR_RETRY
from roboz.runtime._logging import LogScalar, log_with_data
from roboz.runtime.pipe import EventPipe

logger = logging.getLogger(__name__)


type JSONValue = None | bool | int | float | str | list[JSONValue] | JSONDict
type JSONDict = dict[str, JSONValue]
type _Response = tuple[str, LLMTelemetryDict]
type _CompletionCaller = Callable[[list[Message]], _Response]

_REPAIRABLE_ERRORS = (NonexistentTool, JSONDecodeError, ValidationError)


_THINK_TAGS: Final[tuple[str, ...]] = ("</think>", "◁/think▷")

_FENCE: Final[str] = r"(?:`{3}|´{3})"
_OPEN_FENCE: Final[re.Pattern[str]] = re.compile(
    rf"^\s*{_FENCE}(?:json)?\s*\n?", re.IGNORECASE
)
_CLOSE_FENCE: Final[re.Pattern[str]] = re.compile(
    rf"(?:\n)?(?:json)?{_FENCE}\s*$", re.IGNORECASE
)


def _strip_outer_code_fences(s: str) -> str:
    """Remove at most one leading and one trailing Markdown code fence."""
    s = s.strip()
    m_open = _OPEN_FENCE.match(s)
    if m_open:
        s = s[m_open.end() :]
    m_close = _CLOSE_FENCE.search(s)
    if m_close:
        s = s[: m_close.start()]
    return s.strip()


def decode_raw_JSON(
    raw_response: str,
    labels_to_ignore: Sequence[str] = _THINK_TAGS,
) -> JSONDict:
    """Decode the first JSON object from a possibly fenced model response."""
    for tag in labels_to_ignore:
        raw_response = raw_response.split(tag)[-1]
    cleaned = _strip_outer_code_fences(raw_response).lstrip()

    def decode(value: str) -> tuple[object, int]:
        try:
            return json.JSONDecoder().raw_decode(value)
        except JSONDecodeError:
            raise
        except (ValueError, RecursionError) as error:
            raise JSONDecodeError("JSON decoder limit exceeded", value, 0) from error

    try:
        decoded, i = decode(cleaned)
    except JSONDecodeError:
        object_start = cleaned.find("{")
        if object_start <= 0:
            raise
        logger.warning(
            "LLM response had a non-JSON prefix; discarded %d characters.",
            object_start,
        )
        cleaned = cleaned[object_start:]
        decoded, i = decode(cleaned)
    if not isinstance(decoded, dict):
        raise JSONDecodeError("Expected a JSON object", cleaned, 0)
    if cleaned[i:].strip().startswith(("{", "[")):
        logger.warning("LLM response had multiple JSON values; using the first.")
    return cast(JSONDict, decoded)


@overload
def get_completion(
    *,
    LlmOutputModel: None = None,
    messages: list[Message],
    endpoint: EndpointLike | None = None,
    call_llm_api: _CompletionCaller | None = None,
    error_pipe: EventPipe | None = None,
    on_attempt_start: Callable[[], None] | None = None,
    tries: int = 5,
    include_raw_response_in_reprompt: bool = True,
    truncate_for_context: Callable[[list[Message]], list[Message]] = ...,
) -> str: ...


@overload
def get_completion(
    *,
    LlmOutputModel: type[BaseModel],
    messages: list[Message],
    endpoint: EndpointLike | None = None,
    call_llm_api: _CompletionCaller | None = None,
    error_pipe: EventPipe | None = None,
    on_attempt_start: Callable[[], None] | None = None,
    tries: int = 5,
    include_raw_response_in_reprompt: bool = True,
    truncate_for_context: Callable[[list[Message]], list[Message]] = ...,
) -> JSONDict: ...


def get_completion(
    *,
    messages: list[Message],
    endpoint: EndpointLike | None = None,
    call_llm_api: _CompletionCaller | None = None,
    error_pipe: EventPipe | None = None,
    on_attempt_start: Callable[[], None] | None = None,
    LlmOutputModel: type[BaseModel] | None = None,
    tries: int = 5,
    include_raw_response_in_reprompt: bool = True,
    truncate_for_context: Callable[
        [list[Message]], list[Message]
    ] = get_truncated_messages_for_context,
) -> str | JSONDict:
    """Return raw text, or validate a structured completion with repair retries.

    Supply exactly one of ``endpoint`` and ``call_llm_api``. An endpoint uses the
    standard non-streaming API implementation; a callback can customize transport,
    streaming, cancellation, or timeouts.

    By default, return the transport's text verbatim without format repairs.
    With an output model, return the validated JSON dictionary including
    available telemetry. Agents select actions through their own prompt tool.

    ``LlmOutputModel`` validates responses; callers supply the prompt instructions
    describing the required JSON. Repair messages are appended to ``messages``,
    so a caller that keeps the list shows them to the model on later calls until
    their truncation rule removes them. ``error_pipe`` receives repair messages
    and is not forwarded as the provider execution pipe. Provider retries are
    owned by the transport; ``tries`` bounds completion attempts, including
    repairs.
    """
    if not messages:
        raise ValueError("Messages cannot be empty.")
    if (endpoint is None) == (call_llm_api is None):
        raise ValueError("Supply exactly one of endpoint and call_llm_api.")
    if tries <= 0:
        raise LLMOutputFormatError
    caller = partial(_call_llm_api, endpoint) if endpoint is not None else call_llm_api
    assert caller is not None

    def request() -> _Response:
        visible = truncate_for_context(messages)
        if on_attempt_start is not None:
            on_attempt_start()
        return caller(visible)

    if LlmOutputModel is None:
        return request()[0]
    return _structured_completion(
        messages,
        request,
        lambda data: LlmOutputModel(**data),
        error_pipe,
        tries=tries,
        include_raw_response=include_raw_response_in_reprompt,
    )


def _structured_completion(
    messages: list[Message],
    request: Callable[[], _Response],
    validate: Callable[[JSONDict], object],
    pipe: EventPipe | None,
    *,
    tries: int = 5,
    include_raw_response: bool = True,
) -> JSONDict:
    """Retry malformed replies and retain telemetry from the successful attempt."""
    if not messages:
        raise ValueError("Messages cannot be empty.")
    for attempt in range(1, tries + 1):
        raw = ""
        try:
            raw, meta = request()
            response = decode_raw_JSON(raw)
            validate(response)
        except _REPAIRABLE_ERRORS as error:
            messages.extend(
                _reprompt_on_error(
                    raw, error, pipe, include_raw_response, attempt=attempt, tries=tries
                )
            )
            continue
        for key, value in meta.items():
            if value is not None:
                response[key] = cast(JSONValue, value)
        return response
    logger.error("LLM response validation attempts exhausted (attempts=%d)", tries)
    raise LLMOutputFormatError


def _reprompt_on_error(
    raw_response: str,
    error: Exception,
    pipe: EventPipe | None = None,
    include_raw_response: bool = True,
    *,
    attempt: int = 1,
    tries: int = 1,
) -> list[Message]:
    """Record a safe diagnostic and send the relevant repair instruction."""
    data: dict[str, LogScalar] = {
        "attempt": attempt,
        "max_attempts": tries,
        "error_type": type(error).__name__,
        "response_chars": len(raw_response),
    }
    if isinstance(error, JSONDecodeError):
        data.update(line=error.lineno, column=error.colno, position=error.pos)
        prompt = JSON_FIX_PROMPT
    elif isinstance(error, ValidationError):
        data["validation_errors"] = error.error_count()
        prompt = PYDANTIC_FIX_PROMPT
    elif isinstance(error, NonexistentTool):
        prompt = ACTION_FIX_PROMPT
    else:
        raise error
    empty = "" if raw_response else ", response_chars=0"
    log_with_data(
        logger,
        logging.WARNING,
        f"LLM response validation failed: attempt={attempt}/{tries}, "
        f"error={type(error).__name__}{empty}",
        data,
    )
    if isinstance(error, JSONDecodeError) and not raw_response.strip():
        content = EMPTY_FIX_PROMPT
    else:
        previous = (
            f"Previous message: '{raw_response}'\n" if include_raw_response else ""
        )
        content = f"{previous}{prompt}\n{type(error).__name__}: {error!s}"
    message = Message(
        role=Role.ERROR, content=reduce_escapes(content), truncation=ERROR_RETRY
    )
    (pipe or EventPipe())(message)
    return [message]
