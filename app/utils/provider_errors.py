"""
Classify LLM provider errors without exposing their content.

A provider error body can contain document text, model output (`failed_generation`) and
account details. Only a few allowlisted fields are read here, one at a time, and no provider
text is ever returned to a caller, except `parser_text` for errors with no structured data.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterator, Optional

TOOL_ERROR_CODES = frozenset({"tool_unexpected_call", "tool_unknown", "tool_invalid_call"})

_MAX_CAUSES = 8
_MAX_TEXT = 500
_BODY_FIELDS = ("status", "code", "type", "message", "param")
_REQUEST_ID = re.compile(r"\A[A-Za-z0-9._:-]{1,128}\Z")
_DAILY_CODES = frozenset({"rate_limit_exceeded_daily", "daily_limit_exceeded"})
_DAILY_TEXT = re.compile(r"tokens per day|requests per day|\b[tr]pd\b|daily (?:token |request )?limit")
_CONNECTION_TYPES = frozenset({"APIConnectionError", "ConnectError", "ConnectionError", "NetworkError"})

# Narrow rules for an error that arrives as text only (see parser_text): the known message must
# be at the start, optionally inside the SDK's "Error code: 400 - {'error': {..." wrapper.
_TEXT_START = r"\A\s*(?:error code: 400 - )?(?:\{['\"]error['\"]: ?)?(?:\{['\"]message['\"]: ?['\"])?"
_TEXT_TOOL_RULES = (
    ("tool_unexpected_call", re.compile(_TEXT_START + r"tool choice is none")),
    ("tool_unknown", re.compile(
        _TEXT_START + r"tool call validation failed: attempted to call tool .{1,200}not in request\.tools", re.S)),
    ("tool_invalid_call", re.compile(_TEXT_START + r"invalid tool call generated")),
    ("tool_invalid_call", re.compile(
        r"\A\s*error code: 400 - \{['\"]error['\"]:.*['\"]code['\"]: ?['\"]tool_use_failed['\"]", re.S)),
)


@dataclass(frozen=True)
class ProviderErrorInfo:
    code: str
    status: Optional[int]
    exc_type: str
    structured: bool
    retry_after: Optional[int]
    completion_cap: Optional[int]
    request_id: Optional[str]

    @property
    def is_size_error(self) -> bool:
        return self.code in ("request_too_large", "context_length")


def _attr(obj: Any, name: str) -> Any:
    try:
        return getattr(obj, name, None)
    except Exception:
        return None


def _chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set = set()
    current: Optional[BaseException] = exc
    for _ in range(_MAX_CAUSES):
        if current is None or id(current) in seen:
            return
        seen.add(id(current))
        yield current
        current = current.__cause__


def _status(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    return None


def _read_field(body: Any, name: str) -> Any:
    try:
        return body.get(name)
    except Exception:
        return None


def _structured(exc: BaseException) -> Optional[tuple[BaseException, Optional[int], dict]]:
    """The first exception in the chain with an HTTP status or body, and its allowlisted fields."""
    for item in _chain(exc):
        status = _status(_attr(item, "status_code")) or _status(_attr(_attr(item, "response"), "status_code"))
        body = _attr(item, "body")
        if status is None and not isinstance(body, dict):
            continue
        fields: dict = {}
        if isinstance(body, dict):
            inner = _read_field(body, "error")
            source = inner if isinstance(inner, dict) else body
            for name in _BODY_FIELDS:
                value = _read_field(source, name)
                if name == "status":
                    fields[name] = _status(value)
                else:
                    fields[name] = value[:_MAX_TEXT].lower() if isinstance(value, str) else ""
        return item, status or fields.get("status"), fields
    return None


def provider_code(exc: BaseException) -> str:
    """The provider's own short error code from a structured body, or ''."""
    found = _structured(exc)
    return found[2].get("code", "") if found else ""


def _header(exc: BaseException, name: str) -> str:
    headers = _attr(_attr(exc, "response"), "headers")
    try:
        value = headers.get(name)
    except Exception:
        return ""
    return value.strip() if isinstance(value, str) else ""


def _bounded_int(value: Any, hi: int) -> Optional[int]:
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 < number <= hi else None


def _retry_after(exc: BaseException, message: str) -> Optional[int]:
    seconds = _bounded_int(_header(exc, "retry-after"), 86400)
    if seconds is not None:
        return seconds
    match = re.search(r"try again in (?:(\d{1,4})m)?(\d{1,5}(?:\.\d{1,6})?)s\b", message)
    if not match:
        return None
    return _bounded_int(int(match.group(1) or 0) * 60 + float(match.group(2)) + 0.999, 86400)


def _request_id(exc: BaseException) -> Optional[str]:
    for value in (_header(exc, "x-request-id"), _attr(exc, "request_id")):
        if isinstance(value, str) and _REQUEST_ID.match(value):
            return value
    return None


def _completion_cap(message: str) -> Optional[int]:
    match = re.search(r"(?:at most|less than or equal to)\s+[`'\"]?(\d{1,7})\b", message)
    return _bounded_int(match.group(1), 1_000_000) if match else None


def _is_context_length(text: str) -> bool:
    return any(phrase in text for phrase in (
        "context_length_exceeded", "maximum context length", "context length exceeded",
        "reduce the length of the messages",
    ))


def _is_output_limit(text: str, param: str = "") -> bool:
    names_output = any(
        name in text or name in param for name in ("max_tokens", "max_completion_tokens"))
    return names_output and any(phrase in text for phrase in (
        "too large", "at most", "less than or equal to", "exceeds", "invalid_value"))


def _is_template_error(text: str) -> bool:
    return "no user query found in messages" in text or (
        "user query" in text and ("failed to template request" in text or "minijinja" in text))


def _requested_exceeds_limit(text: str) -> bool:
    limit = re.search(r"\blimit:? (\d{1,9})\b", text)
    requested = re.search(r"\brequested:? (\d{1,9})\b", text)
    return bool(limit and requested and int(requested.group(1)) > int(limit.group(1)))


def _structured_code(exc: BaseException, status: Optional[int], fields: dict) -> str:
    message, code = fields.get("message", ""), fields.get("code", "")
    if status == 400:
        if message.startswith("tool choice is none"):
            return "tool_unexpected_call"
        if "attempted to call tool" in message and "not in request.tools" in message:
            return "tool_unknown"
        if code == "tool_use_failed" or message.startswith("invalid tool call generated"):
            return "tool_invalid_call"
        if code == "context_length_exceeded" or _is_context_length(message):
            return "context_length"
        if _is_output_limit(message, fields.get("param", "")):
            return "output_limit"
        if _is_template_error(message):
            return "template_error"
        return "bad_request"
    if status == 413:
        return "request_too_large"
    if status == 429:
        if (
            code in _DAILY_CODES or fields.get("type", "") in _DAILY_CODES
            or _DAILY_TEXT.search(message)
            or _header(exc, "x-ratelimit-remaining-requests") in ("0", "0.0")
        ):
            return "daily_limit"
        return "request_too_large" if _requested_exceeds_limit(message) else "rate_limited"
    if status in (401, 403):
        return "auth"
    if status == 408:
        return "timeout"
    if status is not None and status >= 500:
        return "server_error"
    return "unknown"


def _type_code(exc: BaseException) -> Optional[str]:
    names = [cls.__name__ for item in _chain(exc) for cls in type(item).__mro__]
    if any("Timeout" in name for name in names):  # before connection: SDK timeouts inherit from it
        return "timeout"
    if any(name in _CONNECTION_TYPES for name in names):
        return "connection"
    return None


def _text_code(text: str) -> str:
    low = text.lower()
    for code, pattern in _TEXT_TOOL_RULES:
        if pattern.search(low):
            return code
    if _DAILY_TEXT.search(low):
        return "daily_limit"
    if re.search(r"\b413\b", low) or "request too large" in low or "payload too large" in low:
        return "request_too_large"
    if (
        re.search(r"\b429\b", low) or "rate limit" in low or "rate_limit" in low
        or "tokens per minute" in low or re.search(r"\btpm\b", low)
    ):
        return "request_too_large" if _requested_exceeds_limit(low) else "rate_limited"
    if "timeout" in low or "timed out" in low:
        return "timeout"
    if _is_output_limit(low):
        return "output_limit"
    if _is_template_error(low):
        return "template_error"
    if _is_context_length(low) or any(phrase in low for phrase in (
        "exceeds maximum", "too many tokens", "maximum tokens", "context window", "token limit",
        "token count", "input length", "input tokens",
    )):
        return "context_length"
    if "api key" in low or "api_key" in low:
        return "auth"
    if "connection error" in low or "no connection could be made" in low or "actively refused" in low:
        return "connection"
    return "unknown"


def parser_text(exc: BaseException) -> str:
    """Short text for an error with no structured data; '' otherwise. Never log or show it."""
    if _structured(exc) is not None:
        return ""
    try:
        text = str(exc)
    except Exception:
        return ""
    return re.split("failed_generation", text, maxsplit=1, flags=re.IGNORECASE)[0][:_MAX_TEXT]


def classify_provider_error(exc: BaseException) -> ProviderErrorInfo:
    try:
        found = _structured(exc)
        if found is not None:
            source, status, fields = found
            message = fields.get("message", "")
            code = _structured_code(source, status, fields)
        else:
            source, status = exc, None
            message = ""
            code = _type_code(exc)
            if code is None:
                message = parser_text(exc).lower()
                code = _text_code(message)
        return ProviderErrorInfo(
            code=code,
            status=status,
            exc_type=type(source).__name__[:64],
            structured=found is not None,
            retry_after=_retry_after(source, message),
            completion_cap=_completion_cap(message) if code == "output_limit" else None,
            request_id=_request_id(source),
        )
    except Exception:
        return ProviderErrorInfo("unknown", None, type(exc).__name__[:64], False, None, None, None)


def safe_error_fields(exc: BaseException) -> dict:
    info = classify_provider_error(exc)
    return {
        "code": info.code, "status": info.status,
        "exc_type": info.exc_type, "request_id": info.request_id,
    }


def safe_error_text(exc: BaseException) -> str:
    """Log- and database-safe text: our own code plus the HTTP status, and nothing else."""
    info = classify_provider_error(exc)
    return f"provider_error code={info.code} status={info.status or 'none'} type={info.exc_type}"
